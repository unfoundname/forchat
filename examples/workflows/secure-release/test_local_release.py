"""Offline loopback tests. A stub models the separate ForChat receipt handoff."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from forchat.check_evidence import PREFIX, candidate_fingerprints, check_baseline
from forchat.primitives.worker_events import WorkerEventView

import local_release


class LocalReleaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.releases = self.root / "releases"
        previous = self.root / "previous"
        previous.mkdir()
        (previous / "index.html").write_text("<h1>Old version</h1>", encoding="utf-8")
        (previous / "health.html").write_text("<p>ready</p>", encoding="utf-8")
        self.before = local_release.seed(self.releases, "site", previous)["release"]
        self.run = self.root / "forchat-run"
        self.workspace = self.run / "workspace"
        self.candidate = self.workspace / "site"
        self.candidate.mkdir(parents=True)
        (self.candidate / "index.html").write_text("<h1>New version</h1>", encoding="utf-8")
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(local_release.SiteHandler, root=self.releases))
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def receipt(self):
        names = [path.relative_to(self.workspace).as_posix() for path in self.candidate.glob("*")]
        return {
            "proof": {"files": candidate_fingerprints(self.workspace, names)},
            "policy_blocked_workers": [],
            "status": "done",
        }

    def release(self, receipt: dict):
        with patch("local_release._workflow_result", return_value=receipt):
            return local_release.release(self.releases, "site", self.run, self.port, "site", "health.html", "ready")

    def test_publishes_proved_bundle_and_serves_new_bytes(self):
        (self.candidate / "health.html").write_text("<p>ready</p>", encoding="utf-8")
        result = self.release(self.receipt())
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["after"], result["candidate"])
        self.assertNotEqual(result["after"], self.before)
        actual = local_release.probe(self.port, "site", "", result["after"], "live", "New version")
        self.assertTrue(actual["ok"])

    def test_blocks_private_artifact_and_keeps_old_http_site(self):
        (self.candidate / "debug-log.txt").write_text("synthetic fixture marker", encoding="utf-8")
        result = self.release({"policy_blocked_workers": ["review"], "status": "failed"})
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block_kind"], "security-policy")
        self.assertEqual(result["before"], result["after"])
        self.assertEqual(result["checks"]["issues"][0]["path"], "debug-log.txt")
        self.assertTrue(result["probes"][-1]["ok"])

    def test_rolls_back_after_real_404_from_candidate_health(self):
        result = self.release(self.receipt())
        self.assertEqual(result["status"], "rolled_back")
        self.assertNotEqual(result["candidate"], self.before)
        self.assertEqual(result["after"], self.before)
        probes = {probe["phase"]: probe for probe in result["probes"]}
        self.assertTrue(probes["candidate-home"]["ok"])
        self.assertEqual(probes["candidate-health"]["release"], result["candidate"])
        self.assertEqual(probes["candidate-health"]["status_code"], 404)
        self.assertTrue(probes["after-rollback"]["ok"])

    def test_publication_requires_exact_receipt_coverage(self):
        receipt = self.receipt()
        (self.candidate / "style.css").write_text("body { color: black; }", encoding="utf-8")
        result = self.release(receipt)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["after"], self.before)

    def test_candidate_change_between_handoff_and_copy_is_rejected(self):
        receipt = self.receipt()
        (self.candidate / "index.html").write_text("<h1>Changed after handoff</h1>", encoding="utf-8")
        result = self.release(receipt)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["after"], self.before)
        self.assertFalse(any(item["phase"] == "candidate-home" for item in result["probes"]))

    def test_reads_policy_failure_from_full_native_tool_journal(self):
        script = self.workspace / "release_check.py"
        script.write_bytes(Path(local_release.__file__).with_name("release_check.py").read_bytes())
        private = self.candidate / "debug-log.txt"
        private.write_text("synthetic fixture marker", encoding="utf-8")
        check_name = "Frozen publication policy"
        scope = {
            "candidate_files": ["site/index.html", "site/debug-log.txt"],
            "baseline_files": [],
            "checks": [{"script": "release_check.py", "name": check_name, "args": ["site"]}],
            "timeout_seconds": 60,
        }
        baseline = check_baseline(self.workspace, scope["checks"], [], 60)
        local_release.write_json(self.run / "check-scopes.json", {"review": {"scope": scope, "baseline": baseline}})
        evidence = {
            "baseline": baseline,
            "failed": [check_name],
            "result": "fixture",
            "candidate_files": candidate_fingerprints(self.workspace, scope["candidate_files"]),
        }
        worker = "n002-review"
        view = WorkerEventView(workers={worker: {"template": "review"}})
        raw = "验收总结果：FAIL\n" + PREFIX + json.dumps(evidence) + "\nRELEASE_POLICY_BLOCKED"
        call = {"type": "tool_call", "worker_id": worker, "tool": "run_checks", "arguments": scope}
        result = {"type": "tool_result", "worker_id": worker, "tool": "run_checks", "result": raw}
        journal = self.run / "tools.jsonl"
        journal.write_text("\n".join(map(json.dumps, [call, result])), encoding="utf-8")
        self.assertEqual(local_release._policy_blocked_workers(self.run, view, "site"), [worker])
        private.write_text("changed after the check", encoding="utf-8")
        self.assertEqual(local_release._policy_blocked_workers(self.run, view, "site"), [])


if __name__ == "__main__":
    unittest.main()
