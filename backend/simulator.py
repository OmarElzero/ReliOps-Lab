"""The Simulator page: start, follow and read replay-simulator batches (ReliOps sim/sim_batch.py) on this machine.

A batch runs the agent's diagnosis stage against recorded cluster snapshots instead of a live cluster, for several
switch sets ("arms") on several problems, and judges each diagnosis with SREGym's judge. It is a screening tool: it
answers "did this change make the model see the evidence and name the fault", fast and cheap, and it can miss a
difference the cluster would show. Its data lives apart from the real runs (DEFAULT_WORKDIR/lab-simulator/<batch>), is
never synced to Firebase and never mixed into the Results tab.

Where things are (each can be set in the Lab's .env):
  RELIOPS_SIM_REPO       the ReliOps checkout holding sim/sim_batch.py and the agent folders (default: the Lab's clone)
  RELIOPS_SIM_PYTHON     the SREGym venv python (default: <repo>/external/envs/sregym/.venv/bin/python)
  RELIOPS_SIM_SNAPSHOTS  snapshot folders, one per problem with a t240 inside (default: <repo>/results/snapshots)
  RELIOPS_SIM_CASSETTE   live-transcript recordings (default: <repo>/results/sim/transcripts)

One batch at a time: the replay slots and the model keys are shared.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import runner
import simstats

SIM_ROOT = runner.DEFAULT_WORKDIR / "lab-simulator"
MAX_RUNS = 800
MAX_REPEATS = 30
MAX_SLOTS = 8
MIN_PER_RUN_SLOT = 4.0          # minutes per run per slot, measured in the 29 Nov backtest (120 runs, 4 slots, about 2 h)
USD_PER_RUN = 0.05              # about 136,000 tokens per run at flash-lite prices, plus the judge call
V5 = ["TOKEN_LOG", "EMPTY_SUBMIT_GUARD", "OPTIONAL_ARGS", "ROUTING", "ROUTE_REVIEW", "FLAT_ARGS", "PROC_V2",
      "TRANSACTIONAL_FIX", "T1_DRIVER", "FIX_FAMILIES", "ADAPTIVE_WAIT", "D1_PREDICT"]
PRESETS = [
    {"name": "V5", "switches": V5},
    {"name": "V5 + R", "switches": V5 + ["FINISH_GUARD", "FORMAT_REPAIR"]},
    {"name": "Current base (V5 + R + WIDE_SCOPE)", "switches": V5 + ["FINISH_GUARD", "FORMAT_REPAIR", "WIDE_SCOPE"]},
]
_LABEL_RE = re.compile(r"^[A-Za-z0-9 +._()-]{1,40}$")
_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9-]{1,40}$")


def _env() -> dict[str, str]:
    merged = runner.merged_env_vars()
    return {k: (merged.get(k) or os.environ.get(k) or "") for k in
            ("RELIOPS_SIM_REPO", "RELIOPS_SIM_PYTHON", "RELIOPS_SIM_SNAPSHOTS", "RELIOPS_SIM_CASSETTE")}


def paths() -> dict[str, Path]:
    e = _env()
    repo = Path(e["RELIOPS_SIM_REPO"]).expanduser() if e["RELIOPS_SIM_REPO"] else runner.reliops_dir()
    return {"repo": repo,
            "python": Path(e["RELIOPS_SIM_PYTHON"]).expanduser() if e["RELIOPS_SIM_PYTHON"] else repo / "external/envs/sregym/.venv/bin/python",
            "snapshots": Path(e["RELIOPS_SIM_SNAPSHOTS"]).expanduser() if e["RELIOPS_SIM_SNAPSHOTS"] else repo / "results/snapshots",
            "cassette": Path(e["RELIOPS_SIM_CASSETTE"]).expanduser() if e["RELIOPS_SIM_CASSETTE"] else repo / "results/sim/transcripts"}


def agent_folders(repo: Path) -> list[dict]:
    """Agent folders that have switches: agent/<name>/features.py with a SWITCHES dict ("NAME": "what it does")."""
    out = []
    for f in sorted((repo / "agent").glob("*/features.py")):
        text = f.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"SWITCHES\s*=\s*\{(.*?)\n\}", text, re.S)
        if not m:
            continue
        sw = [{"name": n, "help": h} for n, h in re.findall(r'^\s*"([A-Z0-9_]+)"\s*:\s*"((?:[^"\\]|\\.)*)"', m.group(1), re.M)]
        if sw:
            out.append({"dir": f"agent/{f.parent.name}", "name": f.parent.name, "switches": sw})
    out.sort(key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", a["name"])], reverse=True)
    return out


def reference_problems(repo: Path) -> set[str]:
    names: set[str] = set()
    for f in sorted((repo / "sim").glob("ground_truth*.json")):
        try:
            names |= {k for k in json.loads(f.read_text()) if not k.startswith("_")}
        except (OSError, ValueError):
            pass
    ref = repo / "experiments" / "frozen30-reference-answers.json"
    try:
        names |= set(json.loads(ref.read_text()).get("answers", {}))
    except (OSError, ValueError):
        pass
    return names


def marker_problems(repo: Path) -> set[str]:
    try:
        return {k for k in json.loads((repo / "sim" / "markers.json").read_text()) if not k.startswith("_")}
    except (OSError, ValueError):
        return set()


def readiness() -> dict:
    p = paths()
    checks = []

    def check(name: str, ok: bool, detail: str, fix: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "fix": "" if ok else fix})
    batch = p["repo"] / "sim" / "sim_batch.py"
    check("Simulator code", batch.is_file(), str(batch),
          "Set RELIOPS_SIM_REPO in the Lab's .env to a ReliOps checkout that has sim/sim_batch.py.")
    check("SREGym python", p["python"].is_file(), str(p["python"]), "Run setup in that checkout (uv sync in external/envs/sregym).")
    snaps = sorted(d.name for d in p["snapshots"].glob("*") if (d / "t240").is_dir()) if p["snapshots"].is_dir() else []
    check("Snapshots", bool(snaps), f"{len(snaps)} problems in {p['snapshots']}", "Take snapshots with sim/snapshot.py on this machine.")
    cas = p["cassette"]
    check("Recordings", cas.is_dir() and any(cas.glob("*.jsonl")), str(cas), "Build them with sim/transcript_cassette.py --out <dir>.")
    keys = runner.key_pool(runner.merged_env_vars()) or [k for k in runner.merged_env_vars() if k.startswith("GEMINI_API_KEY")]
    check("Model keys", bool(keys), f"{len(keys)} key(s) in the Lab's .env", "Add a Gemini key in Setup.")
    refs, marks = reference_problems(p["repo"]), marker_problems(p["repo"])
    problems = [{"id": s, "reference": s in refs, "marker": s in marks} for s in snaps]
    return {"ready": all(c["ok"] for c in checks), "checks": checks, "agents": agent_folders(p["repo"]) if p["repo"].is_dir() else [],
            "problems": problems, "presets": PRESETS, "limits": {"runs": MAX_RUNS, "repeats": MAX_REPEATS, "slots": MAX_SLOTS},
            "per_run_min_slot": MIN_PER_RUN_SLOT, "usd_per_run": USD_PER_RUN}


def estimate(problems: int, arms: int, repeats: int, slots: int) -> dict:
    runs = problems * arms * repeats
    return {"runs": runs, "hours": round(runs * MIN_PER_RUN_SLOT / max(1, slots) / 60, 1), "usd": round(runs * USD_PER_RUN, 2)}


def validate(body: dict) -> tuple[dict | None, str | None]:
    info = readiness()
    if not info["ready"]:
        bad = next(c for c in info["checks"] if not c["ok"])
        return None, f"{bad['name']} is missing: {bad['fix']}"
    agents = {a["dir"]: {s["name"] for s in a["switches"]} for a in info["agents"]}
    agent = str(body.get("agent_dir") or "")
    if agent not in agents:
        return None, "Pick an agent folder."
    arms_in = body.get("arms") or []
    if not 1 <= len(arms_in) <= 6:
        return None, "Give one to six versions (the first one is the base the others are compared with)."
    arms, labels = [], set()
    for a in arms_in:
        label = str(a.get("label") or "").strip()
        if not _LABEL_RE.match(label):
            return None, f"Version name '{label}' must be 1 to 40 letters, digits, spaces or + . _ ( ) -."
        if label in labels:
            return None, f"Two versions are named '{label}'."
        labels.add(label)
        sw = [s for s in dict.fromkeys(str(x).strip() for x in a.get("switches") or []) if s]
        unknown = [s for s in sw if s not in agents[agent]]
        if unknown:
            return None, f"{agent} has no switch {', '.join(unknown)}."
        arms.append({"label": label, "switches": sw, "env": {}})
    known = {p["id"] for p in info["problems"]}
    problems = [p for p in dict.fromkeys(str(x) for x in body.get("problems") or []) if p]
    missing = [p for p in problems if p not in known]
    if not problems:
        return None, "Pick at least one problem."
    if missing:
        return None, f"No snapshot for {', '.join(missing[:3])}."
    try:
        repeats, slots = int(body.get("repeats") or 5), int(body.get("slots") or 4)
    except (TypeError, ValueError):
        return None, "Repeats and slots are whole numbers."
    if not 1 <= repeats <= MAX_REPEATS or not 1 <= slots <= MAX_SLOTS:
        return None, f"Repeats 1 to {MAX_REPEATS}, slots 1 to {MAX_SLOTS}."
    est = estimate(len(problems), len(arms), repeats, slots)
    if est["runs"] > MAX_RUNS:
        return None, f"{est['runs']} runs is more than {MAX_RUNS}; use fewer problems, versions or repeats."
    p = paths()
    name = re.sub(r"\s+", " ", str(body.get("name") or "").strip())[:80] or f"{len(arms)} versions on {len(problems)} problems"
    model = str(body.get("model") or "gemini/gemini-3.5-flash-lite").strip()
    if not model.startswith("gemini/"):
        return None, "The simulator's judge path supports Gemini models only."
    return {"name": name, "agent_dir": agent, "model": model, "judge_model": model, "repeats": repeats, "slots": slots,
            "problems": problems, "arms": arms, "snapshots": str(p["snapshots"]), "cassette": str(p["cassette"]),
            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "created_by": str(body.get("created_by") or "")[:60]}, None


def _job_dir(job_id: str) -> Path | None:
    if not _ID_RE.match(job_id or ""):
        return None
    d = SIM_ROOT / job_id
    return d if d.is_dir() else None


def _read_json(f: Path, default):
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return default


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:      # a finished child that was not reaped yet is not running
        st = Path(f"/proc/{pid}/stat").read_text().split()
        return st[2] != "Z"
    except OSError:
        return True


def _state(d: Path) -> dict:
    prog = _read_json(d / "progress.json", {})
    meta = _read_json(d / "lab.json", {})
    alive = _alive(meta.get("pid"))
    state = prog.get("state") or ("starting" if alive else "failed")
    if state == "running" and not alive:
        state = "stopped" if (d / "STOP").exists() else "interrupted"
    return {**prog, "state": state, "alive": alive, "stopping": (d / "STOP").exists() and alive}


def running() -> str | None:
    if not SIM_ROOT.is_dir():
        return None
    for d in sorted(SIM_ROOT.iterdir(), reverse=True):
        if d.is_dir() and _alive(_read_json(d / "lab.json", {}).get("pid")):
            return d.name
    return None


def start(spec: dict) -> tuple[str | None, str | None]:
    busy = running()
    if busy:
        return None, f"Batch {busy} is still running. Stop it or wait for it to end."
    slug = re.sub(r"[^a-z0-9]+", "-", spec["name"].lower()).strip("-")[:40] or "batch"
    job_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + slug
    d = SIM_ROOT / job_id
    d.mkdir(parents=True, exist_ok=False)
    (d / "spec.json").write_text(json.dumps(spec, indent=1))
    p = paths()
    cmd = [str(p["python"]), str(p["repo"] / "sim" / "sim_batch.py"), "all", "--spec", str(d / "spec.json"), "--out", str(d),
           "--env-file", str(runner.lab_env_path())]
    with open(d / "stdout.txt", "w") as out:
        proc = subprocess.Popen(cmd, cwd=str(p["repo"]), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)
    (d / "lab.json").write_text(json.dumps({"pid": proc.pid, "cmd": cmd[:2] + ["all", "..."], "started": spec["created"]}))
    return job_id, None


def stop(job_id: str, now: bool = False) -> str | None:
    d = _job_dir(job_id)
    if not d:
        return "No such batch."
    (d / "STOP").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if now:
        pid = _read_json(d / "lab.json", {}).get("pid")
        if _alive(pid):
            try:
                os.killpg(pid, signal.SIGTERM)
            except OSError:
                pass
    return None


def list_jobs() -> list[dict]:
    if not SIM_ROOT.is_dir():
        return []
    out = []
    for d in sorted(SIM_ROOT.iterdir(), reverse=True):
        spec = _read_json(d / "spec.json", None)
        if not d.is_dir() or not spec:
            continue
        st = _state(d)
        out.append({"id": d.name, "name": spec.get("name"), "created": spec.get("created"), "created_by": spec.get("created_by"),
                    "agent_dir": spec.get("agent_dir"), "arms": [a["label"] for a in spec.get("arms", [])],
                    "problems": len(spec.get("problems", [])), "repeats": spec.get("repeats"),
                    "planned": st.get("planned") or len(spec.get("problems", [])) * len(spec.get("arms", [])) * int(spec.get("repeats") or 0),
                    "judged": st.get("judged", 0), "state": st["state"], "stopping": st["stopping"], "updated": st.get("updated")})
    return out


def judged_rows(d: Path) -> list[dict]:
    f = d / "judged.jsonl"
    if not f.is_file():
        return []
    rows = []
    for line in f.read_text(errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def job(job_id: str, base: str | None = None) -> dict | None:
    d = _job_dir(job_id)
    if not d:
        return None
    spec = _read_json(d / "spec.json", {})
    arms = [a["label"] for a in spec.get("arms", [])]
    p = paths()
    refs = reference_problems(p["repo"])
    report = simstats.summarize(judged_rows(d), arms, spec.get("problems", []), base if base in arms else None,
                                no_reference=[x for x in spec.get("problems", []) if refs and x not in refs])
    log = []
    try:
        log = (d / "log.txt").read_text(errors="replace").splitlines()[-40:]
    except OSError:
        pass
    if not log:
        try:
            log = (d / "stdout.txt").read_text(errors="replace").splitlines()[-20:]
        except OSError:
            pass
    return {"id": job_id, "spec": spec, "progress": _state(d), "report": report, "log": log}
