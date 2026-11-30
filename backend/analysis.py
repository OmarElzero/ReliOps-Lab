"""The Analysis tab: one place to read an experiment (cluster runs) or a simulator batch, version against version.

What it does, for either kind of target:
  * versions side by side: diagnosis, mitigation and end-to-end rates per version with Wilson 95% intervals (a simulator
    batch has diagnosis and "saw the evidence" only: it does not run fixes);
  * failure patterns: every run put in one general category, computed from what was recorded, never guessed (CATEGORIES);
  * a raw-data export as one Markdown file written for an outside analyst (Claude, Gemini or a person): context, counting
    rules, the tables, one line per run, and a fixed request for the reply, including a small JSON block so the Lab can
    draw the analyst's numbers next to its own;
  * importing those replies back: each saved with its target, source, model and author, rendered on the page, and
    searchable across every target.

Imported analyses are kept in the store kind "analyses" (results/gui_analyses.jsonl, mirrored to Firestore like the other
stores, so the team sees them). They are opinions about the data, shown as such; the Lab's own numbers stay the record.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter, defaultdict

import simstats

MAX_MD = 400_000          # bytes of Markdown per imported analysis (Firestore documents are capped at 1 MB)
SOURCES = ["Claude", "Gemini", "ChatGPT", "Person", "Other"]

# Ordered from best to worst outcome. "applies" says which kind of target can produce the category.
CATEGORIES = [
    {"key": "passed", "label": "Passed", "applies": "both",
     "help": "Cluster: right cause and the fix passed. Simulator: right diagnosis."},
    {"key": "fixed_unnamed", "label": "Fixed without naming the cause", "applies": "experiment",
     "help": "Mitigation passed but the diagnosis did not."},
    {"key": "right_not_fixed", "label": "Right cause, not fixed", "applies": "experiment",
     "help": "Diagnosis passed, mitigation did not (no fix, a wrong fix, or a fix judged too early)."},
    {"key": "saw_wrong", "label": "Saw the evidence, named the wrong cause", "applies": "sim",
     "help": "A read reached the fault line, but the diagnosis did not pass."},
    {"key": "not_seen", "label": "Did not see the evidence", "applies": "sim",
     "help": "No read reached the fault line and the diagnosis did not pass."},
    {"key": "wrong_unknown", "label": "Wrong cause (seeing not measured)", "applies": "both",
     "help": "The diagnosis did not pass; whether a read reached the fault line was not recorded for this run or problem."},
    {"key": "no_submit", "label": "Did not submit a diagnosis", "applies": "both",
     "help": "The run ended with no diagnosis text."},
    {"key": "not_judged", "label": "Not judged", "applies": "sim", "help": "The problem has no reference answer."},
    {"key": "not_counted", "label": "Not counted (incomplete)", "applies": "experiment",
     "help": "Infrastructure loss, a run with no result, or a run marked as an external fault."},
]
CAT_KEYS = [c["key"] for c in CATEGORIES]
CAT_LABEL = {c["key"]: c["label"] for c in CATEGORIES}


def _b(v):
    return v if isinstance(v, bool) else None


def category(run: dict) -> str:
    """One general category per run, from recorded fields only (see CATEGORIES)."""
    if run["kind"] == "sim":
        if run.get("diag") is None:
            return "not_judged"
        if not (run.get("diagnosis") or "").strip():
            return "no_submit"
        if run["diag"]:
            return "passed"
        return {True: "saw_wrong", False: "not_seen"}.get(run.get("saw"), "wrong_unknown")
    if run.get("diag") is None or run.get("mit") is None:
        return "not_counted"
    if not run["diag"] and not (run.get("diagnosis") or "").strip():
        return "no_submit"
    if run["diag"] and run["mit"]:
        return "passed"
    if run["diag"]:
        return "right_not_fixed"
    if run["mit"]:
        return "fixed_unnamed"
    return {True: "saw_wrong", False: "not_seen"}.get(run.get("saw"), "wrong_unknown")


def arm_of(r: dict) -> str:
    """The version a cluster run belongs to: its config label, else agent and switches."""
    label = (r.get("config_label") or "").strip()
    if label:
        return label
    sw = (r.get("agent_switches") or "").strip()
    return f"{r.get('agent_id') or '?'}" + (f" [{sw}]" if sw else "")


def from_experiment(name: str, runs: list[dict]) -> dict:
    out = []
    for r in runs:
        if (r.get("experiment") or "").strip() != name:
            continue
        run = {"kind": "experiment", "run_id": r.get("run_id"), "problem": r.get("problem_id") or "?", "arm": arm_of(r),
               "repeat": r.get("repeat_index"), "diag": _b(r.get("diagnosis_pass")), "mit": _b(r.get("mitigation_pass")),
               "e2e": _b(r.get("e2e_pass")), "saw": None, "diagnosis": r.get("diagnosis_text") or "",
               "judge": r.get("judge_reasoning") or "", "tokens": r.get("total_tokens"), "calls": r.get("num_llm_calls"),
               "end": r.get("incomplete_reason") or r.get("run_status") or "", "tag": r.get("failure_mode_tag") or "",
               "by": r.get("run_by") or "", "when": r.get("timestamp_utc") or ""}
        run["category"] = category(run)
        out.append(run)
    arms = sorted({x["arm"] for x in out})
    return {"kind": "experiment", "id": name, "title": name, "arms": arms,
            "problems": sorted({x["problem"] for x in out}), "runs": out}


def from_sim(job: dict, rows: list[dict]) -> dict:
    spec = job.get("spec") or {}
    out = []
    for i, r in enumerate(rows):
        run = {"kind": "sim", "run_id": f"{job['id']}#{i + 1}", "problem": r.get("problem") or "?", "arm": r.get("arm") or "?",
               "repeat": None, "diag": _b(r.get("judge_pass")), "mit": None, "e2e": None, "saw": _b(r.get("reached_fault_line")),
               "diagnosis": r.get("diagnosis") or "", "judge": "", "tokens": r.get("tokens"), "calls": r.get("model_calls"),
               "end": r.get("termination") or "", "tag": "", "by": spec.get("created_by") or "", "when": r.get("t") or "",
               "not_available": r.get("not_available"), "reads": r.get("reads")}
        run["category"] = category(run)
        out.append(run)
    arms = [a["label"] for a in spec.get("arms", [])] or sorted({x["arm"] for x in out})
    return {"kind": "sim", "id": job["id"], "title": spec.get("name") or job["id"], "arms": arms,
            "problems": list(spec.get("problems") or sorted({x["problem"] for x in out})), "runs": out,
            "agent_dir": spec.get("agent_dir"), "model": spec.get("model")}


def _rate(rs: list[dict], field: str) -> dict:
    vals = [x[field] for x in rs if isinstance(x.get(field), bool)]
    k, n = sum(vals), len(vals)
    lo, hi = simstats.wilson(k, n) if n else (None, None)
    return {"k": k, "n": n, "rate": k / n if n else None, "lo": lo, "hi": hi}


def builtin(t: dict) -> dict:
    by_arm = defaultdict(list)
    for x in t["runs"]:
        by_arm[x["arm"]].append(x)
    metrics = ["diag", "saw"] if t["kind"] == "sim" else ["diag", "mit", "e2e"]
    versions = []
    for a in t["arms"]:
        rs = by_arm.get(a, [])
        cats = Counter(x["category"] for x in rs)
        versions.append({"arm": a, "runs": len(rs), **{m: _rate(rs, m) for m in metrics},
                         "categories": {k: cats.get(k, 0) for k in CAT_KEYS},
                         "tokens": _mean([x.get("tokens") for x in rs]), "calls": _mean([x.get("calls") for x in rs])})
    per_problem = []
    for p in t["problems"]:
        row = {"problem": p, "cells": {}}
        for a in t["arms"]:
            rs = [x for x in by_arm.get(a, []) if x["problem"] == p]
            if rs:
                row["cells"][a] = {m: _rate(rs, m) for m in metrics} | {"top": Counter(x["category"] for x in rs).most_common(1)[0][0]}
        per_problem.append(row)
    used = [c for c in CATEGORIES if c["applies"] in ("both", t["kind"]) or any(v["categories"][c["key"]] for v in versions)]
    total = Counter(x["category"] for x in t["runs"])
    return {"metrics": metrics, "versions": versions, "per_problem": per_problem, "categories": used,
            "totals": {k: total.get(k, 0) for k in CAT_KEYS}, "runs": len(t["runs"])}


def _mean(xs):
    xs = [float(x) for x in xs if isinstance(x, (int, float))]
    return sum(xs) / len(xs) if xs else None


def _cell(s, n=400):
    s = re.sub(r"\s+", " ", str(s or "")).strip().replace("|", "\\|")
    return s if len(s) <= n else s[: n - 1] + "…"


def raw_markdown(t: dict, detail: str = "full") -> str:
    """The export an outside analyst reads. Written so the reply comes back in a shape the Lab can compare."""
    b = builtin(t)
    pct = lambda r: "—" if r["rate"] is None else f"{100 * r['rate']:.0f}% ({r['k']}/{r['n']})"
    kind_name = "simulator batch (replayed cluster snapshots, diagnosis stage only)" if t["kind"] == "sim" else "experiment (live cluster runs)"
    L = [f"# ReliOps raw data: {t['title']}", "",
         f"Target: {kind_name}. Exported {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} from the ReliOps Lab. Development data.", "",
         "## Context for the analyst", "",
         "ReliOps is an AI site-reliability agent for Kubernetes microservices, tested on the SREGym benchmark. Each problem is "
         "one injected fault in an application. A run first submits a diagnosis (graded by an LLM judge against a reference "
         "answer) and then tries a fix at the infrastructure layer (graded by an oracle that checks the cluster). "
         "End to end = both passed. A version is an agent with a set of switches; the first listed is the baseline.",
         "The same version on the same problem passes or fails differently between runs (about a quarter of cells flip), so "
         "small differences are noise; say how sure you are.",
         ("This is a simulator batch: the agent read recorded snapshots, there is no fix stage. 'Saw the evidence' = a read "
          "reached the line that shows the fault (measured only on problems with a marker)." if t["kind"] == "sim" else
          "Runs not counted (incomplete) are infrastructure losses or runs with no result; they are neither passes nor failures."),
         "", "## Versions", "", "| Version | Runs | " + " | ".join({"diag": "Diagnosis", "mit": "Mitigation", "e2e": "End to end", "saw": "Saw the evidence"}[m] for m in b["metrics"]) + " |",
         "|---|---|" + "---|" * len(b["metrics"])]
    for v in b["versions"]:
        L.append(f"| {v['arm']} | {v['runs']} | " + " | ".join(pct(v[m]) for m in b["metrics"]) + " |")
    L += ["", "## Failure categories computed by the Lab", "", "| Category | Meaning | " + " | ".join(v["arm"] for v in b["versions"]) + " |",
          "|---|---|" + "---|" * len(b["versions"])]
    for c in b["categories"]:
        L.append(f"| `{c['key']}` {c['label']} | {c['help']} | " + " | ".join(str(v["categories"][c["key"]]) for v in b["versions"]) + " |")
    m0 = b["metrics"][-1] if t["kind"] == "experiment" else "diag"
    L += ["", f"## Per problem ({ {'diag': 'diagnosis', 'e2e': 'end to end'}[m0] } passes)", "",
          "| Problem | " + " | ".join(t["arms"]) + " |", "|---|" + "---|" * len(t["arms"])]
    for row in b["per_problem"]:
        L.append(f"| {row['problem']} | " + " | ".join(
            (f"{row['cells'][a][m0]['k']}/{row['cells'][a][m0]['n']}" if a in row["cells"] else "—") for a in t["arms"]) + " |")
    L += ["", "## Runs", ""]
    cols = ["Problem", "Version", "Category", "Diagnosis passed"] + (["Mitigation passed"] if t["kind"] == "experiment" else ["Saw evidence"]) + ["Ended", "Diagnosis (as submitted)"]
    if detail == "full" and t["kind"] == "experiment":
        cols.append("Judge's reasoning")
    L += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    yn = lambda v: "yes" if v is True else "no" if v is False else "?"
    for x in sorted(t["runs"], key=lambda x: (x["problem"], x["arm"])):
        cells = [x["problem"], x["arm"], x["category"], yn(x["diag"]), yn(x["mit"] if t["kind"] == "experiment" else x["saw"]), _cell(x["end"], 60),
                 _cell(x["diagnosis"], 600 if detail == "full" else 160)]
        if detail == "full" and t["kind"] == "experiment":
            cells.append(_cell(x["judge"], 300))
        L.append("| " + " | ".join(cells) + " |")
    keys = ", ".join(f"`{k}`" for k in CAT_KEYS)
    L += ["", "## What we ask of you", "",
          "Reply in Markdown with these sections: **Summary** (three to five sentences), **Version against version** (which "
          "version is better where, and how sure you are given the noise), **Failure patterns** (group the failed runs into "
          "patterns in your own words, with counts, problems and two or three run examples each), **Problems to look at**, "
          "**What to try next** (concrete agent changes, no problem-specific hints). Cite runs by problem and version.",
          "", "End your reply with one JSON block in exactly this shape, so the Lab can chart your numbers next to its own "
          "(counts are numbers of runs; use our category keys where they fit, and your own pattern names in `own_patterns`):", "",
          "```json", json.dumps({"reliops_analysis": {
              "version": 1, "verdict": "one sentence",
              "categories": [{"key": "not_seen", "arm": "<version name or all>", "count": 0}],
              "own_patterns": [{"name": "short name", "count": 0, "arms": {"<version name>": 0}, "description": "one line"}],
              "recommendations": ["one change per line"]}}, indent=1), "```", "",
          f"Category keys: {keys}."]
    return "\n".join(L) + "\n"


_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def parse_block(md: str) -> dict | None:
    """The analyst's JSON block (the last fenced block holding "reliops_analysis"), cleaned; None when absent or broken."""
    found = None
    for m in _JSON_RE.finditer(md or ""):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("reliops_analysis"), dict):
            found = d["reliops_analysis"]
    if not found:
        return None
    cats = []
    for c in found.get("categories") or []:
        if isinstance(c, dict) and c.get("key") in CAT_KEYS and isinstance(c.get("count"), (int, float)):
            cats.append({"key": c["key"], "arm": str(c.get("arm") or "all")[:60], "count": int(c["count"])})
    own = []
    for o in found.get("own_patterns") or []:
        if isinstance(o, dict) and o.get("name") and isinstance(o.get("count"), (int, float)):
            arms = {str(k)[:60]: int(v) for k, v in (o.get("arms") or {}).items() if isinstance(v, (int, float))}
            own.append({"name": str(o["name"])[:80], "count": int(o["count"]), "arms": arms, "description": str(o.get("description") or "")[:300]})
    recs = [str(x)[:300] for x in found.get("recommendations") or [] if str(x).strip()][:20]
    return {"verdict": str(found.get("verdict") or "")[:400], "categories": cats, "own_patterns": own[:30], "recommendations": recs}


def make_record(kind: str, target_id: str, title: str, source: str, model: str, author: str, name: str, markdown: str) -> tuple[dict | None, str | None]:
    if kind not in ("experiment", "sim"):
        return None, "Unknown target kind."
    md = (markdown or "").replace("\r\n", "\n")
    if not md.strip():
        return None, "The analysis is empty."
    if len(md.encode("utf-8")) > MAX_MD:
        return None, f"The analysis is larger than {MAX_MD // 1000} KB; trim it."
    source = source if source in SOURCES else "Other"
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    aid = hashlib.sha1(f"{kind}|{target_id}|{source}|{now}|{md[:200]}".encode()).hexdigest()[:16]
    rec = {"analysis_id": aid, "kind": kind, "target_id": target_id, "target_title": title[:120], "source": source,
           "model": (model or "").strip()[:80], "author": (author or "").strip()[:60],
           "name": (name or "").strip()[:120] or f"{source} analysis", "created": now, "markdown": md,
           "parsed": parse_block(md), "deleted": False}
    return rec, None


def visible(records: list[dict]) -> list[dict]:
    return sorted([r for r in records if not r.get("deleted")], key=lambda r: r.get("created") or "", reverse=True)


def for_target(records: list[dict], kind: str, target_id: str) -> list[dict]:
    return [r for r in visible(records) if r.get("kind") == kind and r.get("target_id") == target_id]


def _snippet(text: str, terms: list[str], width: int = 220) -> str:
    low = text.lower()
    pos = min((low.find(t) for t in terms if t in low), default=0)
    start = max(0, pos - width // 3)
    s = re.sub(r"\s+", " ", text[start:start + width]).strip()
    return ("…" if start else "") + s + ("…" if start + width < len(text) else "")


def search(records: list[dict], q: str, limit: int = 40) -> list[dict]:
    """Every term must appear (case-insensitive) in the analysis, its name, target, source or model; ranked by hits."""
    terms = [t for t in re.findall(r"[\w.-]+", (q or "").lower()) if len(t) > 1][:8]
    if not terms:
        return []
    hits = []
    for r in visible(records):
        hay = " ".join(str(r.get(k) or "") for k in ("name", "target_title", "target_id", "source", "model", "author", "markdown"))
        low = hay.lower()
        if all(t in low for t in terms):
            hits.append((sum(low.count(t) for t in terms), r))
    hits.sort(key=lambda x: (-x[0], x[1].get("created") or ""))
    return [{**{k: r.get(k) for k in ("analysis_id", "kind", "target_id", "target_title", "source", "model", "author", "name", "created")},
             "hits": n, "snippet": _snippet(r.get("markdown") or "", terms)} for n, r in hits[:limit]]


def compare_counts(b: dict, analyses: list[dict]) -> dict:
    """Category counts over all versions: the Lab's own, then each analysis that sent a JSON block. Own pattern names are
    returned apart (they are the analyst's words, not our categories)."""
    cols = [{"source": "Lab (computed)", "id": "lab", "counts": dict(b["totals"])}]
    own = []
    for a in analyses:
        p = a.get("parsed") or {}
        if p.get("categories"):
            counts = {k: 0 for k in CAT_KEYS}
            alls = [c for c in p["categories"] if c["arm"].lower() == "all"]
            for c in (alls or p["categories"]):
                counts[c["key"]] += c["count"]
            cols.append({"source": f"{a['source']}{' · ' + a['model'] if a.get('model') else ''}", "id": a["analysis_id"], "counts": counts})
        if p.get("own_patterns"):
            own.append({"source": a["source"], "id": a["analysis_id"], "name": a.get("name"), "patterns": p["own_patterns"]})
    return {"columns": cols, "own": own}
