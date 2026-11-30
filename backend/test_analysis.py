"""Run: python backend/test_analysis.py"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import analysis  # noqa: E402


def exp_run(problem, arm, diag, mit, text="cause X", rid=None):
    return {"run_id": rid or f"{problem}-{arm}-{diag}-{mit}-{text}", "experiment": "E1", "problem_id": problem, "config_label": arm,
            "diagnosis_pass": diag, "mitigation_pass": mit, "e2e_pass": (diag and mit) if diag is not None and mit is not None else None,
            "diagnosis_text": text, "judge_reasoning": "because", "total_tokens": 1000, "num_llm_calls": 9}


def sim_row(problem, arm, ok, saw, diagnosis="d"):
    return {"problem": problem, "arm": arm, "judge_pass": ok, "reached_fault_line": saw, "diagnosis": diagnosis,
            "termination": "submitted", "tokens": 500, "model_calls": 5}


class CategoryTests(unittest.TestCase):
    def cat(self, **kw):
        base = {"kind": "experiment", "diag": True, "mit": True, "saw": None, "diagnosis": "x"}
        base.update(kw)
        return analysis.category(base)

    def test_experiment_categories(self):
        self.assertEqual(self.cat(), "passed")
        self.assertEqual(self.cat(mit=False), "right_not_fixed")
        self.assertEqual(self.cat(diag=False), "fixed_unnamed")
        self.assertEqual(self.cat(diag=False, mit=False), "wrong_unknown")
        self.assertEqual(self.cat(diag=False, mit=False, diagnosis=""), "no_submit")
        self.assertEqual(self.cat(diag=None), "not_counted")

    def test_sim_categories(self):
        c = lambda **kw: analysis.category({"kind": "sim", "diag": False, "saw": None, "diagnosis": "x", **kw})
        self.assertEqual(c(diag=True), "passed")
        self.assertEqual(c(saw=True), "saw_wrong")
        self.assertEqual(c(saw=False), "not_seen")
        self.assertEqual(c(), "wrong_unknown")
        self.assertEqual(c(diagnosis=" "), "no_submit")
        self.assertEqual(c(diag=None), "not_judged")


class TargetTests(unittest.TestCase):
    def exp(self):
        runs = [exp_run("p1", "base", True, True), exp_run("p1", "base", False, False), exp_run("p1", "new", True, True, rid="a"),
                exp_run("p2", "new", True, False), exp_run("p2", "base", None, None), {**exp_run("p9", "base", True, True), "experiment": "other"}]
        return analysis.from_experiment("E1", runs)

    def test_experiment_builtin(self):
        t = self.exp()
        self.assertEqual(t["arms"], ["base", "new"])
        self.assertEqual(len(t["runs"]), 5)
        b = analysis.builtin(t)
        base = next(v for v in b["versions"] if v["arm"] == "base")
        self.assertEqual((base["diag"]["k"], base["diag"]["n"], base["e2e"]["k"]), (1, 2, 1))
        self.assertEqual(base["categories"]["not_counted"], 1)
        self.assertEqual(b["totals"]["right_not_fixed"], 1)
        self.assertNotIn("saw_wrong", [c["key"] for c in b["categories"]])   # not a cluster category and none counted

    def test_sim_builtin(self):
        job = {"id": "j1", "spec": {"name": "batch", "arms": [{"label": "b"}, {"label": "s"}], "problems": ["p"]}}
        t = analysis.from_sim(job, [sim_row("p", "b", False, False), sim_row("p", "s", True, True), sim_row("p", "s", False, True)])
        b = analysis.builtin(t)
        self.assertEqual(b["metrics"], ["diag", "saw"])
        s = b["versions"][1]
        self.assertEqual((s["diag"]["k"], s["saw"]["k"], s["categories"]["saw_wrong"]), (1, 2, 1))

    def test_raw_markdown(self):
        md = analysis.raw_markdown(self.exp(), "full")
        for part in ("# ReliOps raw data: E1", "## Versions", "## Failure categories", "## Runs", "## What we ask of you", "reliops_analysis",
                     "Judge's reasoning"):
            self.assertIn(part, md)
        self.assertNotIn("Judge's reasoning", analysis.raw_markdown(self.exp(), "compact"))
        self.assertIn("\\|", analysis._cell("a|b"))


class ImportTests(unittest.TestCase):
    MD = ("## Summary\nThe new version anchors less.\n\n```json\n" + json.dumps({"reliops_analysis": {
        "verdict": "new is better", "categories": [{"key": "not_seen", "arm": "all", "count": 7}, {"key": "bogus", "arm": "all", "count": 3},
                                                     {"key": "passed", "arm": "base", "count": 2}],
        "own_patterns": [{"name": "anchored on the first error", "count": 5, "arms": {"base": 4, "new": 1}, "description": "x"}],
        "recommendations": ["check the owner chain"]}}) + "\n```\n")

    def test_parse_block(self):
        p = analysis.parse_block(self.MD)
        self.assertEqual(p["verdict"], "new is better")
        self.assertEqual([c["key"] for c in p["categories"]], ["not_seen", "passed"])   # unknown key dropped
        self.assertEqual(p["own_patterns"][0]["arms"], {"base": 4, "new": 1})
        self.assertIsNone(analysis.parse_block("no block here"))
        self.assertIsNone(analysis.parse_block("```json\n{broken\n```"))

    def test_record_and_search_and_compare(self):
        rec, err = analysis.make_record("experiment", "E1", "E1", "Gemini", "gemini x", "omar", "", self.MD)
        self.assertIsNone(err)
        self.assertEqual((rec["source"], rec["name"]), ("Gemini", "Gemini analysis"))
        self.assertEqual(analysis.make_record("experiment", "E1", "E1", "Claude", "", "", "", " ")[1], "The analysis is empty.")
        self.assertIn("larger", analysis.make_record("sim", "j", "j", "Claude", "", "", "", "x" * (analysis.MAX_MD + 1))[1])
        self.assertEqual(analysis.make_record("weird", "j", "j", "Claude", "", "", "", "x")[1], "Unknown target kind.")
        bogus, _ = analysis.make_record("experiment", "E1", "E1", "NotASource", "", "", "n", "plain text")
        self.assertEqual(bogus["source"], "Other")
        gone = {**bogus, "analysis_id": "z", "deleted": True}
        hits = analysis.search([rec, bogus, gone], "anchors new")
        self.assertEqual([h["analysis_id"] for h in hits], [rec["analysis_id"]])
        self.assertEqual(analysis.search([rec], "x"), [])                 # one-letter terms are ignored
        self.assertEqual(len(analysis.for_target([rec, bogus, gone], "experiment", "E1")), 2)
        b = analysis.builtin(TargetTests().exp())
        cmp = analysis.compare_counts(b, [rec, bogus])
        self.assertEqual([c["source"] for c in cmp["columns"]], ["Lab (computed)", "Gemini · gemini x"])
        self.assertEqual(cmp["columns"][1]["counts"]["not_seen"], 7)
        self.assertEqual(cmp["columns"][1]["counts"]["passed"], 0)       # the "all" rows win over per-version rows
        self.assertEqual(cmp["own"][0]["patterns"][0]["name"], "anchored on the first error")


if __name__ == "__main__":
    unittest.main()
