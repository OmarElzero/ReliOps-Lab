"""The branch picker against real git repositories in a temporary folder: a stand-in for GitHub, the Lab's clone, and a small
stand-in SREGym clone with patch and sync scripts that behave like ReliOps' own. No network, cluster or model."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import branches
import runner

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull}

# like ReliOps' two scripts: the patch only adds what is missing, the sync replaces the agent folder
PATCH = """import pathlib
p = pathlib.Path("external/envs/sregym/sregym/service/container_runner.py")
text = p.read_text()
for name in {WANT}:
    if name not in text:
        text += name + chr(10)
p.write_text(text)
"""
SYNC = """set -e
mkdir -p external/envs/sregym/clients
rm -rf external/envs/sregym/clients/reliops_v13
cp -r reliops_agent external/envs/sregym/clients/reliops_v13
"""


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True, check=True).stdout.strip()


def write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def manifest(*ids):
    return json.dumps({"modules": [{"id": "KERNEL_THING", "kernel": True}] + [{"id": i, "summary": "does " + i} for i in ids]})


class BranchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        top = Path(self.tmp.name)
        self.origin, self.work = top / "origin", top / "work"
        self.origin.mkdir()
        self.work.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        write(self.origin, ".gitignore", "external/\n")
        write(self.origin, "scripts/apply_sregym_patches.py", PATCH.replace("{WANT}", repr(['"REACT_V1_WIDE_SCOPE"'])))
        write(self.origin, "scripts/sync_agent.sh", SYNC)
        write(self.origin, "reliops_agent/driver.py", "MAIN = 1\n")
        write(self.origin, "reliops_agent/manifests/v18.json", manifest("WIDE_SCOPE"))
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-qm", "main")
        git(self.origin, "checkout", "-qb", "teammate-variant")
        write(self.origin, "scripts/apply_sregym_patches.py",
              PATCH.replace("{WANT}", repr(['"REACT_V1_WIDE_SCOPE"', '"REACT_V1_NEW_VARIANT"'])))
        write(self.origin, "reliops_agent/modules/new_variant.py", "X = 1\n")
        write(self.origin, "reliops_agent/manifests/v19.json", manifest("WIDE_SCOPE", "NEW_VARIANT"))
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-qm", "variant")
        git(self.origin, "checkout", "-q", "main")

        patcher = mock.patch.object(runner, "DEFAULT_WORKDIR", self.work)
        patcher.start()
        self.addCleanup(patcher.stop)
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(runner, "RELIOPS_BRANCH", "main")):
            p.start()
            self.addCleanup(p.stop)
        git(self.work, "clone", "-q", str(self.origin), "ReliOps")
        self.repo = self.work / "ReliOps"
        self.sregym = self.repo / "external" / "envs" / "sregym"
        self.sregym.mkdir(parents=True)
        git(self.sregym, "init", "-q", "-b", "main")
        write(self.sregym, "sregym/service/container_runner.py", "allow = base\n")
        git(self.sregym, "add", "-A")
        git(self.sregym, "commit", "-qm", "pin")

    def switch(self, name):
        return "".join(branches.switch_stream(name))

    def allowed(self):
        return (self.sregym / "sregym/service/container_runner.py").read_text()

    def test_lists_branches_with_distance_from_main(self):
        rows = {b["name"]: b for b in branches.listing()["branches"]}
        self.assertEqual(set(rows), {"main", "teammate-variant"})
        self.assertEqual((rows["teammate-variant"]["ahead_of_main"], rows["teammate-variant"]["behind_main"]), (1, 0))

    def test_switch_loads_the_variant_and_switch_back_removes_it(self):
        self.assertNotIn("NEW_VARIANT", runner.all_switches())
        out = self.switch("teammate-variant")
        self.assertIn("now on teammate-variant", out)
        self.assertEqual(runner.reliops_branch(), "teammate-variant")
        self.assertEqual(runner.clean_switches(["new_variant"]), ["NEW_VARIANT"])
        copy = self.sregym / "clients" / "reliops_v13"
        self.assertTrue((copy / "modules" / "new_variant.py").is_file())
        self.assertIn("REACT_V1_NEW_VARIANT", self.allowed())
        self.assertIsNone(runner.agent_switch_problem("reliops_v13", ["NEW_VARIANT"]))

        self.assertIn("done", self.switch("main"))
        self.assertFalse((copy / "modules" / "new_variant.py").exists(), "the variant's code must not survive the switch")
        with self.assertRaises(ValueError):
            runner.clean_switches(["NEW_VARIANT"])

    def test_picks_up_new_commits_of_the_branch(self):
        self.switch("teammate-variant")
        self.switch("main")
        git(self.origin, "checkout", "-q", "teammate-variant")
        write(self.origin, "reliops_agent/driver.py", "MAIN = 2\n")
        git(self.origin, "commit", "-qam", "more")
        self.switch("teammate-variant")
        self.assertEqual((self.sregym / "clients/reliops_v13/driver.py").read_text(), "MAIN = 2\n")

    def test_run_setup_keeps_the_picked_branch(self):
        self.switch("teammate-variant")
        "".join(runner.ensure_clone())
        self.assertEqual(runner.git_branch_safe(), "teammate-variant")

    def test_the_results_file_keeps_the_branch(self):
        path = runner.append_csv_run({"run_id": "r1", "row": {}, "git_commit": "abc", "git_branch": "teammate-variant"})
        with path.open(encoding="utf-8", newline="") as f:
            self.assertEqual(next(csv.DictReader(f))["git_branch"], "teammate-variant")

    def test_refuses_edited_files_and_unknown_or_unsafe_names(self):
        for bad in ("nope", "--force", "a..b", ""):
            self.assertNotIn("now on", self.switch(bad))
        write(self.repo, "reliops_agent/driver.py", "EDITED = 1\n")
        out = self.switch("teammate-variant")
        self.assertIn("not switched", out)
        self.assertEqual(runner.git_branch_safe(), "main")
        self.assertEqual((self.repo / "reliops_agent/driver.py").read_text(), "EDITED = 1\n")

    def test_a_switch_the_branch_does_not_forward_stops_the_run(self):
        self.switch("teammate-variant")
        write(self.sregym, "sregym/service/container_runner.py", "allow = base\n")
        self.assertIn("does not pass NEW_VARIANT", runner.agent_switch_problem("reliops_v13", ["NEW_VARIANT"]))
        self.assertIn("only in reliops_v13", runner.agent_switch_problem("reliops_v10", ["NEW_VARIANT"]))


class BranchApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        import app
        self.client = TestClient(app.app)

    def test_switch_needs_a_post_from_this_machine(self):
        self.assertEqual(self.client.get("/api/branches/switch?branch=main").status_code, 405)
        r = self.client.post("/api/branches/switch", json={"branch": "main"}, headers={"origin": "https://example.com"})
        self.assertEqual(r.status_code, 403)

    def test_switch_is_refused_while_a_job_runs(self):
        import jobs
        with mock.patch.object(jobs, "start", return_value=None):
            self.assertEqual(self.client.post("/api/branches/switch", json={"branch": "main"}).status_code, 409)

    def test_the_package_agent_is_offered(self):
        cfg = self.client.get("/api/config").json()
        self.assertIn("reliops_v13", [a["id"] for a in cfg["agents"]])
        self.assertIn("reliops_v13", cfg["switch_agents"])


if __name__ == "__main__":
    unittest.main()
