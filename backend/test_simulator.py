"""Run: python backend/test_simulator.py  (no cluster, no model: a stand-in batch script)"""

import json
import os
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import runner  # noqa: E402
import simstats  # noqa: E402
import simulator  # noqa: E402
import stats  # noqa: E402


def rows(problem, arm, passes, n, saw=None, na=0):
    return [{"problem": problem, "arm": arm, "judge_pass": i < passes, "reached_fault_line": (i < saw) if saw is not None else None,
             "reads": 10, "not_available": na, "tokens": 1000, "model_calls": 9, "termination": "submitted", "diagnosis": f"d{i}"}
            for i in range(n)]


class StatsTests(unittest.TestCase):
    def test_wilson_matches_lab_stats(self):
        for k, n in [(0, 10), (3, 10), (10, 10), (14, 30)]:
            a, b = simstats.wilson(k, n), stats.wilson(k, n)
            self.assertAlmostEqual(a[0], b[0], places=6)
            self.assertAlmostEqual(a[1], b[1], places=6)

    def test_fisher_known_values(self):
        self.assertAlmostEqual(simstats.fisher_two_sided(5, 10, 0, 10), 0.0325, places=3)
        self.assertAlmostEqual(simstats.fisher_two_sided(4, 10, 0, 10), 0.0867, places=3)
        self.assertAlmostEqual(simstats.fisher_two_sided(3, 10, 3, 10), 1.0, places=6)
        self.assertEqual(simstats.min_clear_gap(10), 5)
        self.assertEqual(simstats.min_clear_gap(3), None)

    def test_sign_test(self):
        self.assertAlmostEqual(simstats.sign_test_two_sided(8, 0), 2 / 256)
        self.assertEqual(simstats.sign_test_two_sided(0, 0), 1.0)

    def test_newcombe_contains_difference(self):
        lo, hi = simstats.newcombe(9, 10, 0, 10)
        self.assertTrue(lo < 0.9 < hi and lo > 0.4)

    def test_clear_gain_is_better(self):
        r = []
        for p in ("a", "b", "c", "d", "e"):
            r += rows(p, "base", 1, 10, saw=2) + rows(p, "new", 8, 10, saw=9)
        rep = simstats.summarize(r, ["base", "new"], ["a", "b", "c", "d", "e"])
        c = rep["comparisons"][0]
        self.assertEqual((c["tone"], c["up"], c["down"]), ("better", 5, 0))
        self.assertAlmostEqual(c["mean_diff"], 0.7)
        self.assertAlmostEqual(c["saw_mean_diff"], 0.7)
        self.assertEqual(rep["min_clear_gap"], 5)
        self.assertEqual(rep["judged_total"], 100)

    def test_mixed_is_no_clear_difference(self):
        r = rows("a", "base", 2, 10) + rows("a", "new", 8, 10) + rows("b", "base", 8, 10) + rows("b", "new", 2, 10)
        mixed = r + rows("c", "base", 5, 10) + rows("c", "new", 5, 10) + rows("d", "base", 7, 10) + rows("d", "new", 3, 10) + rows("e", "base", 3, 10) + rows("e", "new", 7, 10)
        self.assertEqual(simstats.summarize(mixed, ["base", "new"], list("abcde"))["comparisons"][0]["tone"], "same")
        c = simstats.summarize(r, ["base", "new"], ["a", "b"])["comparisons"][0]
        self.assertEqual(c["tone"], "few")
        self.assertAlmostEqual(c["mean_diff"], 0.0)

    def test_bootstrap_is_reproducible(self):
        r = rows("a", "b0", 2, 10) + rows("a", "x", 5, 10) + rows("b", "b0", 1, 10) + rows("b", "x", 6, 10) + rows("c", "b0", 4, 10) + rows("c", "x", 4, 10)
        one = simstats.summarize(r, ["b0", "x"], ["a", "b", "c"])["comparisons"][0]
        two = simstats.summarize(r, ["b0", "x"], ["a", "b", "c"])["comparisons"][0]
        self.assertEqual((one["lo"], one["hi"]), (two["lo"], two["hi"]))

    def test_warnings(self):
        r = rows("a", "base", 1, 3, na=2) + rows("a", "new", 2, 3)
        rep = simstats.summarize(r, ["base", "new"], ["a", "z"], no_reference=["z"])
        kinds = sorted(w["kind"] for w in rep["warnings"])
        self.assertEqual(kinds, ["few_runs", "few_runs", "no_reference", "replay_gaps"])

    def test_unjudged_rows_are_not_counted(self):
        r = rows("a", "base", 1, 4) + [{"problem": "a", "arm": "base", "judge_pass": None, "reads": 1}]
        c = simstats.cells(r)[("a", "base")]
        self.assertEqual((c["runs"], c["n"], c["passes"]), (5, 4, 1))

    def test_exports(self):
        r = rows("a", "base", 1, 10) + rows("a", "new", 7, 10)
        rep = simstats.summarize(r, ["base", "new"], ["a"])
        self.assertIn("a,base,10,10,1", simstats.cells_csv(rep))
        md = simstats.to_markdown(rep, "T")
        self.assertIn("## new against base", md)
        self.assertIn("not a result", md)


FAKE_BATCH = textwrap.dedent('''
    import argparse, json, pathlib, time
    ap = argparse.ArgumentParser(); ap.add_argument("cmd"); ap.add_argument("--spec"); ap.add_argument("--out"); ap.add_argument("--env-file")
    a = ap.parse_args(); out = pathlib.Path(a.out); spec = json.loads(pathlib.Path(a.spec).read_text())
    with open(out / "judged.jsonl", "w") as f:
        for p in spec["problems"]:
            for i, arm in enumerate(spec["arms"]):
                for k in range(spec["repeats"]):
                    f.write(json.dumps({"problem": p, "arm": arm["label"], "arm_index": i, "judge_pass": i == 1 or k == 0,
                                        "reads": 5, "not_available": 0, "termination": "submitted"}) + "\\n")
    (out / "progress.json").write_text(json.dumps({"planned": len(spec["problems"]) * len(spec["arms"]) * spec["repeats"],
                                                    "judged": len(spec["problems"]) * len(spec["arms"]) * spec["repeats"], "state": "done"}))
    (out / "log.txt").write_text("batch done\\n")
''')


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        repo = self.tmp / "repo"
        (repo / "agent" / "react_v9").mkdir(parents=True)
        (repo / "agent" / "react_v9" / "features.py").write_text(
            'SWITCHES = {\n    "TOKEN_LOG": "F12 - logging",\n    # a comment\n    "WIDE_SCOPE": "C-049 - outside the namespace",\n}\n')
        (repo / "agent" / "react_v2").mkdir()
        (repo / "agent" / "react_v2" / "features.py").write_text('SWITCHES = {\n    "TOKEN_LOG": "x",\n}\n')
        (repo / "sim").mkdir()
        (repo / "sim" / "sim_batch.py").write_text(FAKE_BATCH)
        (repo / "sim" / "ground_truth.json").write_text(json.dumps({"p1": "x", "p2": "y"}))
        (repo / "sim" / "markers.json").write_text(json.dumps({"_note": "", "p1": {}}))
        for p in ("p1", "p2", "p3"):
            (repo / "results" / "snapshots" / p / "t240").mkdir(parents=True)
        cas = repo / "results" / "sim" / "transcripts"; cas.mkdir(parents=True); (cas / "p1.jsonl").write_text("{}\n")
        os.environ.update({"RELIOPS_SIM_REPO": str(repo), "RELIOPS_SIM_PYTHON": sys.executable})
        self._merged = runner.merged_env_vars
        runner.merged_env_vars = lambda: {"GEMINI_API_KEY": "k"}
        simulator.SIM_ROOT = self.tmp / "lab-simulator"

    def tearDown(self):
        runner.merged_env_vars = self._merged
        for k in ("RELIOPS_SIM_REPO", "RELIOPS_SIM_PYTHON"):
            os.environ.pop(k, None)

    def body(self, **kw):
        b = {"name": "Scope test", "agent_dir": "agent/react_v9", "repeats": 3, "slots": 2, "problems": ["p1", "p3"],
             "arms": [{"label": "base", "switches": ["TOKEN_LOG"]}, {"label": "scope", "switches": ["TOKEN_LOG", "WIDE_SCOPE"]}]}
        b.update(kw)
        return b

    def test_readiness(self):
        info = simulator.readiness()
        self.assertTrue(info["ready"], info["checks"])
        self.assertEqual([a["name"] for a in info["agents"]], ["react_v9", "react_v2"])
        self.assertEqual([s["name"] for s in info["agents"][0]["switches"]], ["TOKEN_LOG", "WIDE_SCOPE"])
        probs = {p["id"]: p for p in info["problems"]}
        self.assertEqual(sorted(probs), ["p1", "p2", "p3"])
        self.assertTrue(probs["p1"]["reference"] and probs["p1"]["marker"])
        self.assertFalse(probs["p3"]["reference"])

    def test_validate_errors(self):
        for kw, frag in [({"agent_dir": "agent/nope"}, "agent folder"), ({"problems": ["zz"]}, "No snapshot"),
                         ({"arms": [{"label": "a", "switches": ["NOPE"]}]}, "no switch"),
                         ({"arms": [{"label": "a", "switches": []}, {"label": "a", "switches": []}]}, "Two versions"),
                         ({"repeats": 99}, "Repeats"), ({"model": "openai/x"}, "Gemini"), ({"problems": []}, "at least one")]:
            spec, err = simulator.validate(self.body(**kw))
            self.assertIsNone(spec)
            self.assertIn(frag, err)

    def test_start_list_job_stop(self):
        spec, err = simulator.validate(self.body())
        self.assertIsNone(err)
        job_id, err = simulator.start(spec)
        self.assertIsNone(err)
        for _ in range(100):
            if not simulator.running():
                break
            time.sleep(0.05)
        jobs = simulator.list_jobs()
        self.assertEqual((jobs[0]["id"], jobs[0]["state"], jobs[0]["judged"], jobs[0]["planned"]), (job_id, "done", 12, 12))
        out = simulator.job(job_id)
        c = out["report"]["comparisons"][0]
        self.assertEqual((c["arm"], c["base"], c["up"]), ("scope", "base", 2))
        self.assertTrue(any(w["kind"] == "no_reference" for w in out["report"]["warnings"]))
        self.assertEqual(out["log"], ["batch done"])
        self.assertIsNone(simulator.stop(job_id))
        self.assertTrue((simulator.SIM_ROOT / job_id / "STOP").exists())
        self.assertIsNone(simulator.job("../etc"))
        self.assertEqual(simulator.stop("bad id"), "No such batch.")

    def test_estimate(self):
        e = simulator.estimate(9, 2, 10, 4)
        self.assertEqual(e["runs"], 180)
        self.assertEqual(e["hours"], 3.0)


if __name__ == "__main__":
    unittest.main()
