"""Which branch of ReliOps the Lab runs (chosen per machine), and what that branch adds.

A teammate who builds a variant on their own branch picks that branch in the Lab, and the Lab checks it out in its ReliOps
clone, rebuilds the agent copy in the SREGym clone from it, and offers the branch's new switches. Nothing here changes main
or pushes anything.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import runner

def _git(*args: str, cwd: Path | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd or runner.reliops_dir(), capture_output=True, text=True, timeout=timeout)


def _cloned() -> bool:
    return (runner.reliops_dir() / ".git").exists()


def current() -> dict:
    """What is checked out now, next to what was chosen."""
    out = {"chosen": runner.reliops_branch(), "checked_out": None, "commit": None, "cloned": _cloned()}
    if out["cloned"]:
        out["checked_out"] = runner.git_branch_safe()
        out["commit"] = (runner._git_commit_safe() or "")[:8] or None
    return out


def listing(fetch: bool = True) -> dict:
    """Every branch on GitHub, newest first, with how far it is from main."""
    info = current()
    info.update(branches=[], error=None)
    if not info["cloned"]:
        info["error"] = "No ReliOps clone yet: press Run setup once, then pick a branch."
        return info
    try:
        if fetch:
            r = _git("fetch", "--prune", "origin")
            if r.returncode != 0:
                info["error"] = "Could not reach GitHub, showing the branches seen last time: " + r.stderr.strip()[-300:]
        r = _git("for-each-ref", "--sort=-committerdate", "refs/remotes/origin",
                 "--format=%(refname:lstrip=3)%09%(objectname:short)%09%(committerdate:short)%09%(authorname)")
        for line in r.stdout.splitlines():
            name, sha, date, author = (line.split("\t") + ["", "", ""])[:4]
            if name in ("", "HEAD"):
                continue
            c = _git("rev-list", "--left-right", "--count", f"origin/main...origin/{name}")
            behind, ahead = (c.stdout.split() + ["0", "0"])[:2] if c.returncode == 0 else ("0", "0")
            info["branches"].append({"name": name, "commit": sha, "date": date, "author": author,
                                     "behind_main": int(behind), "ahead_of_main": int(ahead)})
    except (OSError, subprocess.SubprocessError) as e:
        info["error"] = f"git failed: {e}"
    return info


def switches() -> dict[str, str]:
    """Switches the checked-out branch's manifests name that this Lab has no built-in entry for, with their summaries."""
    found: dict[str, str] = {}
    for path in sorted((runner.reliops_dir() / "reliops_agent" / "manifests").glob("*.json")):
        try:
            modules = json.loads(path.read_text(encoding="utf-8"))["modules"]
            for m in modules:
                name = str(m.get("id", ""))
                if not m.get("kernel") and re.fullmatch(r"[A-Z][A-Z0-9_]*", name) and name not in runner.AGENT_SWITCHES:
                    found[name] = f"from the branch manifest {path.name} (reliops_v13): {m.get('summary') or 'no summary'}"
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return found


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name.startswith("-") or _git("check-ref-format", "--branch", name).returncode != 0:
        raise ValueError(f"not a branch name: {name!r}")
    if _git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{name}").returncode != 0:
        raise ValueError(f"GitHub has no branch called {name}. Push it first, then refresh the list.")
    return name


def switch_stream(name: str) -> Iterator[str]:
    """Checks out `name` in the Lab's clone and rebuilds the agent copy from it. Stops at the first step that fails."""
    if not _cloned():
        yield "No ReliOps clone yet: press Run setup once, then pick a branch.\n"
        return
    try:
        fetched = _git("fetch", "--prune", "origin")      # always: a branch already seen may have new commits
        if fetched.returncode != 0:
            yield f"[branch] could not reach GitHub, using what was last fetched: {fetched.stderr.strip()[-300:]}\n"
        name = check_name(name)
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        yield f"[branch] {e}\n"
        return
    repo = runner.reliops_dir()
    dirty = _git("status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty:
        yield (f"[branch] not switched: {repo} has edited files that a switch could overwrite:\n{dirty}\n"
               "Commit them on a branch of your own, or undo them, then try again.\n")
        return
    before = runner.git_branch_safe() or "?"
    had_local = _git("rev-parse", "--verify", "-q", f"refs/heads/{name}").returncode == 0
    r = _git("checkout", name) if had_local else _git("checkout", "--track", "-b", name, f"origin/{name}")
    if r.returncode != 0:
        yield f"[branch] not switched, git checkout failed:\n{r.stderr.strip()}\n"
        return
    r = _git("merge", "--ff-only", f"origin/{name}")
    if r.returncode != 0:
        _git("checkout", before)
        yield (f"[branch] not switched: the local copy of {name} and the one on GitHub have different commits (someone rewrote "
               f"the branch, or committed in {repo}). Still on {before}.\n{r.stderr.strip()}\n")
        return
    runner.set_reliops_branch(name)
    yield f"[branch] now on {name} at {(runner._git_commit_safe() or '?')[:8]} (was {before}).\n"
    yield from rebuild_agent_copy()


def rebuild_agent_copy() -> Iterator[str]:
    """The SREGym clone holds a copy of the agents. ReliOps' own two scripts, from the branch now checked out, rebuild it:
    the Lab keeps no patch or copy logic of its own, so a branch changes them in ReliOps only."""
    repo = runner.reliops_dir()
    if not runner.sregym_dir().is_dir():
        yield "[branch] no SREGym clone yet: press Run setup to finish.\n"
        return
    for step in (["python3", "scripts/apply_sregym_patches.py"], ["bash", "scripts/sync_agent.sh"]):
        result: list[int] = []
        yield from runner._stream(step, cwd=repo, result=result)
        if result and result[0] != 0:
            yield f"[branch] stopped: {step[-1]} failed on this branch (see above). Do not run on it until that is fixed.\n"
            return
    new = switches()
    yield f"[branch] new switches on this branch: {', '.join(new) if new else 'none'}.\n"
    yield "[branch] done. The next run rebuilds the agent image by itself. Every run records the branch and commit.\n"
