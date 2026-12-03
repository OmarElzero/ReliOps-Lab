"""Run: python3 -I backend/test_v2.py  (from the repo root; the API tests need fastapi + httpx)"""

import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import audit  # noqa: E402
import campaign  # noqa: E402
import export  # noqa: E402
import firebase_sync  # noqa: E402
import runner  # noqa: E402
import stats  # noqa: E402
import store  # noqa: E402


def run(i, problem, rep, passed, label="base", cls="exploration", judge="j", **kw):
    r = {"run_id": f"r{i}", "timestamp_utc": f"2026-10-29T10:00:{i % 60:02d}Z", "problem_id": problem,
         "repeat_index": rep, "agent_id": "reliops_v1", "model_id": "m", "action_space": "typed",
         "config_label": label, "run_class": cls, "judge_model_id": judge, "e2e_pass": passed,
         "diagnosis_pass": passed, "diagnosis_text": f"text {i}"}
    r.update(kw)
    return r


class KappaTests(unittest.TestCase):
    def test_values(self):
        self.assertAlmostEqual(stats.cohen_kappa([True, True, False, False], [True, False, False, False]), 0.5)
        self.assertAlmostEqual(stats.cohen_kappa([True, False, True], [True, False, True]), 1.0)
        self.assertIsNone(stats.cohen_kappa([True, True], [True, True]))  # chance agreement is 1: undefined
        self.assertIsNone(stats.cohen_kappa([], []))

    def test_summary_failure_tags_and_cost(self):
        runs = [run(1, "p1", 1, False, failure_mode_tag="wrong-mechanism", total_tokens=100, num_llm_calls=4),
                run(2, "p2", 1, False, total_tokens=300, num_llm_calls=6),
                run(3, "p3", 1, True, total_tokens=200, num_llm_calls=5)]
        (g,) = stats.summarize(runs)
        self.assertEqual(g["failure_tags"], {"wrong-mechanism": 1})
        self.assertEqual(g["failures_untagged"], 1)
        self.assertAlmostEqual(g["mean_tokens"], 200)
        self.assertAlmostEqual(g["tokens_per_resolved"], 600)  # all tokens spent / 1 pass


class JudgeAuditTests(unittest.TestCase):
    def test_agreement_kappa_and_pairs(self):
        runs = [run(i, f"p{i}", 1, v) for i, v in enumerate([True, True, False, False], start=1)]
        labels = [{"run_id": f"r{i}", "correct": v} for i, v in enumerate([True, False, False, False], start=1)]
        rejudges = [{"run_id": f"r{i}", "judge_model_id": "strong", "success": v}
                    for i, v in enumerate([True, False, False, False], start=1)]
        res = audit.judge_audit(runs, labels, rejudges)
        by = {j["judge"]: j for j in res["judges"]}
        self.assertEqual(by["strong"]["agree"], 4)
        self.assertAlmostEqual(by["strong"]["kappa"], 1.0)
        self.assertEqual((by["j"]["tp"], by["j"]["fp"], by["j"]["tn"], by["j"]["fn"]), (1, 1, 2, 0))
        self.assertAlmostEqual(by["j"]["kappa"], 0.5)
        self.assertEqual(res["pairs"][0]["n"], 4)
        self.assertTrue(res["warnings"])  # fewer than 30 labels

    def test_label_queue_hides_verdict_and_skips_labelled(self):
        runs = [run(1, "p1", 1, True), run(2, "p2", 1, False), run(3, "p3", 1, True, diagnosis_text="  ")]
        q = audit.label_queue(runs, [{"run_id": "r1", "correct": True}])
        self.assertEqual([i["run_id"] for i in q], ["r2"])
        self.assertNotIn("diagnosis_pass", q[0])
        self.assertNotIn("e2e_pass", q[0])


class StandingAuditTests(unittest.TestCase):
    def test_floor_comparison_and_controls(self):
        floor = [run(i, f"p{i % 5}", 1, i < 3, label="dumb-baseline") for i in range(10)]   # 30%
        strong = [run(100 + i, f"p{i}", 1, True, label="F7") for i in range(20)]            # 100%
        weak = [run(200 + i, f"p{i % 5}", 1, i < 4, label="F2") for i in range(10)]         # 40%
        control = [run(300, "no_fault_hotel", 1, True, label="F7")]
        res = audit.standing_audit(floor + strong + weak + control)
        by = {r["config_label"]: r for r in res["rows"]}
        self.assertEqual(by["F7"]["floor_status"], "clearly above floor")
        self.assertEqual(by["F2"]["floor_status"], "NOT clearly above floor")
        self.assertEqual((by["F7"]["control_runs"], by["F7"]["control_passes"]), (1, 1))
        self.assertNotIn("dumb-baseline", by)

    def test_no_floor_is_not_a_pass(self):
        res = audit.standing_audit([run(1, "p1", 1, True, label="F7")])
        self.assertEqual(res["rows"][0]["floor_status"], "no floor runs yet")
        self.assertTrue(any("No no-fault control" in n for n in res["notes"]))

    def test_control_detection(self):
        self.assertTrue(audit.is_control("hotel_no_fault_control"))
        self.assertFalse(audit.is_control("configmap_drift_hotel_reservation"))


class CampaignTests(unittest.TestCase):
    MANIFEST = {"manifest_id": "m1", "problems": ["a", "b"], "repeat_n": 2, "agent_id": "reliops_v1", "model_id": "m",
                "action_space": "typed", "judge_model_id": "j", "config_label": "base", "git_commit": "abc12345"}

    def test_grid_statuses(self):
        runs = [run(1, "a", 1, True, manifest_id="m1"), run(2, "a", 2, False, manifest_id="m1"),
                run(3, "b", 1, None, manifest_id="m1"), run(4, "b", 2, True, manifest_id="other")]
        g = campaign.grid(self.MANIFEST, runs)
        st = {(c["problem"], c["repeat"]): c["status"] for c in g["cells"]}
        self.assertEqual(st, {("a", 1): "pass", ("a", 2): "fail", ("b", 1): "incomplete", ("b", 2): "missing"})
        self.assertEqual(set(g["todo"]), {("b", 1), ("b", 2)})

    def test_slices_partition_the_cells(self):
        cells = campaign.all_cells({"problems": ["a", "b", "c"], "repeat_n": 3})
        parts = [campaign.slice_cells(cells, k, 4) for k in range(1, 5)]
        flat = [c for p in parts for c in p]
        self.assertEqual(sorted(flat), sorted(cells))
        self.assertEqual(len(flat), len(set(flat)))
        with self.assertRaises(ValueError):
            campaign.slice_cells(cells, 5, 4)

    def test_verify_run_flags_mismatches(self):
        with mock.patch.object(campaign, "git_commit", return_value="abc12345"), \
             mock.patch.object(campaign, "agent_dirty", return_value=False):
            ok = campaign.verify_run(self.MANIFEST, agent_id="reliops_v1", model_id="m", action_space="typed",
                                     judge_model_id="j", config_label="base", problems=["a"])
            self.assertEqual(ok, [])
            bad = campaign.verify_run(self.MANIFEST, agent_id="reliops_v1", model_id="m", action_space="typed",
                                      judge_model_id="other-judge", config_label="base", problems=["a", "zzz"])
            self.assertEqual(len(bad), 2)
        with mock.patch.object(campaign, "git_commit", return_value="ffff0000"), \
             mock.patch.object(campaign, "agent_dirty", return_value=True):
            bad = campaign.verify_run(self.MANIFEST, agent_id="reliops_v1", model_id="m", action_space="typed",
                                      judge_model_id="j", config_label="base", problems=["a"])
            self.assertEqual(len(bad), 2)  # different commit, and a dirty tree

    def test_create_manifest_rules(self):
        kw = dict(name="", agent_id="x", model_id="m", action_space="typed", judge_model_id="j", repeat_n=3,
                  created_by="o", problems=["b", "a", "a"])
        with mock.patch.object(campaign, "agent_dirty", return_value=True):
            with self.assertRaises(ValueError):
                campaign.create_manifest(config_label="base", **kw)
        with mock.patch.object(campaign, "agent_dirty", return_value=False), \
             mock.patch.object(campaign, "git_commit", return_value="abc"):
            with self.assertRaises(ValueError):
                campaign.create_manifest(config_label="  ", **kw)
            m = campaign.create_manifest(config_label="base", **kw)
        self.assertEqual(m["problems"], ["a", "b"])
        self.assertEqual(m["problems_hash"], campaign.problems_hash(["a", "b"]))
        self.assertEqual(campaign.problems_hash(["a", "b"]), campaign.problems_hash(["b", "a"]))


class TmpRepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for target in ("reliops_dir",):
            p = mock.patch.object(runner, target, return_value=self.tmp)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(firebase_sync, "list_runs_ex", return_value={"runs": None, "live": False, "error": None, "synced_at": None})
        p.start()
        self.addCleanup(p.stop)
        for name, ret in (("list_docs", None), ("write_doc", "not written: test"), ("read_story", None),
                          ("write_story", "not written: test")):
            p = mock.patch.object(firebase_sync, name, return_value=ret)
            p.start()
            self.addCleanup(p.stop)


class KeyPoolTests(unittest.TestCase):
    def test_off_by_default_and_round_robin_when_named(self):
        import runner
        self.assertEqual(runner.key_pool({"GEMINI_API_KEY": "a"}), [])
        runner._key_counter = 0
        self.assertIsNone(runner.next_key(runner.key_pool({"RELIOPS_KEY_POOL": "K1", "K1": "a"})))   # one key: nothing to rotate
        env = {"RELIOPS_KEY_POOL": "K1,K2,K3", "RELIOPS_KEY_OWNERS": "omar,sara", "K1": "a", "K2": "b", "K3": "c"}
        pool = runner.key_pool(env)
        got = [runner.next_key(pool) for _ in range(4)]
        self.assertEqual([g[0] for g in got], [0, 1, 2, 0])
        self.assertEqual([g[1]["owner"] for g in got], ["omar", "sara", "K3", "omar"])
        self.assertEqual(len(runner.key_pool({**env, "K2": ""})), 2)         # a listed key with no value is skipped


class KeyHealthTests(unittest.TestCase):
    def setUp(self):
        import runner
        self.r = runner
        self.state = {}
        runner.KEY_STATE_PROVIDER = lambda: self.state
        runner._key_counter = 0
        self.addCleanup(lambda: setattr(runner, "KEY_STATE_PROVIDER", None))

    def test_classification(self):
        c = self.r.classify_key_problem
        self.assertEqual(c("429 RESOURCE_EXHAUSTED: quota exceeded for RequestsPerDay")["status"], "exhausted")
        daily = c("RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel", now=0)
        self.assertGreater(daily["until"], 3600)
        self.assertEqual(c("RateLimitError 429 requests per minute", now=0)["until"], 120)
        self.assertEqual(c("PERMISSION_DENIED: API key not valid")["status"], "dead")
        self.assertEqual(c("status ACCOUNT_STATE_INVALID")["until"], None)
        self.assertIsNone(c("everything fine, 4290 files"))

    def test_rotation_skips_dead_and_resting_then_raises(self):
        import time
        env = {"RELIOPS_KEY_POOL": "K1,K2,K3", "K1": "a", "K2": "b", "K3": "c"}
        pool = self.r.key_pool(env)
        self.state = {"K2": {"status": "dead"}, "K1": {"status": "exhausted", "until": time.time() + 600}}
        self.assertEqual(self.r.next_key(pool)[1]["var"], "K3")
        self.assertEqual(self.r.next_key(pool)[1]["var"], "K3")
        self.state["K3"] = {"status": "dead"}
        with self.assertRaises(self.r.KeyPoolEmpty):
            self.r.next_key(pool)
        self.assertAlmostEqual(self.r.pool_wait_until(pool), self.state["K1"]["until"])
        self.state["K1"] = {"status": "exhausted", "until": time.time() - 1}     # rested
        self.assertEqual(self.r.next_key(pool)[1]["var"], "K1")
        self.state = {"K1": {"status": "dead"}, "K2": {"status": "dead"}, "K3": {"status": "dead"}}
        self.assertIsNone(self.r.pool_wait_until(pool))


class StoreTests(TmpRepoCase):
    def test_latest_wins_and_history_is_kept(self):
        store.append("labels", {"run_id": "r1", "correct": True})
        store.append("labels", {"run_id": "r1", "correct": False})
        store.append("labels", {"run_id": "r2", "correct": True})
        latest = {r["run_id"]: r["correct"] for r in store.read("labels")}
        self.assertEqual(latest, {"r1": False, "r2": True})
        self.assertEqual(len((self.tmp / "results" / "gui_labels.jsonl").read_text().splitlines()), 3)

    def test_rejudge_key_is_run_and_judge(self):
        store.append("rejudges", {"run_id": "r1", "judge_model_id": "a", "success": True})
        store.append("rejudges", {"run_id": "r1", "judge_model_id": "b", "success": False})
        self.assertEqual(len(store.read("rejudges")), 2)


class CardTests(TmpRepoCase):
    def test_cards_list_read_and_section(self):
        d = self.tmp / "experiments" / "problem-cards"
        d.mkdir(parents=True)
        (d / "TEMPLATE.md").write_text("# t")
        (d / "p1.md").write_text("# card\n\nStatus: **draft**. x\n\n## 3. Mechanics\nm\n\n## 4. What a correct diagnosis must say\n- D1 thing\n\n## 5. Fix\nf\n")
        self.assertEqual(runner.list_cards(), [{"problem_id": "p1", "status": "draft"}])
        card = runner.read_card("p1")
        self.assertIn("D1 thing", runner.card_section(card, 4))
        self.assertNotIn("Fix", runner.card_section(card, 4).replace("What a correct", ""))
        self.assertIsNone(runner.read_card("../etc/passwd"))
        self.assertIsNone(runner.read_card("nope"))


class CostTests(TmpRepoCase):
    def test_transcript_stats(self):
        t = self.tmp / "external" / "envs" / "sregym" / "x.jsonl"
        t.parent.mkdir(parents=True)
        t.write_text("\n".join(json.dumps(r) for r in [
            {"type": "model_call", "usage": {"prompt_tokens": 10, "completion_tokens": 2}},
            {"type": "action"}, {"type": "model_call", "usage": {"prompt_tokens": 20, "completion_tokens": 3}},
            {"type": "submit"}]))
        self.assertEqual(runner.transcript_stats("x.jsonl"), {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35,
                                                              "num_llm_calls": 2, "num_tool_calls": 1})
        self.assertEqual(runner.transcript_stats(None), {})
        self.assertEqual(runner.transcript_stats("missing.jsonl"), {})


class RejudgePlumbingTests(TmpRepoCase):
    def test_stream_rejudge_stores_verdicts_but_never_dry_run(self):
        sregym = self.tmp / "external" / "envs" / "sregym"
        sregym.mkdir(parents=True)
        script = self.tmp / "fake_rejudge.py"
        script.write_text(
            "import sys, json\n"
            "a = sys.argv\n"
            "inp, out = a[a.index('--in')+1], a[a.index('--out')+1]\n"
            "rows = [json.loads(l) for l in open(inp)]\n"
            "with open(out, 'w') as f:\n"
            "    for r in rows:\n"
            "        f.write(json.dumps({'run_id': r['run_id'], 'problem_id': r['problem_id'], 'judge_model_id': 'real', 'success': True,\n"
            "            'judgment': 'True', 'composite_score': 0.9, 'dimensions': {'D1': {'score': 1.0}}, 'reasoning': 'ok', 'checklist': []}) + '\\n')\n"
            "    f.write(json.dumps({'run_id': 'x', 'judge_model_id': 'dry-run', 'success': True}) + '\\n')\n")
        got = []
        # run the script with the current python instead of `uv run python`
        real_stream = runner._stream
        def fake_stream(cmd, **kw):
            return real_stream([sys.executable, *cmd[3:]], **kw)
        with mock.patch.object(runner, "_stream", side_effect=fake_stream), \
             mock.patch.object(runner, "merged_env_vars", return_value={}):
            out = "".join(runner.stream_rejudge("gemini/strong", [{"run_id": "r1", "problem_id": "p", "submission": "t"}],
                                                on_result=got.append, script=script))
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["run_id"], got[0]["judge_model_id"], got[0]["d1"]), ("r1", "gemini/strong", 1.0))
        self.assertIn("stored 1 re-judge verdict", out)


class ExportTests(unittest.TestCase):
    def test_svg_is_valid_xml_and_csv_has_header(self):
        groups = stats.summarize([run(i, f"p{i}", 1, i % 2 == 0) for i in range(6)])
        svg = export.summary_svg(groups, "e2e_pass")
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertIn("3/6", svg)
        self.assertTrue(export.summary_csv(groups).startswith("config_label,"))
        ET.fromstring(export.summary_svg([], "e2e_pass"))  # empty chart still valid


class ApiTests(TmpRepoCase):
    def setUp(self):
        super().setUp()
        try:
            from fastapi.testclient import TestClient
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi/httpx not available: {e}")
        self.client = TestClient(app_module.app)
        (self.tmp / "results").mkdir()
        rows = []
        for i in range(1, 5):
            rows.append({"run_id": f"r{i}", "timestamp_utc": f"2026-10-29T10:00:{i:02d}Z", "problem_id": f"p{i}", "agent_id": "reliops_v1",
                         "model_id": "m", "judge_model_id": "j", "action_space": "typed", "config_label": "base", "run_class": "exploration",
                         "repeat_index": 1, "repeat_n": 1, "diagnosis_text": f"diag {i}",
                         "row": {"Diagnosis.success": str(i % 2 == 0), "Mitigation.success": "True"}})
        (self.tmp / "results" / "gui_runs.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def test_refuses_foreign_host_and_cross_site_post(self):
        r = self.client.get("/api/config", headers={"host": "evil.example.com"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/reviews", json={}, headers={"origin": "https://evil.example.com"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client.get("/api/config", headers={"host": "localhost:8765"}).status_code, 200)

    def test_review_label_audit_flow(self):
        c = self.client
        self.assertEqual(c.post("/api/review", json={"run_id": "r1", "failure_mode_tag": "bogus"}).status_code, 400)
        self.assertTrue(c.post("/api/review", json={"run_id": "r1", "failure_mode_tag": "wrong-mechanism", "first_bad_step": 3, "note": "n", "reviewer": "o"}).json()["ok"])
        runs = {r["run_id"]: r for r in c.get("/api/results").json()["runs"]}
        self.assertEqual((runs["r1"]["failure_mode_tag"], runs["r1"]["first_bad_step"]), ("wrong-mechanism", 3))
        q = c.get("/api/label_queue").json()
        self.assertEqual(len(q["queue"]), 4)
        self.assertNotIn("diagnosis_pass", q["queue"][0])
        for i in range(1, 5):
            c.post("/api/label", json={"run_id": f"r{i}", "correct": i % 2 == 0, "labeler": "o"})
        a = c.get("/api/judge_audit").json()
        self.assertEqual(a["labeled"], 4)
        self.assertAlmostEqual(a["judges"][0]["kappa"], 1.0)
        self.assertEqual(c.get("/api/label_queue").json()["queue"], [])

    def test_frozen_flow_and_refusals(self):
        c = self.client
        with mock.patch.object(campaign, "agent_dirty", return_value=False), mock.patch.object(campaign, "git_commit", return_value="abc"):
            body = {"agent_id": "reliops_v1", "model_id": "m", "action_space": "typed", "judge_model_id": "j",
                    "config_label": "base", "problems": ["p1", "p2"], "repeat_n": 2}
            m = c.post("/api/manifest", json=body).json()["manifest"]
            g = c.get("/api/campaign", params={"manifest_id": m["manifest_id"], "k": 1, "n": 2}).json()
            self.assertEqual(g["counts"]["missing"], 4)
            self.assertEqual(len(g["slice"]["cells"]), 2)
            self.assertEqual(c.get("/api/campaign", params={"manifest_id": "nope"}).status_code, 404)
            # refused: wrong judge
            r = c.get("/api/run", params={"agent": "reliops_v1", "model": "m", "judge_model": "other", "problems": "p1",
                                          "action_space": "typed", "config_label": "base", "manifest_id": m["manifest_id"]})
            self.assertIn("REFUSED", r.text)
            self.assertIn("judge_model_id", r.text)
        # a frozen run without a manifest is refused
        r = c.get("/api/run", params={"agent": "reliops_v1", "model": "m", "judge_model": "j", "problems": "p1", "run_class": "frozen"})
        self.assertIn("needs a manifest", r.text)
        with mock.patch.object(campaign, "agent_dirty", return_value=True):
            self.assertEqual(c.post("/api/manifest", json=body).status_code, 400)

    def test_quick_run_accepts_agent_switches(self):
        """The Run tab's variant picker sends the variant's switches; a bad name or a non-v2 agent is refused, a good list reaches the run."""
        import app as app_module
        c = self.client
        base = {"agent": "reliops_v2", "model": "m", "judge_model": "j", "problems": "p1", "action_space": "typed+shell"}
        r = c.get("/api/run", params={**base, "agent_switches": "NOT_A_SWITCH"})
        self.assertIn("unknown agent switch", r.text)
        seen = {}

        def fake(**kw):
            seen.update(kw)
            yield "ok\n"

        with mock.patch.object(app_module, "_run_lines", fake):
            c.get("/api/run", params={**base, "agent_switches": "TOKEN_LOG,empty_submit_guard,OPTIONAL_ARGS", "config_label": "R2 B2"})
            self.assertEqual(seen["agent_switches"], ["TOKEN_LOG", "EMPTY_SUBMIT_GUARD", "OPTIONAL_ARGS"])
            seen.clear()
            c.get("/api/run", params=base)
            self.assertIsNone(seen["agent_switches"])

    def test_cards_exports_and_audit_endpoints(self):
        c = self.client
        self.assertEqual(c.get("/api/card/p1").status_code, 404)
        d = self.tmp / "experiments" / "problem-cards"; d.mkdir(parents=True); (d / "p1.md").write_text("# c\n")
        self.assertEqual(c.get("/api/card/p1").text, "# c\n")
        self.assertEqual(c.get("/api/cards").json()["cards"][0]["problem_id"], "p1")
        self.assertTrue(c.get("/api/export/runs.csv").text.startswith("run_id,"))
        self.assertTrue(c.get("/api/export/summary.csv").text.startswith("config_label,"))
        ET.fromstring(c.get("/api/export/summary.svg").text)
        self.assertEqual(c.get("/api/standing_audit").json()["rows"][0]["floor_status"], "no floor runs yet")
        self.assertEqual(c.get("/api/summary").json()["groups"][0]["failures_untagged"], 2)


if __name__ == "__main__":
    unittest.main()


class KeyProblemSourceTests(unittest.TestCase):
    """A key is judged only by the model API's own error lines, never by the cluster's text in the same log."""

    # Lines copied from run logs of 3 Dec 2026: telemetry and timings that were read as key problems.
    CLUSTER_TEXT = (
        "  'Invalid Credentials'}, {'key': 'exception.type',\n"
        "credentials (or using an unauthenticated connection\n"
        "unauthenticated connection string), causing\n"
        "  'phase.stage:diagnosis.duration_s': 23.429,\n"
        "TTM: 429.9819104671478\n"
        '{"t":{"$date":"2026-12-03T10:19:07.429+00:00"},"s":\n'
        "[key] marked GEMINI_API_KEY_81 (GEMINI_API_KEY_81) dead: Invalid Credential\n")
    REJECTED = (
        "[12/03/26 08:00:01] WARNING  llm_backend.get_llm_backend - OpenAI API error occurred: litellm.AuthenticationError:\n"
        "                             geminiException - {\n"
        '  "error": {\n'
        '    "code": 400,\n'
        '    "message": "API key not valid. Please pass a valid API key.",\n')
    SPENT = (
        "litellm.llms.custom_httpx.http_handler.MaskedHTTPStatusError: Client error '429 Too Many Requests' for url "
        "'https://generativelanguage.googleapis.com/v1alpha/models/gemini-3.5-flash-lite:generateContent'\n")

    def setUp(self):
        import runner
        self.r = runner

    def test_cluster_text_is_not_a_key_problem(self):
        seen = self.r.ModelErrorLines()
        self.assertEqual([line for line in self.CLUSTER_TEXT.splitlines(True) if seen(line)], [])
        self.assertEqual(self.r.classify_incomplete(self.CLUSTER_TEXT)[0], "other")

    def test_the_model_apis_errors_are_still_read_with_their_body(self):
        self.assertEqual(self.r.classify_incomplete(self.CLUSTER_TEXT + self.REJECTED)[0], "key")
        self.assertEqual(self.r.classify_incomplete(self.SPENT)[0], "key")
        seen = self.r.ModelErrorLines()
        body = [line for line in self.REJECTED.splitlines(True) if seen(line)]
        self.assertEqual(len(body), 5)
        self.assertEqual(self.r.classify_key_problem(body[-1])["status"], "dead")

    def test_the_error_body_ends_at_the_next_log_record(self):
        seen = self.r.ModelErrorLines()
        self.assertTrue(seen("litellm.RateLimitError: litellm.RateLimitError:\n"))
        self.assertTrue(seen('    "code": 429,\n'))
        self.assertFalse(seen("[12/03/26 08:00:02] INFO     agent - tool output\n"))
        self.assertFalse(seen("  'Invalid Credentials'}, {'key': 'exception.type',\n"))


class SetupGuardTests(unittest.TestCase):
    """Protections against spending a night on a broken setup (found in the first live queue)."""

    def setUp(self):
        import runner
        self.r = runner

    def test_auth_error_marks_key_dead_only_when_going_straight_to_the_provider(self):
        text = "litellm.AuthenticationError: Vertex_ai_betaException - 401 Upstream request failed: Invalid credential"
        self.assertEqual(self.r.classify_key_problem(text)["status"], "dead")
        self.assertIsNone(self.r.classify_key_problem(text, via_custom_base=True))

    def test_preflight_warns_about_a_gateway_base_and_a_gemini_model(self):
        out = self.r.preflight_warnings({"AGENT_API_BASE": "https://opencode.ai/zen/v1"}, "gemini/gemini-3.5-flash-lite", "other")
        self.assertEqual(len(out), 1)
        self.assertIn("opencode.ai", out[0])
        self.assertIn("401", out[0])
        self.assertEqual(self.r.preflight_warnings({}, "gemini/x", "other"), [])

    def test_incomplete_helpers(self):
        self.assertTrue(self.r.run_incomplete(None))
        self.assertTrue(self.r.run_incomplete({"run_status": "incomplete"}))
        self.assertFalse(self.r.run_incomplete({"Diagnosis.success": True}))
        self.assertEqual(self.r.max_incomplete_streak({}), 3)
        self.assertEqual(self.r.max_incomplete_streak({"RELIOPS_MAX_INCOMPLETE": "0"}), 0)
        self.assertEqual(self.r.max_incomplete_streak({"RELIOPS_MAX_INCOMPLETE": "x"}), 3)

    def _run(self, rows, env=None, stream=("line\n",), nodes=None):
        import tempfile
        from pathlib import Path
        from unittest import mock
        r = self.r
        rows = list(rows)
        tmp = Path(tempfile.mkdtemp())
        records = []
        with mock.patch.object(r, "sregym_dir", return_value=tmp), \
             mock.patch.object(r, "merged_env_vars", return_value=env or {}), \
             mock.patch.object(r, "preflight_warnings", return_value=[]), \
             mock.patch.object(r, "network_problems", return_value=[]), \
             mock.patch.object(r, "cluster_node_problems", return_value=nodes), \
             mock.patch.object(r, "_stream", side_effect=lambda *a, **k: iter(list(stream))), \
             mock.patch.object(r, "_latest_result_row", side_effect=lambda *a, **k: rows.pop(0)), \
             mock.patch.object(r, "_find_transcript", return_value=None), \
             mock.patch.object(r, "_start_recorder", return_value=None), \
             mock.patch.object(r, "_stop_recorder"), \
             mock.patch.object(r, "_git_commit_safe", return_value="abc"), \
             mock.patch.object(r, "_problem_log_path", side_effect=lambda p, rep, n: tmp / f"{p}-{rep}.log"):
            log = "".join(r.stream_campaign(agent="reliops_v1", action_space="typed", model="gemini/x", judge_model="gemini/x",
                                            problems=["p1", "p2", "p3", "p4", "p5"], repeat_n=1, force_build=False,
                                            on_result=records.append))
        return log, records

    def test_queue_stops_after_three_incomplete_runs_in_a_row(self):
        log, records = self._run([{"run_status": "incomplete"}] * 5)
        self.assertEqual(len(records), 3)
        self.assertIn("3 runs in a row ended incomplete", log)

    def test_a_good_run_resets_the_streak(self):
        good = {"Diagnosis.success": True, "Mitigation.success": True}
        bad = {"run_status": "incomplete"}
        log, records = self._run([bad, bad, good, bad, bad])
        self.assertEqual(len(records), 5)
        self.assertNotIn("in a row ended incomplete", log)

    def test_the_stop_can_be_turned_off(self):
        log, records = self._run([{"run_status": "incomplete"}] * 5, env={"RELIOPS_MAX_INCOMPLETE": "0"})
        self.assertEqual(len(records), 5)

    # Lines copied from a real log (a typed + shell run on 30 Oct 2026 where the model kept sending empty replies); rich wraps them.
    MODEL_LOG = (
        "[10/30/26 15:39:28] WARNING  all.react_v1.driver - model call unusable: empty   \n"
        "                             model reply                                        \n"
        "[10/30/26 15:40:02] WARNING  all.react_v1.driver - model call unusable: empty   \n"
        "                             model reply                                        \n"
        "                    WARNING  all.react_v1.driver - diagnosis ended without      \n"
        "                             submission: model_failure                          \n"
        "[17:40:03] \u26a0\ufe0f  Agent process exited with return code 2                main.py:627\n"
    )

    def test_empty_model_replies_are_their_own_kind_of_incomplete(self):
        kind, reason = self.r.classify_incomplete(self.MODEL_LOG)
        self.assertEqual(kind, "model")
        self.assertIn("empty replies", reason)

    def test_a_run_that_died_for_an_outside_reason_is_tried_again_at_once_and_not_counted_toward_the_stop(self):
        good = {"Diagnosis.success": True, "Mitigation.success": True}
        bad = {"run_status": "incomplete"}
        log, records = self._run([bad, bad, good, good, good, good, good], stream=(self.MODEL_LOG,))
        self.assertEqual(len(records), 7)                      # 5 cells + 2 retries of the first one
        self.assertEqual(log.count("[retry]"), 2)
        self.assertEqual([x["problem_id"] for x in records][:3], ["p1", "p1", "p1"])
        self.assertNotIn("in a row ended incomplete", log)

    def test_retries_stop_at_the_limit_and_can_be_turned_off(self):
        bad = {"run_status": "incomplete"}
        log, records = self._run([bad] * 15, stream=(self.MODEL_LOG,), env={"RELIOPS_MAX_INCOMPLETE": "0"})
        self.assertEqual(log.count("[retry]"), 2 * 5)          # each of the 5 cells: 1 run + 2 retries
        log, records = self._run([bad] * 5, stream=(self.MODEL_LOG,), env={"RELIOPS_RETRY_EXTERNAL": "0"})
        self.assertEqual(log.count("[retry]"), 0)
        self.assertEqual(len(records), 3)                      # the stop after 3 in a row still applies

    def test_unknown_causes_and_a_single_key_are_not_retried(self):
        bad = {"run_status": "incomplete"}
        log, records = self._run([bad] * 5)                   # a log with no recognised cause
        self.assertEqual(log.count("[retry]"), 0)

    def test_a_campaign_that_stops_itself_leaves_a_halt_reason_and_a_clean_one_clears_it(self):
        self._run([{"run_status": "incomplete"}] * 5)
        self.assertIn("3 runs in a row", self.r.halt_reason())
        good = {"Diagnosis.success": True, "Mitigation.success": True}
        self._run([good] * 5)
        self.assertIsNone(self.r.halt_reason())

    # Lines copied from a real log (a run on 30 Oct 2026 where two kind workers never became Ready).
    CLUSTER_LOG = [
        "[10/30/26 11:38:40] INFO     __main__ - Judge pre-flight check passed\n",
        "Timed out after 120s waiting for nodes to become Ready.\n",
        "Timed out after 120s waiting for kind-worker to become Ready.\n",
        "Timed out after 120s waiting for kind-worker3 to become Ready.\n",
        "start_problem failed (deploy attempt 1/3): Timeout: Not all pods in namespace\n",
        "'kube-system' reached the Ready state within 600 seconds.\n",
        "Not all pods in namespace 'kube-system' reached the Ready state within 600 seconds.\n",
        "Cleanup failed; refusing to retry deployment against uncertain state\n",
        "Benchmark campaign aborted: Benchmark cleanup did not terminate during deployment\n",
    ]

    def test_reason_for_a_cluster_that_never_became_ready(self):
        kind, why = self.r.classify_incomplete("".join(self.CLUSTER_LOG))
        self.assertEqual(kind, "cluster")
        self.assertIn("kind-worker, kind-worker3", why)
        self.assertIn("kube-system", why)
        self.assertIn("cleanup did not finish", why)

    # The 12:47 run on 30 Oct, trimmed to the lines that matter: three failed deploys, four pods stuck in Terminating on two nodes.
    STUCK_PODS_LOG = (
        "[12:47:57] Starting agent now: reliops_v1                            main.py:297\n"
        "Timed out after 120s waiting for nodes to become Ready.\n"
        "Timed out after 120s waiting for kind-worker2 to become Ready.\n"
        "Timed out after 120s waiting for kind-worker3 to become Ready.\n"
        "[13:04:36] start_problem failed for 'storage_user_unregistered-2' (deploy attempt 1/3): Timeout: Not all pods in namespace\n"
        "           'kube-system' reached the Ready state within 600 seconds.\n"
        "           Blocking pods: calico-kube-controllers-79949b87d-5w5lr\n"
        "           (phase=Running; node=kind-worker3;\n"
        "           condition=Ready/ContainersNotReady: containers with unready status: ;\n"
        "           container/calico-kube-controllers=terminated/Error;\n"
        "           deleting=2026-10-30 10:54:10+00:00) |\n"
        "           calico-node-7ntjb (phase=Running;\n"
        "           node=kind-worker3) | coredns-d5ff7974-5prnl (phase=Running; node=kind-worker2;\n"
        "           container/coredns=terminated/Unknown; deleting=2026-10-30\n"
        "           10:53:59+00:00) | coredns-d5ff7974-fgqmx (phase=Running;\n"
        "           node=kind-worker3;\n"
        "           container/coredns=terminated/Unknown; deleting=2026-10-30\n"
        "           10:54:10+00:00) | coredns-d5ff7974-fz7hj (phase=Running;\n"
        "           node=kind-control-plane) | metrics-server-676dc447b9-z76jc (phase=Running;\n"
        "           node=kind-worker2; container/metrics-server=terminated/Unknown;\n"
        "           deleting=2026-10-30 10:53:59+00:00)\n"
        "[13:51:21] start_problem failed for 'storage_user_unregistered-2' (deploy attempt 3/3): Timeout\n"
        "           All 3 deploy attempts failed for 'storage_user_unregistered-2', skipping this attempt\n"
        "Benchmark complete! Results for reliops_v1 written to results/1030_1247/reliops_v1_ALL_results.csv\n"
    )

    def test_reason_for_a_run_whose_app_never_deployed(self):
        kind, why = self.r.classify_incomplete(self.STUCK_PODS_LOG)
        self.assertEqual(kind, "cluster")
        self.assertIn("kind-worker2, kind-worker3 did not become Ready", why)
        self.assertIn("4 kube-system pods stuck in Terminating on kind-worker2, kind-worker3", why)
        self.assertIn("failed to deploy 3 times", why)

    def test_a_line_saying_the_agent_is_starting_does_not_mean_the_app_deployed(self):
        # "Starting agent now" is printed before the problem is even deployed, so it proves nothing about the cluster.
        self.assertEqual(self.r.classify_incomplete(self.STUCK_PODS_LOG)[0], "cluster")

    def test_node_timeouts_alone_do_not_blame_the_cluster_when_the_app_deployed(self):
        log = "Timed out after 120s waiting for kind-worker3 to become Ready.\n[STAGE] diagnosis\nsomething odd\n"
        self.assertEqual(self.r.classify_incomplete(log), ("other", "The run ended without a result (see the log)."))

    def test_a_deploy_failure_with_no_known_cause_is_still_named(self):
        kind, why = self.r.classify_incomplete("start_problem failed for 'p' (deploy attempt 1/1): boom\n")
        self.assertEqual((kind, why), ("other", "The app failed to deploy (see the log)."))

    def test_a_row_without_any_outcome_or_with_a_failed_deploy_counts_as_incomplete(self):
        self.assertTrue(self.r.run_incomplete({"deploy_failed": True}))
        self.assertTrue(self.r.run_incomplete({"deploy_failed": "True"}))
        self.assertTrue(self.r.run_incomplete({}))
        self.assertFalse(self.r.run_incomplete({"Diagnosis.success": False, "Mitigation.success": False}))
        self.assertFalse(self.r.run_incomplete({"Diagnosis.success": True}))   # diagnosis-only problems are complete

    def test_the_queue_stops_after_a_run_whose_row_shows_no_outcome(self):
        log, records = self._run([{"Some.metric": 1}] * 5, stream=self.STUCK_PODS_LOG.splitlines(True))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["incomplete_kind"], "cluster")

    def test_reason_for_a_rejected_key_and_for_an_unknown_ending(self):
        kind, why = self.r.classify_incomplete("litellm.BadRequestError: API key not valid. Please pass a valid API key.")
        self.assertEqual(kind, "key")
        self.assertIn("rejected", why)
        self.assertEqual(self.r.classify_incomplete("some output\n"), ("other", "The run ended without a result (see the log)."))
        self.assertEqual(self.r.classify_incomplete("")[0], "other")

    def test_an_agent_that_cannot_start_is_named_and_stops_the_queue_at_the_first_run(self):
        log = "Agent 'reliops_v2' not found in registry. Available agents: dict_keys(['stratus'])\n"
        kind, why = self.r.classify_incomplete(log)
        self.assertEqual(kind, "agent")
        self.assertIn("reliops_v2", why)
        self.assertIn("apply_sregym_patches", why)
        self.addCleanup(self.r._halt, None)
        out, records = self._run([{"run_status": "incomplete"}] * 5, stream=log.splitlines(True))
        self.assertEqual(len(records), 1)                    # not three
        self.assertIn("Every run would end the same way", out)
        self.assertIn("agents.yaml", self.r.halt_reason())

    def test_an_image_without_our_agent_code_says_to_sync_and_rebuild(self):
        kind, why = self.r.classify_incomplete("ModuleNotFoundError: No module named 'clients.reliops_v2'\n")
        self.assertEqual(kind, "agent")
        self.assertIn("sync_agent.sh", why)
        self.assertIn("Force-build", why)

    def test_an_unrecognised_ending_quotes_the_last_error_line_and_the_exit_code(self):
        kind, why = self.r.classify_incomplete("[x] starting\nAgent process exited with return code 1\nKeyError: 'REACT_V1_FOO'\n")
        self.assertEqual(kind, "other")
        self.assertIn("return code 1", why)
        self.assertIn("KeyError: 'REACT_V1_FOO'", why)
        self.assertEqual(self.r.classify_incomplete("Agent process exited with return code 0\n"),
                         ("other", "The run ended without a result (see the log)."))

    def test_our_agent_not_installed_in_the_clone_stops_before_any_run(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        clone = Path(tempfile.mkdtemp())
        with mock.patch.object(self.r, "sregym_dir", return_value=clone):
            self.assertIsNone(self.r.agent_setup_problem("reliops_v2"))                   # no clone: left to SREGym
            (clone / "agents.yaml").write_text("agents:\n  - name: reliops_v1\n", encoding="utf-8")
            self.assertIn("apply_sregym_patches", self.r.agent_setup_problem("reliops_v2"))
            (clone / "agents.yaml").write_text("agents:\n  - name: reliops_v1\n  - name: reliops_v2\n", encoding="utf-8")
            self.assertIn("sync_agent.sh", self.r.agent_setup_problem("reliops_v2"))
            (clone / "clients" / "reliops_v2").mkdir(parents=True)
            (clone / "clients" / "reliops_v2" / "driver.py").write_text("", encoding="utf-8")
            self.assertIsNone(self.r.agent_setup_problem("reliops_v2"))
            self.assertIsNone(self.r.agent_setup_problem("stratus"))                      # not ours
        self.addCleanup(self.r._halt, None)
        with mock.patch.object(self.r, "agent_setup_problem", return_value="no entry for reliops_v2"), \
             mock.patch.object(self.r, "sregym_dir", return_value=clone), \
             mock.patch.object(self.r, "merged_env_vars", return_value={}), \
             mock.patch.object(self.r, "network_problems", return_value=[]), \
             mock.patch.object(self.r, "preflight_warnings", return_value=[]):
            out = "".join(self.r.stream_campaign(agent="reliops_v2", action_space="typed", model="gemini/x", judge_model="gemini/x",
                                                 problems=["p1"], repeat_n=1, force_build=False, on_result=lambda r: self.fail("ran")))
        self.assertIn("stopped before the first run", out)

    def test_key_problem_through_a_gateway_is_not_read_as_a_dead_key(self):
        log = "agent_api_base: https://opencode.ai/zen/v1, judge_api_base: unset\nAuthenticationError: Invalid credential\n"
        self.assertEqual(self.r.classify_incomplete(log)[0], "other")

    def test_queue_stops_at_the_first_run_that_ended_on_a_broken_cluster(self):
        log, records = self._run([{"run_status": "incomplete"}] * 5, stream=self.CLUSTER_LOG)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["incomplete_kind"], "cluster")
        self.assertIn("kind-worker3", records[0]["incomplete_reason"])
        self.assertIn("kubectl get nodes", log)
        self.assertNotIn("runs in a row ended incomplete", log)

    def test_a_complete_run_has_no_reason(self):
        good = {"Diagnosis.success": True, "Mitigation.success": True}
        log, records = self._run([good] * 5, stream=self.CLUSTER_LOG)
        self.assertEqual(len(records), 5)
        self.assertTrue(all(r["incomplete_reason"] == "" and r["incomplete_kind"] == "" for r in records))

    def test_with_the_node_gate_off_not_ready_nodes_give_a_warning_and_the_run_still_goes_ahead(self):
        log, records = self._run([{"Diagnosis.success": True, "Mitigation.success": True}] * 5, env={"RELIOPS_NODE_GATE": "0"},
                                 nodes=["kind-worker3 (NotReady)"])
        self.assertIn("kind-worker3 (NotReady)", log)
        self.assertEqual(len(records), 5)

    def test_a_node_that_stays_not_ready_after_one_heal_stops_the_queue_before_any_run(self):
        from unittest import mock
        with mock.patch.object(self.r.time, "sleep"), mock.patch.object(self.r, "_node_exec", return_value=True) as ex:
            log, records = self._run([{"Diagnosis.success": True, "Mitigation.success": True}] * 5, nodes=["kind-worker2 (NotReady)"])
        self.assertEqual(records, [])
        self.assertIn("[stopped: cluster nodes are still not Ready", log)
        self.assertIn("kind-worker2 (NotReady)", log)
        self.assertEqual(self.r.halt_reason(), "cluster nodes are not Ready")
        self.assertEqual([c.args for c in ex.call_args_list],
                         [("kind-worker2", "systemctl", "restart", "containerd"), ("kind-worker2", "systemctl", "restart", "kubelet")])

    def test_gate_does_nothing_when_all_nodes_are_ready_or_the_cluster_cannot_be_checked(self):
        from unittest import mock
        for answer in ([], None):
            out = ["x"]
            with mock.patch.object(self.r, "cluster_node_problems", return_value=answer), mock.patch.object(self.r, "_node_exec") as ex:
                self.assertEqual(list(self.r.gate_cluster_nodes(out, sleep=lambda s: None)), [])
            self.assertEqual(out, [])
            ex.assert_not_called()

    def test_gate_waits_first_and_does_not_restart_a_node_that_settles_by_itself(self):
        from unittest import mock
        out = []
        with mock.patch.object(self.r, "cluster_node_problems", side_effect=[["kind-worker2 (NotReady)"], ["kind-worker2 (NotReady)"], []]), \
             mock.patch.object(self.r, "_node_exec") as ex:
            log = "".join(self.r.gate_cluster_nodes(out, sleep=lambda s: None))
        self.assertIn("all nodes are Ready now", log)
        self.assertEqual(out, [])
        ex.assert_not_called()

    def test_gate_restarts_containerd_then_kubelet_once_and_lets_the_run_go_when_the_node_recovers(self):
        from unittest import mock
        out = []
        answers = [["kind-worker2 (NotReady)"]] * 7 + [["kind-worker2 (NotReady)"], []]   # initial + 6 grace polls, then the heal wait
        with mock.patch.object(self.r, "cluster_node_problems", side_effect=answers), \
             mock.patch.object(self.r, "_node_exec", return_value=True) as ex:
            log = "".join(self.r.gate_cluster_nodes(out, sleep=lambda s: None))
        self.assertIn("[heal] kind-worker2: restarting containerd", log)
        self.assertIn("all nodes are Ready again", log)
        self.assertEqual(out, [])
        self.assertEqual(ex.call_count, 2)

    def test_gate_never_passes_an_odd_node_name_to_docker(self):
        from unittest import mock
        with mock.patch.object(self.r.shutil, "which", return_value="/usr/bin/docker"), mock.patch.object(self.r.subprocess, "run") as run:
            self.assertFalse(self.r._node_exec("kind-worker; rm -rf /", "systemctl", "restart", "containerd"))
            self.assertFalse(self.r._node_exec("--privileged", "x"))
        run.assert_not_called()

    def test_node_check_reads_kubectl_output_and_stays_quiet_when_it_cannot_run(self):
        out = "kind-control-plane   Ready      control-plane   5d   v1.35\nkind-worker3   NotReady   <none>   5d   v1.35\n" \
              "kind-worker2   Ready,SchedulingDisabled   <none>   5d   v1.35\n"
        done = mock.Mock(returncode=0, stdout=out)
        with mock.patch.object(self.r.shutil, "which", return_value="/usr/bin/kubectl"), \
             mock.patch.object(self.r.subprocess, "run", return_value=done):
            self.assertEqual(self.r.cluster_node_problems(), ["kind-worker3 (NotReady)"])
        with mock.patch.object(self.r.shutil, "which", return_value=None):
            self.assertIsNone(self.r.cluster_node_problems())
        with mock.patch.object(self.r.shutil, "which", return_value="/usr/bin/kubectl"), \
             mock.patch.object(self.r.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="")):
            self.assertIsNone(self.r.cluster_node_problems())


class EnvFileTests(unittest.TestCase):
    """The first live run failed because `KEY="value" # note` put the note inside the API key."""

    def _read(self, text):
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp()) / ".env"
        d.write_text(text, encoding="utf-8")
        import runner
        return runner.read_env_file(d)

    def test_inline_comments_quotes_and_export(self):
        o = self._read('GEMINI_API_KEY="AIzaX" # ReliOps -> active\nK2=\'abc\'\nexport K3=plain   # note\nK4=\nURL=https://x/y#frag\n')
        self.assertEqual(o["GEMINI_API_KEY"], "AIzaX")
        self.assertEqual(o["K2"], "abc")
        self.assertEqual(o["K3"], "plain")
        self.assertEqual(o["K4"], "")
        self.assertEqual(o["URL"], "https://x/y#frag")

    def test_comments_after_a_json_value_are_not_part_of_it(self):
        import json
        blob = json.dumps({"type": "service_account", "client_email": "a@b"}, indent=2)
        o = self._read(f"FIREBASE_SERVICE_ACCOUNT_JSON={blob}\n\n# keys below\nGEMINI_API_KEY=AIzaX\n# trailing note\n")
        self.assertEqual(json.loads(o["FIREBASE_SERVICE_ACCOUNT_JSON"])["client_email"], "a@b")
        self.assertEqual(o["GEMINI_API_KEY"], "AIzaX")

    def test_blank_lines_inside_a_multiline_value_are_kept(self):
        o = self._read("PEM=line one\n\nline two\nNEXT=1\n")
        self.assertEqual(o["PEM"], "line one\n\nline two")
        self.assertEqual(o["NEXT"], "1")

    def test_both_google_key_formats_pass_and_a_garbled_value_warns(self):
        import runner
        # An 'AIza' key (39 characters) and a longer 'AQ.' key are both valid and must not warn.
        self.assertEqual(runner.preflight_warnings({"GEMINI_API_KEY": "AIza" + "x" * 35}, "gemini/x", "other"), [])
        self.assertEqual(runner.preflight_warnings({"GEMINI_API_KEY": "AQ.Ab8" + "x" * 47}, "gemini/x", "other"), [])
        # Extra text on the line (a space, a quote, a '#') is never part of a key.
        w = runner.preflight_warnings({"GEMINI_API_KEY": 'AQ.Ab8xxxxxxxx" # note'}, "gemini/x", "other")
        self.assertEqual(len(w), 1)
        self.assertIn("AQ.A", w[0])
        self.assertNotIn("xxxxxxxx", w[0])   # only the first 4 characters and the length are shown


class IncompleteReasonInTheTableTests(TmpRepoCase):
    """Runs recorded before the reason was stored get it read from their own log on this machine."""

    def test_old_incomplete_runs_get_a_reason_from_their_log_and_complete_runs_get_none(self):
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        logs = self.tmp / "results" / "gui_logs"
        logs.mkdir(parents=True)
        (logs / "a.log").write_text("Timed out after 120s waiting for kind-worker3 to become Ready.\nstart_problem failed for 'p' (deploy attempt 1/3): Timeout\n", encoding="utf-8")
        reason = app_module._incomplete_reason({"row": None, "log_file": "a.log"})
        self.assertIn("kind-worker3", reason)
        self.assertEqual(app_module._incomplete_reason({"row": {"Diagnosis.success": True}, "log_file": "a.log"}), "")
        self.assertEqual(app_module._incomplete_reason({"row": None, "log_file": "../x"}), "")
        self.assertEqual(app_module._incomplete_reason({"row": None, "log_file": "missing.log"}), "")
        self.assertEqual(app_module._incomplete_reason({"row": None, "incomplete_reason": "stored", "log_file": "a.log"}), "stored")


class ExternalFaultMarkTests(TmpRepoCase):
    """A run tagged external-fault is not counted, and the queue runs its cell again."""

    def test_a_marked_run_is_incomplete_everywhere_and_its_cell_is_run_again(self):
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        import queueplan
        run = {"run_id": "a", "problem_id": "gc", "agent_id": "x", "model_id": "m", "judge_model_id": "j", "action_space": "typed",
               "run_class": "exploration", "repeat_index": 2, "timestamp_utc": "2026-10-30T16:00:00Z", "experiment": "e",
               "failure_mode_tag": "external-fault", "review_note": "same row as repeat 1",
               "diagnosis_pass": False, "mitigation_pass": False, "e2e_pass": False}
        other = dict(run, run_id="b", failure_mode_tag="", repeat_index=1)
        runs = [run, other]
        app_module._apply_external_fault_marks(runs)
        self.assertIsNone(runs[0]["e2e_pass"])
        self.assertIn("same row as repeat 1", runs[0]["incomplete_reason"])
        self.assertIs(runs[1]["e2e_pass"], False)               # an untagged run is untouched
        step = queueplan.clean_queue({"name": "q", "steps": [{"agent_id": "x", "model_id": "m", "judge_model_id": "j",
                                                              "action_space": "typed", "problems": ["gc"], "repeat_n": 2}]})["steps"][0]
        cells = {(c["problem"], c["repeat"]): c["status"] for c in queueplan.cells(step, runs, None, "e")}
        self.assertEqual(cells[("gc", 1)], "fail")
        self.assertEqual(cells[("gc", 2)], "incomplete")
        self.assertIn(("gc", 2), queueplan.todo(step, runs, None, "e"))

    def test_the_tag_is_offered_in_the_review_form(self):
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        self.assertIn("external-fault", app_module.FAILURE_TAGS)


class ResultFileBelongsToOneRunTests(unittest.TestCase):
    """A run that died before writing a result must not be given the previous repeat's row."""

    def test_the_second_run_does_not_reuse_the_first_runs_file(self):
        import tempfile
        import time
        from pathlib import Path
        from unittest import mock
        import runner
        tmp = Path(tempfile.mkdtemp())
        folder = tmp / "results" / "1030_1800"
        folder.mkdir(parents=True)
        (folder / "reliops_v1_ALL_results.csv").write_text("problem_id,Diagnosis.success\ngc,False\n", encoding="utf-8")
        runner._CLAIMED_RESULT_FILES.clear()
        with mock.patch.object(runner, "sregym_dir", return_value=tmp):
            first = runner._latest_result_row("gc", time.time() - 60)   # run 1: its own file
            second = runner._latest_result_row("gc", time.time() - 3)   # run 2 died early: the same file is only 3 s old
            self.assertEqual(first["Diagnosis.success"], "False")
            self.assertIsNone(second)
            # A new run writes a new file, and that one is found.
            folder2 = tmp / "results" / "1030_1802"
            folder2.mkdir()
            (folder2 / "reliops_v1_ALL_results.csv").write_text("problem_id,Diagnosis.success\ngc,True\n", encoding="utf-8")
            third = runner._latest_result_row("gc", time.time() - 3)
            self.assertEqual(third["Diagnosis.success"], "True")
        runner._CLAIMED_RESULT_FILES.clear()


class QueueStopsWhenAStepHaltsTests(TmpRepoCase):
    """A step that stops itself (credentials, cluster) used to end only that step: the queue went on to the
    next one, although the message said the queue stops. The later steps would hit the same fault."""

    def _drive(self, halting_steps):
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        from unittest import mock
        import runner
        started = []
        step = lambda n: {"name": f"step {n}", "enabled": True, "agent_id": "a", "model_id": "m", "judge_model_id": "j",
                          "problems": ["p"], "repeat_n": 1, "run_class": "exploration"}
        queue = {"name": "q", "steps": [step(1), step(2), step(3)]}

        def fake_run_lines(**kw):
            n = len(started) + 1
            started.append(n)
            if n in halting_steps:
                runner._halt("3 runs in a row ended incomplete")
            yield f"run for step {n}\n"

        with mock.patch.object(app_module, "_run_lines", side_effect=fake_run_lines), \
             mock.patch.object(app_module.store, "read", return_value=[]), \
             mock.patch.object(app_module, "_collect_runs", return_value=("local", [])), \
             mock.patch.object(app_module.queueplan, "todo", return_value=[("p", 1)]):
            runner._halt(None)
            log = "".join(app_module._queue_lines(queue, "me", "exp"))
        return log, started

    def test_a_halting_step_stops_the_whole_queue(self):
        log, started = self._drive({1})
        self.assertEqual(started, [1])
        self.assertIn("stopped after step 1/3", log)
        self.assertIn("2 later step(s) were not started", log)
        self.assertNotIn("[QUEUE] finished", log)

    def test_a_queue_without_a_halt_runs_every_step(self):
        log, started = self._drive(set())
        self.assertEqual(started, [1, 2, 3])
        self.assertIn("[QUEUE] finished", log)


class VariantPresetTests(unittest.TestCase):
    """The ready-made agent variants offered in the queue step dialog must all be runnable as listed."""

    def test_every_preset_names_a_real_agent_action_space_and_valid_switches(self):
        ids = set()
        for v in runner.VARIANT_PRESETS:
            self.assertNotIn(v["id"], ids); ids.add(v["id"])
            self.assertTrue(any(a["id"] == v["agent_id"] and (a["action_space"] or "") == v["action_space"] for a in runner.AGENTS), v["id"])
            self.assertEqual(runner.clean_switches(v["switches"]), [s for s in runner.AGENT_SWITCHES if s in v["switches"]], v["id"])
            if v["agent_id"] != runner.SWITCH_AGENT:
                self.assertEqual(v["switches"], [], v["id"])      # switches exist only in react_v2

    def test_presets_survive_the_queue_validator_as_steps(self):
        import queueplan
        for v in runner.VARIANT_PRESETS:
            step = queueplan.clean_step({"agent_id": v["agent_id"], "action_space": v["action_space"], "model_id": "m", "judge_model_id": "j",
                                         "problems": ["p"], "config_label": v["id"], "agent_switches": v["switches"]})
            self.assertEqual(step["config_label"], v["id"])
            self.assertEqual(step["agent_switches"], runner.clean_switches(v["switches"]))

    def test_the_screen_gets_them_from_the_config(self):
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        self.assertEqual([v["id"] for v in app_module.config()["variant_presets"]], [v["id"] for v in runner.VARIANT_PRESETS])


class QueuePauseAndContinueTests(TmpRepoCase):
    """Pause finishes the current run and records where the queue was; Continue carries on under the same experiment."""

    def setUp(self):
        super().setUp()
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        import queuestate
        self.app, self.qs = app_module, queuestate
        step = lambda n: {"name": f"step {n}", "enabled": True, "agent_id": "a", "model_id": "m", "judge_model_id": "j",
                          "problems": ["p"], "repeat_n": 1, "run_class": "exploration"}
        self.queue = {"queue_id": "q1", "name": "q", "steps": [step(1), step(2), step(3)]}
        self.done, self.started, self.pause_during = set(), [], None
        runner._halt(None); runner._stop_event.clear()
        self.addCleanup(runner._stop_event.clear)
        self.addCleanup(runner._halt, None)

    def _run(self, restart=False):
        started, done = self.started, self.done

        def fake_run_lines(**kw):
            n = len(started) + 1
            started.append(kw["experiment"])
            yield f"run {n}\n"
            done.add(len(done) + 1)
            if self.pause_during == len(done):
                runner._stop_event.set()           # the person pressed Pause while this run was going

        def todo(step, runs, manifest, label, only=None):
            return [] if int(step["name"].split()[-1]) in done else [("p", 1)]

        with mock.patch.object(self.app, "_run_lines", side_effect=fake_run_lines), \
             mock.patch.object(self.app.store, "read", return_value=[]), \
             mock.patch.object(self.app, "_collect_runs", return_value=("local", [])), \
             mock.patch.object(self.app.queueplan, "todo", side_effect=todo):
            return "".join(self.app._queue_lines(self.queue, "Omar", "Dev - first try", restart))

    def test_pause_keeps_the_queue_and_experiment_and_continue_runs_only_the_rest(self):
        self.pause_during = 1
        log = self._run()
        self.assertEqual(len(self.started), 1)
        self.assertIn("paused after the current run, in step 1/3", log)
        self.assertIn("2 run(s) left", log)
        st = self.qs.describe(False)
        self.assertEqual((st["status"], st["experiment"], st["queue_id"], st["run_by"], st["left"]), ("paused", "Dev - first try", "q1", "Omar", 2))
        self.assertTrue(st["can_continue"])
        self.pause_during = None
        log2 = self._run()                       # what the Continue button starts: same experiment, not a restart
        self.assertEqual(len(self.started), 3)
        self.assertEqual(set(self.started), {"Dev - first try"})
        self.assertIn("step 1/3 nothing to do", log2)
        self.assertIn("[QUEUE] finished", log2)
        self.assertEqual(self.qs.describe(False)["status"], "finished")
        self.assertFalse(self.qs.describe(False)["can_continue"])

    def test_pausing_during_the_very_last_run_is_just_finished(self):
        self.done.update({1, 2}); self.pause_during = 3
        log = self._run()
        self.assertIn("[QUEUE] finished", log)
        self.assertEqual(self.qs.describe(False)["status"], "finished")

    def test_cell_order_runs_every_step_of_a_pair_back_to_back_within_the_share(self):
        import queueplan
        st = lambda n: {"name": f"step {n}", "agent_id": "a", "model_id": "m", "judge_model_id": "j",
                        "problems": ["p1", "p2", "p3", "p4"], "repeat_n": 2}
        q = queueplan.clean_queue({"name": "q", "steps": [st(1), st(2)], "machines": 2, "split": "repeat", "order": "cell"})
        calls = []

        def fake_run_lines(**kw):
            calls.append((kw["cells"][0], kw["config_label"] or kw["agent"], kw["force_build"]))
            yield "run\n"
        q["steps"][0]["config_label"], q["steps"][1]["config_label"] = "A", "B"
        q["steps"][0]["force_build"] = True
        with mock.patch.object(self.app, "_run_lines", side_effect=fake_run_lines), \
             mock.patch.object(self.app.store, "read", return_value=[]), \
             mock.patch.object(self.app, "_collect_runs", return_value=("local", [])):
            log = "".join(self.app._queue_lines(q, "Omar", "E", False, 1))
        mine = queueplan.share_set(q, 1)
        self.assertEqual(len(calls), 2 * len(mine))
        self.assertTrue(all(queueplan.unit(*c) in mine for c, _, _ in calls))
        self.assertEqual([lab for _, lab, _ in calls], ["A", "B", "B", "A"] * (len(mine) // 2))  # order rotates per pair
        self.assertEqual([c for c, _, _ in calls][0::2], [c for c, _, _ in calls][1::2])
        self.assertEqual([fb for _, _, fb in calls], [True] + [False] * (len(calls) - 1))
        self.assertIn("cell order", log)
        self.assertIn("[QUEUE] finished", log)

    def test_a_queue_that_stopped_itself_can_be_continued_too(self):
        def halting(**kw):
            runner._halt("3 runs in a row ended incomplete")
            yield "x\n"
        with mock.patch.object(self.app, "_run_lines", side_effect=halting), \
             mock.patch.object(self.app.store, "read", return_value=[]), \
             mock.patch.object(self.app, "_collect_runs", return_value=("local", [])), \
             mock.patch.object(self.app.queueplan, "todo", return_value=[("p", 1)]):
            "".join(self.app._queue_lines(self.queue, "Omar", "E"))
        st = self.qs.describe(False)
        self.assertEqual(st["status"], "halted")
        self.assertIn("incomplete", st["reason"])
        self.assertTrue(st["can_continue"])

    def test_a_queue_cut_off_without_an_end_is_interrupted_and_can_be_continued(self):
        self.qs.begin(self.queue, "E", "Omar")        # the Lab went down before anything said how it ended
        self.assertEqual(self.qs.describe(False)["status"], "interrupted")
        self.assertTrue(self.qs.describe(False)["can_continue"])
        self.assertFalse(self.qs.describe(True)["can_continue"])     # but not while a job is running

    def test_state_endpoint_reports_what_is_left_and_refuses_a_deleted_queue(self):
        self.qs.begin(self.queue, "E", "Omar"); self.qs.end("paused", step=1, step_name="step 1", left=9)
        with mock.patch.object(self.app, "_find_queue", return_value=self.queue), \
             mock.patch.object(self.app, "_runs_left", return_value=2), \
             mock.patch.object(self.app, "_collect_runs", return_value=("local", [])), \
             mock.patch.object(self.app.jobs, "busy", return_value=False):
            st = self.app.queue_state()["state"]
        self.assertEqual((st["status"], st["left"], st["can_continue"]), ("paused", 2, True))
        with mock.patch.object(self.app, "_find_queue", return_value=None), mock.patch.object(self.app.jobs, "busy", return_value=False):
            st = self.app.queue_state()["state"]
        self.assertFalse(st["can_continue"])
        self.assertIn("deleted", st["problem"])

    def test_nothing_to_continue_when_the_last_queue_finished(self):
        self.qs.begin(self.queue, "E", "Omar"); self.qs.end("finished", left=0)
        with mock.patch.object(self.app.jobs, "busy", return_value=False):
            resp = self.app.queue_continue()
        import asyncio

        async def collect():
            return "".join([c.decode() if isinstance(c, bytes) else c async for c in resp.body_iterator])
        body = asyncio.run(collect())
        self.assertIn("Nothing to continue", body)


class JudgeScoresReachThePageTests(TmpRepoCase):
    """The detail panel read D1-D3 from the run list, which never carried them ("D1=? D2=? D3=?")."""

    DIMENSIONS = ("{'D1': {'name': 'Fault Localization', 'score': 1.0}, "
                  "'D2': {'name': 'Fault Characterization', 'score': 0.5}, "
                  "'D3': {'name': 'Scope Precision', 'score': 1.0}}")  # the shape in a real SREGym CSV cell

    def _runs(self, records):
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        from unittest import mock
        with mock.patch.object(app_module.firebase_sync, "list_runs_ex", return_value={"runs": records, "live": True, "error": None, "synced_at": None}):
            return app_module._collect_runs(50)[1]

    def test_scores_are_sent_whether_stored_with_the_run_or_recovered_from_its_row(self):
        row = {"Diagnosis.dimensions": self.DIMENSIONS, "Diagnosis.composite_score": "0.83"}
        runs = self._runs([
            {"run_id": "a", "problem_id": "p", "row": row},  # older record: only the raw row
            {"run_id": "b", "problem_id": "p", "row": row, "diagnosis_d1": 0.0, "diagnosis_composite": 0.1},
        ])
        a, b = {r["run_id"]: r for r in runs}["a"], {r["run_id"]: r for r in runs}["b"]
        self.assertEqual((a["diagnosis_d1"], a["diagnosis_d2"], a["diagnosis_d3"], a["diagnosis_composite"]),
                         (1.0, 0.5, 1.0, 0.83))
        # A stored value wins over the row, and a stored 0.0 is a real score, not "missing".
        self.assertEqual((b["diagnosis_d1"], b["diagnosis_d2"], b["diagnosis_composite"]), (0.0, 0.5, 0.1))

    def test_a_run_without_a_row_has_no_scores_rather_than_made_up_ones(self):
        runs = self._runs([{"run_id": "c", "problem_id": "p", "row": None}])
        self.assertIsNone(runs[0]["diagnosis_d1"])


class KeyMarkFollowsTheValueTests(TmpRepoCase):
    def test_a_dead_mark_clears_when_the_key_value_changes(self):
        import json
        try:
            from fastapi.testclient import TestClient
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi/httpx not available: {e}")
        self.app_module = app_module
        (self.tmp / "results").mkdir(exist_ok=True)
        env = self.tmp / "lab.env"
        import runner
        with mock.patch.object(runner, "lab_env_path", return_value=env):
            env.write_text("GEMINI_API_KEY=AIza" + "a" * 35 + "\n")
            c = TestClient(self.app_module.app)
            self.app_module._record_key_event("GEMINI_API_KEY", "you", "dead", None, "AuthenticationError")
            k = c.get("/api/keys").json()["keys"][0]
            self.assertEqual(k["status"], "dead")
            self.assertEqual(k["source"], "Lab .env")
            self.assertTrue(k["shape"].startswith("AIza"))
            self.assertNotIn("a" * 10, json.dumps(k))
            env.write_text("GEMINI_API_KEY=AIza" + "b" * 35 + "\n")     # the person replaced the key
            k = c.get("/api/keys").json()["keys"][0]
            self.assertEqual(k["status"], "ok")
            self.assertTrue(runner.key_available("GEMINI_API_KEY"))


class RotationFromTheScreenTests(TmpRepoCase):
    def setUp(self):
        super().setUp()
        try:
            from fastapi.testclient import TestClient
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi/httpx not available: {e}")
        import runner
        self.runner = runner
        self.app_module = app_module
        (self.tmp / "results").mkdir(exist_ok=True)
        self.env = self.tmp / "lab.env"
        self.env.write_text('# my keys\nGEMINI_API_KEY="AIza' + "a" * 35 + '" # main\nGEMINI_API_KEY_2="AIza' + "b" * 35
                            + '"\nGEMINI_API_KEY_3=AIza' + "c" * 35 + "\nOTHER=1\n")
        p = mock.patch.object(runner, "lab_env_path", return_value=self.env)
        p.start()
        self.addCleanup(p.stop)
        self.c = TestClient(app_module.app)

    def test_write_pool_changes_only_its_two_lines_and_turns_off(self):
        r = self.runner
        r.write_pool(["GEMINI_API_KEY", "GEMINI_API_KEY_2"], {"GEMINI_API_KEY": "omar", "GEMINI_API_KEY_2": "sara, x"})
        text = self.env.read_text()
        self.assertIn("RELIOPS_KEY_POOL=GEMINI_API_KEY,GEMINI_API_KEY_2\n", text)
        self.assertIn("RELIOPS_KEY_OWNERS=omar,sara  x\n", text)       # a comma in a name cannot split the list
        self.assertIn('# my keys', text)
        self.assertIn("OTHER=1", text)
        pool = r.key_pool(r.read_env_file(self.env))
        self.assertEqual([p["owner"] for p in pool], ["omar", "sara  x"])
        self.assertEqual(r.pool_target(pool), "GEMINI_API_KEY")
        r.write_pool(["GEMINI_API_KEY_2"], {})                         # one key: rotation off
        self.assertNotIn("RELIOPS_KEY_POOL", self.env.read_text())
        self.assertIn("OTHER=1", self.env.read_text())

    def test_screen_flow_save_dead_alert_remove(self):
        c = self.c
        keys = {k["var"]: k for k in c.get("/api/keys").json()["keys"]}
        self.assertEqual(sorted(keys), ["GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3"])
        self.assertTrue(all(not k["in_pool"] for k in keys.values()))
        self.assertEqual(c.post("/api/keys/pool", json={"vars": ["NOPE"]}).status_code, 400)
        r = c.post("/api/keys/pool", json={"vars": ["GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3"],
                                           "owners": {"GEMINI_API_KEY_2": "sara"}}).json()
        self.assertTrue(r["rotation"])
        k = c.get("/api/keys").json()
        self.assertTrue(k["pool"])
        self.assertEqual(next(x for x in k["keys"] if x["var"] == "GEMINI_API_KEY_2")["owner"], "sara")
        self.assertEqual(c.get("/api/state").json()["key_alerts"], [])
        self.app_module._record_key_event("GEMINI_API_KEY_2", "sara", "dead", None, "API key not valid")
        alerts = c.get("/api/state").json()["key_alerts"]
        self.assertEqual([(a["var"], a["owner"], a["status"], a["in_pool"]) for a in alerts], [("GEMINI_API_KEY_2", "sara", "dead", True)])
        out = c.post("/api/keys/pool/remove", json={"var": "GEMINI_API_KEY_2"}).json()
        self.assertEqual(out["left"], 2)
        self.assertEqual(c.get("/api/state").json()["key_alerts"], [])     # no longer in use
        self.assertIn("GEMINI_API_KEY,GEMINI_API_KEY_3", self.env.read_text())

    def test_a_single_dead_key_raises_an_alert_without_a_remove_button_case(self):
        self.app_module._record_key_event("GEMINI_API_KEY", "you", "dead", None, "AuthenticationError")
        a = self.c.get("/api/state").json()["key_alerts"]
        self.assertEqual(len(a), 1)
        self.assertFalse(a[0]["in_pool"])


class FirebaseResilienceTests(unittest.TestCase):
    """Teammates' runs must not vanish because a Firestore read failed or a key was pasted oddly."""

    def setUp(self):
        import firebase_sync
        self.fb = firebase_sync
        self.tmp = Path(tempfile.mkdtemp())
        from unittest import mock
        for target, ret in (("reliops_dir", self.tmp),):
            p = mock.patch.object(runner, target, return_value=ret)
            p.start()
            self.addCleanup(p.stop)
        self._saved = (dict(self.fb._snap), dict(self.fb._errors), self.fb._disk_loaded, self.fb._client,
                       dict(self.fb._blocked_until), dict(self.fb._meta), dict(self.fb._usage), self.fb._usage_loaded)
        self.fb._snap.clear(); self.fb._errors.clear(); self.fb._disk_loaded = False
        self.fb._blocked_until.clear(); self.fb._meta.update({"checked_at": 0.0, "stamps": None})
        self.fb._usage.update({"day": "", "reads": 0}); self.fb._usage_loaded = False
        self.fb._story_cache.clear()
        self.meta = None
        self.addCleanup(self._restore)

    def _restore(self):
        self.fb._snap.clear(); self.fb._snap.update(self._saved[0])
        self.fb._errors.clear(); self.fb._errors.update(self._saved[1])
        self.fb._disk_loaded, self.fb._client = self._saved[2], self._saved[3]
        self.fb._blocked_until.clear(); self.fb._blocked_until.update(self._saved[4])
        self.fb._meta.clear(); self.fb._meta.update(self._saved[5])
        self.fb._usage.clear(); self.fb._usage.update(self._saved[6]); self.fb._usage_loaded = self._saved[7]

    class _Doc:
        def __init__(self, i, d): self.id, self._d = i, d
        def to_dict(self): return dict(self._d)

    class _Query:
        def __init__(self, docs, fail=None, log=None): self.docs, self.fail, self.log = docs, fail, log
        def order_by(self, *a, **k): return self
        def where(self, field, op, value):
            self.log.append(("where", value))
            return type(self)([d for d in self.docs if str(d._d.get(field) or "") >= value], self.fail, self.log)
        def limit(self, n): return self
        def stream(self):
            self.log.append(("stream", len(self.docs)))
            if self.fail: raise self.fail
            return iter(self.docs)

    class _Meta:
        """The meta/changes document: get() is one read, set(merge) is what a teammate's write does."""
        def __init__(self): self.stamps, self.gets = {}, 0
        def document(self, _id): return self
        def get(self):
            self.gets += 1
            stamps = dict(self.stamps)
            return type("D", (), {"exists": True, "to_dict": lambda me: stamps})()
        def set(self, data, merge=False): self.stamps.update(data)

    class _Client:
        def __init__(self, owner): self.owner = owner
        def collection(self, name):
            if name == "meta" and self.owner.meta is not None:
                return self.owner.meta
            return self.owner.make_query()

    def _connect(self, docs, fail=None):
        self.docs, self.fail, self.log = docs, fail, []
        self.make_query = lambda: self._Query(self.docs, self.fail, self.log)
        self.fb._client = self._Client(self)
        self.fb._status = "connected (test)"
        from unittest import mock
        p = mock.patch.object(self.fb, "status", return_value="connected (test)")
        p.start(); self.addCleanup(p.stop)

    def _later(self, name="runs"):
        """The short waits (check interval, change-stamp interval) have passed; the safety poll has not."""
        self.fb._snap[name]["checked_at"] = 0
        self.fb._meta["checked_at"] = 0.0

    def _docs(self, *stamps):
        return [self._Doc(f"d{i}", {"timestamp_utc": s}) for i, s in enumerate(stamps)]

    def test_nothing_new_costs_one_read_and_no_query(self):
        self._connect(self._docs("2026-10-30T10:00:00Z", "2026-10-30T11:00:00Z"))
        self.meta = self._Meta()
        self.fb.list_runs(10)
        before_log, before_reads = len(self.log), self.fb.reads_today()
        for _ in range(5):
            self._later(); self.fb.list_runs(10)
        self.assertEqual(len(self.log), before_log)                       # no query reached the collection
        self.assertEqual(self.fb.reads_today() - before_reads, 5)         # one change-stamp read per check

    def test_a_teammates_write_moves_the_stamp_and_only_the_new_documents_are_read(self):
        self._connect(self._docs("2026-10-30T10:00:00Z", "2026-10-30T11:00:00Z"))
        self.meta = self._Meta()
        self.fb.list_runs(10)
        self.docs.append(self._Doc("new", {"timestamp_utc": "2026-10-31T08:00:00Z"}))
        self.meta.stamps["runs"] = "123"                                  # what their Lab writes after saving a run
        self._later()
        self.assertEqual(len(self.fb.list_runs(10)), 3)
        self.assertEqual([x for x in self.log if x[0] == "where"][-1][1], "2026-10-30T11:00:00Z")
        self.assertEqual([x for x in self.log if x[0] == "stream"][-1][1], 2)   # the newest known one plus the new one

    def test_our_own_write_shows_at_once_and_moves_the_stamp(self):
        self._connect(self._docs("2026-10-30T10:00:00Z"))
        self.meta = self._Meta()
        self.fb.list_runs(10)
        self.docs.append(self._Doc("mine", {"timestamp_utc": "2026-10-31T09:00:00Z"}))
        self.fb._touch("runs")                                            # what write_run does after set()
        self.assertIn("runs", self.meta.stamps)
        self.assertEqual(len(self.fb.list_runs(10)), 2)                   # no waiting for the check interval

    def test_a_restart_reads_only_what_is_newer(self):
        self._connect(self._docs("2026-10-30T10:00:00Z", "2026-10-30T11:00:00Z"))
        self.fb.list_runs(10)
        self.fb._snap.clear(); self.fb._disk_loaded = False               # new process, same machine
        self.log.clear()
        self.assertEqual(len(self.fb.list_runs(10)), 2)
        self.assertEqual([x[0] for x in self.log if x[0] != "stream"], ["where"])     # incremental, not a full read

    def test_a_full_reread_happens_at_most_once_a_day(self):
        self._connect(self._docs("2026-10-30T10:00:00Z"))
        self.fb.list_runs(10)
        self._later()
        self.fb._snap["runs"]["full_at"] -= 3600 * 20                     # 20 hours old: still incremental
        self.log.clear(); self.fb.list_runs(10)
        self.assertEqual([x[0] for x in self.log if x[0] != "stream"], ["where"])
        self._later()
        self.fb._snap["runs"]["full_at"] -= 3600 * 6                      # now more than a day
        self.log.clear(); self.fb.list_runs(10)
        self.assertEqual([x[0] for x in self.log if x[0] != "stream"], [])

    def test_safety_poll_catches_a_teammate_with_an_older_lab(self):
        self._connect(self._docs("2026-10-30T10:00:00Z"))
        self.meta = self._Meta()
        self.fb.list_runs(10)
        self.docs.append(self._Doc("old-lab", {"timestamp_utc": "2026-10-31T08:00:00Z"}))   # no stamp was written for it
        self._later()
        self.assertEqual(len(self.fb.list_runs(10)), 1)                   # not yet
        self._later(); self.fb._snap["runs"]["queried_at"] -= self.fb.SAFETY_POLL_S + 1
        self.assertEqual(len(self.fb.list_runs(10)), 2)                   # the safety poll found it

    def test_daily_budget_stops_refreshing_and_says_so(self):
        from unittest import mock
        self._connect(self._docs("2026-10-30T10:00:00Z"))
        self.fb.list_runs(10)
        with mock.patch.object(self.fb, "read_budget", return_value=3):
            self.fb._spend(5)
            self.docs.append(self._Doc("x", {"timestamp_utc": "2026-10-31T08:00:00Z"}))
            self._later(); self.log.clear()
            got = self.fb.list_runs_ex(10)
        self.assertEqual(len(got["runs"]), 1)                              # the saved copy
        self.assertFalse(got["live"])
        self.assertIn("daily share", got["error"])
        self.assertEqual(self.log, [])                                     # nothing was asked of Firestore

    def test_budget_does_not_block_the_very_first_read(self):
        from unittest import mock
        self._connect(self._docs("2026-10-30T10:00:00Z"))
        with mock.patch.object(self.fb, "read_budget", return_value=1):
            self.fb._spend(50)
            self.assertEqual(len(self.fb.list_runs(10)), 1)

    def test_after_a_failed_read_it_waits_instead_of_retrying_every_page_load(self):
        self._connect(self._docs("2026-10-30T10:00:00Z"))
        self.fb.list_runs(10)
        self.fail = RuntimeError("503 Service Unavailable")
        self._later(); self.fb.list_runs(10)
        self.log.clear()
        for _ in range(4):
            self._later(); self.fb.list_runs(10)
        self.assertEqual(self.log, [])                                     # inside the wait: no new attempts
        self.fb._blocked_until["runs"] = 0                                 # the wait is over, Firestore is back
        self.fail = None; self._later()
        self.assertTrue(self.fb.list_runs_ex(10)["live"])

    def test_a_quota_error_waits_for_the_reset(self):
        self._connect(self._docs("2026-10-30T10:00:00Z"))
        self.fb.list_runs(10)
        self.fail = RuntimeError("429 Quota exceeded")
        self._later(); self.fb.list_runs(10)
        import time
        self.assertGreater(self.fb._blocked_until["runs"] - time.time(), 600)

    def test_read_budget_can_be_changed_in_the_environment(self):
        from unittest import mock
        with mock.patch.dict("os.environ", {"RELIOPS_FIRESTORE_READ_BUDGET": "1234"}):
            self.assertEqual(self.fb.read_budget(), 1234)
        with mock.patch.dict("os.environ", {"RELIOPS_FIRESTORE_READ_BUDGET": "0"}):
            self.assertEqual(self.fb.read_budget(), 0)                     # 0 = no limit
        with mock.patch.dict("os.environ", {"RELIOPS_FIRESTORE_READ_BUDGET": "junk"}):
            self.assertEqual(self.fb.read_budget(), self.fb.READ_BUDGET_DEFAULT)

    def test_service_account_json_pasted_in_every_common_way(self):
        import json
        sa = {"type": "service_account", "private_key": "-----BEGIN-----\nAAA\n-----END-----\n", "client_email": "x@y"}
        c = json.dumps(sa)
        for raw in (c, "'" + c + "'", '"' + c + '"', '"' + c.replace('"', '\\"') + '"', c + " # firebase", json.dumps(sa, indent=2)):
            parsed, err = self.fb.parse_service_account_json(raw)
            self.assertEqual(parsed, sa, raw[:30])
        self.assertIsNone(self.fb.parse_service_account_json("not json")[0])

    def test_env_reader_keeps_double_quoted_json_whole(self):
        import json
        sa = {"type": "service_account", "client_email": "x@y"}
        env = self.tmp / ".env"
        env.write_text('SERVICE_ACCOUNT_KEY="' + json.dumps(sa) + '"\nOTHER=1\n')
        parsed, _ = self.fb.parse_service_account_json(runner.read_env_file(env)["SERVICE_ACCOUNT_KEY"])
        self.assertEqual(parsed, sa)
        self.assertEqual(runner.read_env_file(env)["OTHER"], "1")

    def test_first_read_is_full_then_only_newer_documents(self):
        docs = [self._Doc("a", {"timestamp_utc": "2026-10-30T10:00:00Z"}), self._Doc("b", {"timestamp_utc": "2026-10-30T11:00:00Z"})]
        self._connect(docs)
        self.assertEqual(len(self.fb.list_runs(10)), 2)
        self.docs.append(self._Doc("c", {"timestamp_utc": "2026-10-31T09:00:00Z"}))
        self.fb._snap["runs"]["checked_at"] = 0           # the short wait between checks has passed
        self.assertEqual({r["timestamp_utc"][:10] for r in self.fb.list_runs(10)}, {"2026-10-30", "2026-10-31"})
        self.assertEqual([x for x in self.log if x[0] == "where"][-1][1], "2026-10-30T11:00:00Z")

    def test_a_failed_read_keeps_the_saved_copy_and_says_why(self):
        self._connect([self._Doc("a", {"timestamp_utc": "2026-10-30T10:00:00Z", "run_by": "Noura"})])
        self.assertEqual(self.fb.list_runs_ex(10)["live"], True)
        self.fail = RuntimeError("429 Quota exceeded for quota metric 'Read requests'")
        self.fb._snap["runs"]["checked_at"] = 0
        got = self.fb.list_runs_ex(10)
        self.assertEqual([r["run_by"] for r in got["runs"]], ["Noura"])      # still shown
        self.assertFalse(got["live"])
        self.assertIn("quota", got["error"].lower())

    def test_saved_copy_survives_a_restart(self):
        self._connect([self._Doc("a", {"timestamp_utc": "2026-10-30T10:00:00Z", "run_by": "Noura"})])
        self.fb.list_runs(10)
        self.fb._snap.clear(); self.fb._disk_loaded = False; self.fb._client = None   # new process, no credentials
        got = self.fb.list_runs_ex(10)
        self.assertEqual([r["run_by"] for r in got["runs"]], ["Noura"])
        self.assertFalse(got["live"])

    def test_page_data_adds_own_runs_to_a_saved_copy(self):
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        from unittest import mock
        remote = {"runs": [{"run_id": "t1", "timestamp_utc": "2026-10-30T10:00:00Z", "run_by": "Noura", "problem_id": "p"}],
                  "live": False, "error": "x", "synced_at": None}
        own = [{"run_id": "o1", "timestamp_utc": "2026-10-31T10:00:00Z", "run_by": "Omar Betawy", "problem_id": "p"}]
        with mock.patch.object(app_module.firebase_sync, "list_runs_ex", return_value=remote), \
                mock.patch.object(runner, "list_local_runs", return_value=own):
            source, runs = app_module._collect_runs(50)
        self.assertEqual(source, "firestore-saved-copy")
        self.assertEqual({r["run_by"] for r in runs}, {"Noura", "Omar Betawy"})


class AgentSwitchTests(unittest.TestCase):
    """Per-step agent switches (ReliOps v2) and the token reading fix."""

    def setUp(self):
        import runner
        self.r = runner

    def test_clean_switches_validates_and_orders(self):
        self.assertEqual(self.r.clean_switches(["soak", "survey", "SURVEY"]), ["SURVEY", "SOAK"])
        self.assertEqual(self.r.clean_switches(None), [])
        with self.assertRaises(ValueError):
            self.r.clean_switches(["nonsense"])

    def test_a_step_with_switches_needs_the_v2_agent_and_keeps_them_in_order(self):
        import queueplan
        base = {"agent_id": "reliops_v2", "model_id": "m", "judge_model_id": "j", "problems": ["p"], "config_label": "B+S",
                "action_space": "typed+shell", "agent_switches": ["SURVEY", "TOKEN_LOG"]}
        step = queueplan.clean_step(base)
        self.assertEqual(step["agent_switches"], ["TOKEN_LOG", "SURVEY"])
        with self.assertRaises(ValueError):
            queueplan.clean_step({**base, "agent_id": "reliops_v1"})

    def test_a_run_with_other_switches_is_not_the_same_cell(self):
        import queueplan
        step = queueplan.clean_step({"agent_id": "reliops_v2", "model_id": "m", "judge_model_id": "j", "problems": ["p"],
                                     "config_label": "x", "action_space": "typed+shell", "agent_switches": ["SOAK"]})
        run = {"agent_id": "reliops_v2", "model_id": "m", "judge_model_id": "j", "config_label": "x", "action_space": "typed+shell",
               "run_class": "exploration", "agent_switches": "SOAK"}
        self.assertTrue(queueplan._matches(step, run))
        self.assertFalse(queueplan._matches(step, {**run, "agent_switches": "SURVEY"}))
        self.assertFalse(queueplan._matches(step, {**run, "agent_switches": ""}))

    def _campaign(self, agent, switches, env=None):
        import tempfile
        from pathlib import Path
        from unittest import mock
        r = self.r
        seen, records = [], []
        tmp = Path(tempfile.mkdtemp())

        def fake_stream(cmd, cwd=None, env=None):
            seen.append(dict(env or {}))
            return iter(["line\n"])
        with mock.patch.object(r, "sregym_dir", return_value=tmp), \
             mock.patch.object(r, "merged_env_vars", return_value=env or {}), \
             mock.patch.object(r, "preflight_warnings", return_value=[]), \
             mock.patch.object(r, "network_problems", return_value=[]), \
             mock.patch.object(r, "cluster_node_problems", return_value=None), \
             mock.patch.object(r, "_stream", side_effect=fake_stream), \
             mock.patch.object(r, "_latest_result_row", return_value={"Diagnosis.success": True, "Mitigation.success": True}), \
             mock.patch.object(r, "_find_transcript", return_value=None), \
             mock.patch.object(r, "_start_recorder", return_value=None), \
             mock.patch.object(r, "_stop_recorder"), \
             mock.patch.object(r, "_git_commit_safe", return_value="abc"), \
             mock.patch.object(r, "_problem_log_path", side_effect=lambda p, rep, n: tmp / f"{p}-{rep}.log"):
            log = "".join(r.stream_campaign(agent=agent, action_space="typed+shell", model="gemini/x", judge_model="gemini/x",
                                            problems=["p1"], repeat_n=1, force_build=False, config_label="B+SURVEY",
                                            agent_switches=switches, on_result=records.append))
        return log, seen, records

    def test_chosen_switches_are_on_and_every_other_one_is_off_even_if_the_env_file_says_otherwise(self):
        log, seen, records = self._campaign("reliops_v2", ["SURVEY", "TOKEN_LOG"], env={"REACT_V1_SOAK": "on"})
        env = seen[0]
        self.assertEqual((env["REACT_V1_SURVEY"], env["REACT_V1_TOKEN_LOG"], env["REACT_V1_SOAK"], env["REACT_V1_LEDGER"]),
                         ("on", "on", "off", "off"))
        self.assertEqual(env["REACT_V1_VARIANT"], "B+SURVEY")
        self.assertEqual(records[0]["agent_switches"], "TOKEN_LOG+SURVEY")

    def test_switches_on_the_v1_agent_stop_the_run_before_anything_starts(self):
        log, seen, records = self._campaign("reliops_v1", ["SURVEY"])
        self.assertEqual((seen, records), ([], []))
        self.assertIn("Nothing was run", log)

    def test_v1_runs_get_no_switch_variables(self):
        _, seen, records = self._campaign("reliops_v1", None)
        self.assertFalse([k for k in seen[0] if k.startswith("REACT_V1_") and k not in ("REACT_V1_ACTION_SPACE", "REACT_V1_LOG_OBS", "REACT_V1_LOG_OBS_MAX")])
        self.assertEqual(records[0]["agent_switches"], "")

    def test_tokens_are_read_from_either_key_format(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock
        tmp = Path(tempfile.mkdtemp())
        (tmp / "t.jsonl").write_text("\n".join(json.dumps(x) for x in [
            {"type": "model_call", "usage": {"input_tokens": 100, "output_tokens": 10}},
            {"type": "model_call", "usage": {"prompt_tokens": 20, "completion_tokens": 5}},
            {"type": "action"}]) + "\n")
        with mock.patch.object(self.r, "sregym_dir", return_value=tmp):
            self.assertEqual(self.r.transcript_stats("t.jsonl"),
                             {"prompt_tokens": 120, "completion_tokens": 15, "total_tokens": 135, "num_llm_calls": 2, "num_tool_calls": 1})

    def test_old_rows_get_their_tokens_back_from_the_local_transcript(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock
        try:
            import app as app_module
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"fastapi not available: {e}")
        tmp = Path(tempfile.mkdtemp())
        (tmp / "t.jsonl").write_text(json.dumps({"type": "model_call", "usage": {"input_tokens": 7, "output_tokens": 3}}) + "\n")
        with mock.patch.object(self.r, "sregym_dir", return_value=tmp):
            got = app_module._token_fields({"transcript_rel": "t.jsonl", "total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0})
            kept = app_module._token_fields({"transcript_rel": "t.jsonl", "total_tokens": 50, "prompt_tokens": 40, "completion_tokens": 10})
            none = app_module._token_fields({"total_tokens": 0})
        self.assertEqual(got["total_tokens"], 10)
        self.assertEqual(kept["total_tokens"], 50)      # a stored value is never overwritten
        self.assertEqual(none["total_tokens"], 0)


class ContinueSavesEditsTests(unittest.TestCase):
    """Continue must run what is on screen, not the last saved copy (a force-build ticked after the last save was ignored)."""

    def test_the_continue_button_saves_pending_edits_before_it_starts(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parent.parent / "frontend" / "queue.js").read_text(encoding="utf-8")
        start = js.index('$("q-continue").addEventListener("click"')
        handler = js[start:js.index("async function requestStop", start)]
        self.assertIn("saveQueue(true)", handler)
        self.assertLess(handler.index("saveQueue(true)"), handler.index("/api/queue/continue"))

    def test_a_rebuild_does_not_also_warn_about_an_old_image(self):
        from unittest import mock
        r = __import__("runner")
        with mock.patch.object(r.subprocess, "run", side_effect=AssertionError("image inspected")):
            self.assertEqual([w for w in r.preflight_warnings({}, "gemini/x", "reliops_v2", rebuilding=True) if "older" in w], [])


HELM_DNS_LOG = (
    "Helm install failed for release 'promtail' in namespace 'observe'. Chart: grafana/promtail. Error output:\n"
    'Error: INSTALLATION FAILED: Get "https://github.com/grafana/helm-charts/releases/download/promtail-6.17.1/promtail-6.17.1.tgz": '
    "dial tcp: lookup github.com on 10.255.255.254:53: read udp 10.255.255.254:35260->10.255.255.254:53: i/o timeout\n"
    "start_problem failed for 'p' (deploy attempt 1/3)\n")
SSL_LOG = ("llm_backend.get_llm_backend - OpenAI API error occurred: litellm.APIConnectionError: GeminiException - "
           "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol (_ssl.c:1010). Retrying in 1 seconds... (Attempt 1/5)\n"
           "RuntimeError: Max retries exceeded. Unable to reach the judge model\nJudge pre-flight check failed\n")


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.r = __import__("runner")

    def test_a_dns_timeout_or_dropped_tls_connection_is_named_as_the_internet(self):
        for log in (HELM_DNS_LOG, SSL_LOG):
            kind, why = self.r.classify_incomplete(log)
            self.assertEqual(kind, "network", log[:60])
            self.assertIn("internet connection", why)

    def test_a_rejected_key_or_a_cluster_dns_lookup_is_not_read_as_the_internet(self):
        self.assertEqual(self.r.classify_incomplete("litellm.AuthenticationError: API key not valid\nMax retries exceeded. Unable to x")[0], "key")
        self.assertNotEqual(self.r.classify_incomplete("dial tcp: lookup mongodb-rate on 10.96.0.10:53: i/o timeout\nstart_problem failed (deploy attempt 1/1)\n")[0], "network")

    def test_the_reachability_check_names_the_host_and_the_reason(self):
        from unittest import mock
        with mock.patch.object(self.r.socket, "getaddrinfo", side_effect=OSError("timed out")):
            bad = self.r.network_problems(["github.com"])
        self.assertEqual(len(bad), 1)
        self.assertIn("github.com (name lookup failed", bad[0])

    def test_hosts_follow_the_model_and_any_gateway(self):
        self.assertEqual(self.r.network_hosts({}, "gemini/x"), ["github.com", "generativelanguage.googleapis.com"])
        self.assertEqual(self.r.network_hosts({"AGENT_API_BASE": "https://gw.example.com:8443/v1"}, "gemini/x"), ["github.com", "gw.example.com:8443"])
        self.assertEqual(self.r.network_hosts({"AGENT_API_BASE": "http://127.0.0.1:8790/v1beta"}, "gemini/x"), ["github.com", "127.0.0.1:8790"])
        self.assertEqual(self.r.network_hosts({"AGENT_API_BASE": "https://gw.example.com/v1"}, "gemini/x"), ["github.com", "gw.example.com"])
        self.assertEqual(self.r.max_network_wait_min({"RELIOPS_NET_WAIT_MIN": "0"}), 0.0)
        self.assertEqual(self.r.max_network_wait_min({}), 30.0)

    def _campaign(self, down_for):
        """Runs one problem while the network is down for the first `down_for` checks."""
        import tempfile
        from pathlib import Path
        from unittest import mock
        r = self.r
        calls = {"n": 0}

        def check(hosts, timeout=6.0):
            calls["n"] += 1
            return ["github.com (name lookup failed: timed out)"] if calls["n"] <= down_for else []

        records = []
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(r, "sregym_dir", return_value=tmp), mock.patch.object(r, "merged_env_vars", return_value={"RELIOPS_NET_WAIT_MIN": "1"}), \
             mock.patch.object(r, "preflight_warnings", return_value=[]), mock.patch.object(r, "network_problems", side_effect=check), \
             mock.patch.object(r, "cluster_node_problems", return_value=None), mock.patch.object(r.time, "sleep"), \
             mock.patch.object(r, "_stream", side_effect=lambda *a, **k: iter(["line\n"])), \
             mock.patch.object(r, "_latest_result_row", return_value={"Diagnosis.success": True, "Mitigation.success": True}), \
             mock.patch.object(r, "_find_transcript", return_value=None), mock.patch.object(r, "_start_recorder", return_value=None), \
             mock.patch.object(r, "_stop_recorder"), mock.patch.object(r, "_git_commit_safe", return_value="abc"), \
             mock.patch.object(r, "_problem_log_path", side_effect=lambda p, rep, n: tmp / f"{p}-{rep}.log"):
            self.addCleanup(r._halt, None)
            log = "".join(r.stream_campaign(agent="reliops_v1", action_space="typed", model="gemini/x", judge_model="gemini/x",
                                            problems=["p1"], repeat_n=1, force_build=False, on_result=records.append))
        return log, records

    def test_a_short_outage_is_waited_out_and_the_run_then_starts(self):
        log, records = self._campaign(down_for=2)
        self.assertIn("[network] cannot reach github.com", log)
        self.assertIn("connection is back", log)
        self.assertEqual(len(records), 1)

    def test_a_long_outage_stops_the_queue_before_any_run_is_wasted(self):
        log, records = self._campaign(down_for=999)
        self.assertEqual(records, [])
        self.assertIn("has been down for 1 minutes", log)
        self.assertIn("internet connection is down", self.r.halt_reason())


class SwitchKnownByAgentCodeTests(unittest.TestCase):
    def test_stops_when_clone_does_not_know_a_switch(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from backend import runner
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            feat = root / "ReliOps" / "agent" / "react_v2"
            feat.mkdir(parents=True)
            (feat / "features.py").write_text('SWITCHES = {"TOKEN_LOG": 1, "SOAK": 1}\n')
            with mock.patch.object(runner, "DEFAULT_WORKDIR", root), mock.patch.object(runner, "_git_commit_safe", return_value="0d38838dabc"):
                self.assertIsNone(runner.agent_switch_problem("reliops_v2", ["TOKEN_LOG", "SOAK"]))
                msg = runner.agent_switch_problem("reliops_v2", ["TOKEN_LOG", "NULL_AGENT"])
                self.assertIn("NULL_AGENT", msg)
                self.assertIn("0d38838d", msg)
                self.assertNotIn("TOKEN_LOG", msg.split("know")[1].split(",")[0])
                # the image's copy is checked too
                (root / "ReliOps" / "external" / "envs" / "sregym" / "clients" / "reliops_v2").mkdir(parents=True)
                (root / "ReliOps" / "external" / "envs" / "sregym" / "clients" / "reliops_v2" / "features.py").write_text('"TOKEN_LOG"')
                self.assertIn("SOAK", runner.agent_switch_problem("reliops_v2", ["SOAK"]))
                self.assertIsNone(runner.agent_switch_problem("other_agent", ["NULL_AGENT"]))
                self.assertIsNone(runner.agent_switch_problem("reliops_v2", []))

    def test_machine_versions_is_one_line_and_never_raises(self):
        from unittest import mock
        from backend import runner
        with mock.patch.object(runner.shutil, "which", return_value=None):
            self.assertEqual(runner.machine_versions(), "")
        out = {("kind", "--version"): "kind version 0.30.0\n", ("helm", "version", "--short"): "v3.16.4+g1\n"}
        def fake(cmd, timeout=8):
            return out.get(tuple(cmd), "")
        with mock.patch.object(runner.shutil, "which", side_effect=lambda c: "/x/" + c if c in ("kind", "helm") else None), \
             mock.patch.object(runner, "_probe", side_effect=fake):
            self.assertEqual(runner.machine_versions(), "kind 0.30.0; helm v3.16.4")


class AgentImageStaleTests(unittest.TestCase):
    """A run must not use an agent image older than the agent copy it is built from (9 Nov 2026: FLAT_ARGS was ignored)."""

    def _setup(self, created_iso, file_age_s):
        import time as _t
        d = tempfile.mkdtemp()
        f = Path(d) / "clients" / "reliops_v2" / "features.py"
        f.parent.mkdir(parents=True)
        f.write_text("x")
        t = _t.time() - file_age_s
        os.utime(f, (t, t))
        out = mock.Mock(returncode=0 if created_iso else 1, stdout=created_iso or "")
        return [mock.patch.object(runner, "sregym_dir", lambda: Path(d)),
                mock.patch.object(runner.shutil, "which", lambda _: "/usr/bin/docker"),
                mock.patch.object(runner.subprocess, "run", lambda *a, **k: out)]

    def _check(self, created_iso, file_age_s, agent="reliops_v2"):
        patches = self._setup(created_iso, file_age_s)
        for p in patches:
            p.start()
        try:
            return runner.agent_image_stale(agent)
        finally:
            for p in patches:
                p.stop()

    def test_copy_newer_than_image_means_rebuild(self):
        self.assertIn("changed after the agent image was built", self._check("2020-01-01T00:00:00.000000000Z", 10))

    def test_image_newer_than_copy_means_no_rebuild(self):
        self.assertIsNone(self._check("2999-01-01T00:00:00.000000000Z", 10))

    def test_missing_image_means_build(self):
        self.assertEqual(self._check(None, 10), "there is no agent image yet")

    def test_other_agents_are_left_alone(self):
        self.assertIsNone(self._check("2020-01-01T00:00:00Z", 10, agent="stratus"))
