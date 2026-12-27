"""Real process kills over the production DBOS workflow and control ledger."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from runbook.control import Ledger


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="runbook-recovery-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "workspace").mkdir()
        (self.root / "workspace" / "receipt.json").write_text(
            json.dumps(
                {
                    "status": "execution_complete_unverified",
                    "session_id": "ses_demo",
                    "summary": "controlled result",
                    "independently_verified": False,
                }
            ),
            encoding="utf-8",
        )
        self.ledger = Ledger.create(
            self.root, {"goal": "recover the controlled actor", "executor": "demo"}
        )
        self.workers = []
        self.logs = []
        self.addCleanup(self.close_workers)

    def close_workers(self):
        for process in self.workers:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
            if process.stdin:
                process.stdin.close()
        for log in self.logs:
            log.close()

    def start(self, *args):
        log = (self.root / f"worker-{len(self.workers)}.log").open("wb")
        self.logs.append(log)
        process = subprocess.Popen(
            [
                sys.executable,
                "-X",
                "utf8",
                str(Path(__file__).with_name("engine_worker.py")),
                str(self.root),
                *args,
            ],
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=log,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.workers.append(process)
        return process

    def wait_for(self, predicate):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if predicate():
                return
            active = self.workers[-1]
            if active.poll() is not None:
                logs = [
                    p.read_text(encoding="utf-8", errors="replace")
                    for p in self.root.glob("worker-*.log")
                ]
                self.fail("Worker exited before expected evidence:\n" + "\n".join(logs))
            time.sleep(0.1)
        self.fail("Timed out waiting for observable state")

    def gate(self, kind):
        gate = self.ledger.snapshot()["gate"]
        return bool(gate and gate["kind"] == kind)

    def decide(self, action, feedback=""):
        from runbook.engine import submit_decision

        submit_decision(self.root, action, feedback)

    def calls(self):
        path = self.root / "external-calls.jsonl"
        return [json.loads(line)["phase"] for line in path.read_text(encoding="utf-8").splitlines()]

    def test_completed_plan_is_not_repeated_after_new_process_recovery(self):
        first = self.start()
        self.wait_for(lambda: self.gate("review"))
        self.assertEqual(self.calls(), ["plan"])
        first.kill()
        first.wait(timeout=10)
        second = self.start()
        self.decide("approve")
        self.wait_for(lambda: self.gate("acceptance"))
        self.assertEqual(self.calls(), ["plan", "implement"])
        self.decide("accept")
        self.assertEqual(second.wait(timeout=15), 0)
        self.assertTrue(self.ledger.snapshot()["accepted"])

    def test_effect_before_checkpoint_is_unknown_and_not_automatically_replayed(self):
        first = self.start("--pause-after-effect")
        self.wait_for(lambda: self.gate("review"))
        self.decide("approve")
        self.wait_for(lambda: (self.root / "effect-written").exists())
        first.kill()
        first.wait(timeout=10)
        second = self.start()
        self.wait_for(lambda: self.gate("unknown"))
        self.assertEqual(self.calls(), ["plan", "implement"])
        self.assertFalse(self.ledger.snapshot()["accepted"])
        self.decide("stop")
        self.assertEqual(second.wait(timeout=15), 0)


if __name__ == "__main__":
    unittest.main()
