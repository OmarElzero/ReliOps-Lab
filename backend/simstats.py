"""Statistics for the Simulator page (replay-simulator screening, ReliOps sim/sim_batch.py).

Input: the judged rows of one batch (judged.jsonl): one dict per valid simulator run with arm, problem, judge_pass (True,
False or None when the problem has no reference answer), reached_fault_line (None when the problem has no evidence
marker), reads, not_available, tokens, model_calls, termination.

Output, all computed here, nothing by hand:
  * per (problem, arm): diagnosis passes k of n with a Wilson 95% interval; how often the run read the fault line ("saw
    the evidence"); reads the replay could not answer; tokens and model calls per run; runs that did not submit;
  * per arm: pooled pass rate (Wilson), the mean of per-problem rates (each problem counts once), the same for "saw";
  * per comparison (every arm against the base arm): per problem the difference in pass rate with a Newcombe 95%
    interval and a two-sided Fisher exact p; over problems the mean difference with a problem-level bootstrap 95%
    interval, problems better / worse / equal and an exact sign test on them; a plain-language verdict;
  * warnings that limit trust: cells with more than 10% of reads unanswered, cells with fewer than 5 runs, problems with
    no reference answer.

Runs of one arm on one problem are independent draws (not paired by cell), so the tests are for two independent
proportions. It is a screening on development data: the verdict is an indicator, never a read-out.

Pure standard library, like stats.py.
"""
from __future__ import annotations

import math
import random
from collections import defaultdict

Z = 1.96                       # as stats.wilson, so the two tabs agree
NOT_AVAILABLE_LIMIT = 0.10     # the backtest's rule: at most 10% of reads may end as "not available"
FEW_RUNS = 5
MIN_PROBLEMS = 5              # below this a bootstrap over problems is too narrow to trust
BOOT = 2000
SEED = 20261129


def wilson(k: int, n: int) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + Z * Z / n
    c = (p + Z * Z / (2 * n)) / d
    h = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def newcombe(k1: int, n1: int, k0: int, n0: int) -> tuple[float, float]:
    """95% interval for p1 - p0 from the two Wilson intervals (Newcombe's method 10)."""
    p1, p0 = k1 / n1, k0 / n0
    l1, u1 = wilson(k1, n1)
    l0, u0 = wilson(k0, n0)
    d = p1 - p0
    return (d - math.sqrt((p1 - l1) ** 2 + (u0 - p0) ** 2), d + math.sqrt((u1 - p1) ** 2 + (p0 - l0) ** 2))


def fisher_two_sided(k1: int, n1: int, k0: int, n0: int) -> float:
    """Exact two-sided p for a 2x2 table (passes k1 of n1 against k0 of n0): sum of the tables at most as likely."""
    total, K = n1 + n0, k1 + k0
    lo, hi = max(0, K - n0), min(K, n1)
    denom = math.comb(total, K)

    def prob(x: int) -> float:
        return math.comb(n1, x) * math.comb(n0, K - x) / denom
    obs = prob(k1)
    return min(1.0, sum(prob(x) for x in range(lo, hi + 1) if prob(x) <= obs * (1 + 1e-9)))


def sign_test_two_sided(up: int, down: int) -> float:
    n = up + down
    if n == 0:
        return 1.0
    k = min(up, down)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(0, k + 1)) / 2 ** n)


def min_clear_gap(n: int) -> int | None:
    """Smallest gap g such that 0 of n against g of n gives Fisher p < 0.05 (the best case for one problem)."""
    for g in range(1, n + 1):
        if fisher_two_sided(g, n, 0, n) < 0.05:
            return g
    return None


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def cells(rows: list[dict]) -> dict:
    out: dict = {}
    by = defaultdict(list)
    for r in rows:
        by[(r.get("problem"), r.get("arm"))].append(r)
    for (p, a), rs in by.items():
        judged = [r for r in rs if isinstance(r.get("judge_pass"), bool)]
        k = sum(r["judge_pass"] for r in judged)
        n = len(judged)
        marked = [r for r in rs if isinstance(r.get("reached_fault_line"), bool)]
        reads = sum(int(r.get("reads") or 0) for r in rs)
        na = sum(int(r.get("not_available") or 0) for r in rs)
        lo, hi = wilson(k, n) if n else (None, None)
        out[(p, a)] = {
            "problem": p, "arm": a, "runs": len(rs), "n": n, "passes": k, "rate": k / n if n else None, "lo": lo, "hi": hi,
            "saw": sum(r["reached_fault_line"] for r in marked) if marked else None, "saw_n": len(marked) if marked else None,
            "saw_rate": (sum(r["reached_fault_line"] for r in marked) / len(marked)) if marked else None,
            "reads": reads, "not_available": na, "na_rate": na / reads if reads else 0.0,
            "tokens": _mean([r.get("tokens") for r in rs]), "calls": _mean([r.get("model_calls") for r in rs]),
            "no_submit": sum((r.get("termination") or "") != "submitted" for r in rs),
            "runs_list": [{"pass": r.get("judge_pass"), "saw": r.get("reached_fault_line"), "diagnosis": (r.get("diagnosis") or "")[:600],
                           "termination": r.get("termination"), "calls": r.get("model_calls")} for r in rs],
        }
    return out


def _boot_ci(diffs: list[float]) -> tuple[float | None, float | None]:
    if len(diffs) < 2:
        return (None, None)
    rng = random.Random(SEED)
    m = len(diffs)
    means = sorted(sum(diffs[rng.randrange(m)] for _ in range(m)) / m for _ in range(BOOT))
    return (means[int(0.025 * BOOT)], means[int(0.975 * BOOT) - 1])


def compare(cs: dict, problems: list[str], arm: str, base: str) -> dict:
    per, diffs, saw_diffs = [], [], []
    up = down = same = 0
    for p in problems:
        a, b = cs.get((p, arm)), cs.get((p, base))
        if not a or not b or not a["n"] or not b["n"]:
            continue
        d = a["rate"] - b["rate"]
        lo, hi = newcombe(a["passes"], a["n"], b["passes"], b["n"])
        pv = fisher_two_sided(a["passes"], a["n"], b["passes"], b["n"])
        sd = (a["saw_rate"] - b["saw_rate"]) if a["saw_rate"] is not None and b["saw_rate"] is not None else None
        per.append({"problem": p, "diff": d, "lo": lo, "hi": hi, "p": pv, "clear": pv < 0.05, "saw_diff": sd,
                    "arm_k": a["passes"], "arm_n": a["n"], "base_k": b["passes"], "base_n": b["n"]})
        diffs.append(d)
        if sd is not None:
            saw_diffs.append(sd)
        if d > 1e-12:
            up += 1
        elif d < -1e-12:
            down += 1
        else:
            same += 1
    mean = _mean(diffs)
    lo, hi = _boot_ci(diffs)
    sp = sign_test_two_sided(up, down)
    if mean is None:
        verdict, tone = "Not enough judged runs to compare.", "none"
    elif len(per) < MIN_PROBLEMS:
        verdict, tone = f"Too few problems ({len(per)}) for an overall verdict: read each row.", "few"
    elif lo is not None and lo > 0:
        verdict, tone = f"Indicator: {arm} diagnoses better than {base}.", "better"
    elif hi is not None and hi < 0:
        verdict, tone = f"Indicator: {arm} diagnoses worse than {base}.", "worse"
    else:
        verdict, tone = f"No clear difference between {arm} and {base}.", "same"
    clear_up = sum(1 for x in per if x["clear"] and x["diff"] > 0)
    clear_down = sum(1 for x in per if x["clear"] and x["diff"] < 0)
    return {"arm": arm, "base": base, "per_problem": per, "mean_diff": mean, "lo": lo, "hi": hi, "problems": len(per),
            "up": up, "down": down, "same": same, "sign_p": sp, "clear_up": clear_up, "clear_down": clear_down,
            "saw_mean_diff": _mean(saw_diffs), "verdict": verdict, "tone": tone}


def summarize(rows: list[dict], arms: list[str], problems: list[str], base: str | None = None,
              no_reference: list[str] | None = None) -> dict:
    base = base or (arms[0] if arms else None)
    cs = cells(rows)
    arm_summary = []
    for a in arms:
        mine = [c for (p, aa), c in cs.items() if aa == a]
        k = sum(c["passes"] for c in mine)
        n = sum(c["n"] for c in mine)
        reads = sum(c["reads"] for c in mine)
        lo, hi = wilson(k, n) if n else (None, None)
        arm_summary.append({"arm": a, "passes": k, "n": n, "rate": k / n if n else None, "lo": lo, "hi": hi,
                            "macro": _mean([c["rate"] for c in mine]), "saw_macro": _mean([c["saw_rate"] for c in mine]),
                            "na_rate": sum(c["not_available"] for c in mine) / reads if reads else 0.0,
                            "tokens": _mean([c["tokens"] for c in mine]), "calls": _mean([c["calls"] for c in mine]),
                            "no_submit": sum(c["no_submit"] for c in mine), "runs": sum(c["runs"] for c in mine)})
    comparisons = [compare(cs, problems, a, base) for a in arms if a != base] if base else []
    warnings = []
    for c in cs.values():
        if c["reads"] and c["na_rate"] > NOT_AVAILABLE_LIMIT:
            warnings.append({"kind": "replay_gaps", "problem": c["problem"], "arm": c["arm"],
                             "text": f"{c['problem']} / {c['arm']}: {c['na_rate']:.0%} of reads had no recorded answer (limit 10%); treat this cell with care."})
        if 0 < c["n"] < FEW_RUNS:
            warnings.append({"kind": "few_runs", "problem": c["problem"], "arm": c["arm"],
                             "text": f"{c['problem']} / {c['arm']}: only {c['n']} judged runs."})
    for p in no_reference or []:
        if p in problems:
            warnings.append({"kind": "no_reference", "problem": p, "arm": None,
                             "text": f"{p}: no reference answer, so its runs are not judged."})
    reps = [c["n"] for c in cs.values() if c["n"]]
    typical = sorted(reps)[len(reps) // 2] if reps else 0
    return {"base": base, "arms": arm_summary, "comparisons": comparisons, "warnings": warnings,
            "cells": [{k: v for k, v in c.items()} for c in cs.values()],
            "runs_total": len(rows), "judged_total": sum(1 for r in rows if isinstance(r.get("judge_pass"), bool)),
            "typical_n": typical, "min_clear_gap": min_clear_gap(typical) if typical else None}


def cells_csv(report: dict) -> str:
    import csv, io
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(["problem", "arm", "runs", "judged", "passes", "rate", "wilson_lo", "wilson_hi", "saw_evidence", "saw_n",
                "reads", "not_available", "tokens_mean", "calls_mean", "no_submit"])
    for c in sorted(report["cells"], key=lambda c: (c["problem"], c["arm"])):
        r = lambda v: "" if v is None else round(v, 4)
        w.writerow([c["problem"], c["arm"], c["runs"], c["n"], c["passes"], r(c["rate"]), r(c["lo"]), r(c["hi"]),
                    "" if c["saw"] is None else c["saw"], "" if c["saw_n"] is None else c["saw_n"], c["reads"],
                    c["not_available"], r(c["tokens"]), r(c["calls"]), c["no_submit"]])
    return f.getvalue()


def to_markdown(report: dict, title: str) -> str:
    pct = lambda v: "—" if v is None else f"{100 * v:.0f}%"
    pts = lambda v: "—" if v is None else f"{100 * v:+.0f}"
    lines = [f"# {title}", "", "Replay-simulator screening on development data: an indicator, not a result. The cluster decides.", "",
             "## Arms", "", "| Arm | Diagnosis passes | Rate (95% CI) | Mean of per-problem rates | Saw the evidence | Reads unanswered |",
             "|---|---|---|---|---|---|"]
    for a in report["arms"]:
        ci = f"{pct(a['rate'])} ({pct(a['lo'])} to {pct(a['hi'])})" if a["n"] else "—"
        lines.append(f"| {a['arm']} | {a['passes']}/{a['n']} | {ci} | {pct(a['macro'])} | {pct(a['saw_macro'])} | {pct(a['na_rate'])} |")
    for c in report["comparisons"]:
        ci = f"{pts(c['lo'])} to {pts(c['hi'])}" if c["lo"] is not None else "—"
        lines += ["", f"## {c['arm']} against {c['base']}", "", f"**{c['verdict']}** Mean difference {pts(c['mean_diff'])} points "
                  f"(95% CI {ci}, bootstrap over {c['problems']} problems); better on {c['up']}, worse on {c['down']}, equal on {c['same']} "
                  f"(sign test p = {c['sign_p']:.3f}).", "", "| Problem | Arm | Base | Difference (95% CI) | Fisher p |", "|---|---|---|---|---|"]
        for x in sorted(c["per_problem"], key=lambda x: -x["diff"]):
            lines.append(f"| `{x['problem']}` | {x['arm_k']}/{x['arm_n']} | {x['base_k']}/{x['base_n']} | {pts(x['diff'])} "
                         f"({pts(x['lo'])} to {pts(x['hi'])}) | {x['p']:.3f} |")
    if report["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w['text']}" for w in report["warnings"]]
    return "\n".join(lines) + "\n"
