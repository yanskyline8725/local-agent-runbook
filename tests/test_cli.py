import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from runbook.control import Ledger


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="runbook-cli-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        Ledger.create(self.root, {"goal": "检查真实状态", "executor": "demo"})

    def call(self, *args):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "runbook", *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )

    def test_status_and_report_do_not_start_workflows(self):
        result = self.call("status", str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot = json.loads(result.stdout)
        self.assertEqual(snapshot["state"], "READY")
        self.assertFalse(snapshot["accepted"])
        result = self.call("report", str(self.root), "--format", "markdown")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("检查真实状态", result.stdout)
        self.assertIn("unknown", result.stdout)
        self.assertFalse((self.root / "execution.sqlite").exists())

    def test_stop_is_persistent_without_starting_a_worker(self):
        result = self.call("stop", str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(Ledger(self.root).snapshot()["stop_requested"])
        self.assertFalse((self.root / "execution.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
