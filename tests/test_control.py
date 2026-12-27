"""Catch duplicate external effects, reset budgets, and stale review authorization."""

import json
import tempfile
import unittest
from pathlib import Path


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def open(self, **limits):
        from runbook.control import Ledger

        return Ledger.create(self.root, {"goal": "生成报告", "limits": limits})

    def test_unfinished_attempt_is_unknown_without_second_effect(self):
        ledger = self.open(max_attempts_per_phase=2)
        reservation = ledger.reserve("implement", 0)
        self.assertEqual(reservation["kind"], "new")
        (self.root / "external-effect.txt").write_text("one write", encoding="utf-8")
        from runbook.control import Ledger

        replay = Ledger(self.root).reserve("implement", 0)
        self.assertEqual(replay["kind"], "unknown")
        self.assertEqual(
            (self.root / "external-effect.txt").read_text(encoding="utf-8"), "one write"
        )
        self.assertEqual(len(ledger.snapshot()["attempts"]), 1)

    def test_completed_attempt_reuses_saved_result(self):
        ledger = self.open()
        ledger.reserve("plan", 0)
        ledger.finish("plan", 0, {"text": "一屏样例", "ok": True})
        saved = ledger.reserve("plan", 0)
        self.assertEqual(saved["kind"], "saved")
        self.assertEqual(saved["result"], {"text": "一屏样例", "ok": True})

    def test_total_attempt_limit_survives_reopening(self):
        ledger = self.open(max_attempts_per_phase=2)
        for index in range(2):
            self.assertEqual(ledger.reserve("implement", index)["kind"], "new")
            ledger.finish("implement", index, {"ok": False, "error": "bad output"})
        from runbook.control import Ledger, LimitReached

        with self.assertRaises(LimitReached):
            Ledger(self.root).reserve("implement", 2)
        self.assertEqual(len(ledger.snapshot()["attempts"]), 2)

    def test_stop_prevents_new_dispatch(self):
        ledger = self.open()
        ledger.stop()
        from runbook.control import Stopped

        with self.assertRaises(Stopped):
            ledger.reserve("plan", 0)

    def test_stop_does_not_erase_already_accepted_history(self):
        ledger = self.open()
        ledger.set_view("ACCEPTED")
        ledger.stop()
        self.assertTrue(ledger.snapshot()["accepted"])

    def test_completed_artifact_change_blocks_recovery(self):
        ledger = self.open()
        artifact = self.root / "completed-plan.md"
        artifact.write_text("accepted sample", encoding="utf-8")
        ledger.reserve("plan", 0)
        ledger.finish("plan", 0, {"ok": True, "artifact": str(artifact)})
        artifact.write_text("different plan", encoding="utf-8")
        from runbook.control import StaleReview

        with self.assertRaises(StaleReview):
            ledger.validate_contract()

    def test_stale_artifact_refuses_approval(self):
        ledger = self.open()
        artifact = self.root / "plan.md"
        artifact.write_text("sample one", encoding="utf-8")
        gate = ledger.open_gate("plan:0", "review", artifact, {"ok": True})
        artifact.write_text("silently changed", encoding="utf-8")
        from runbook.control import StaleReview

        with self.assertRaises(StaleReview):
            ledger.decide("approve", "", "review-1", gate["digest"])
        self.assertEqual(ledger.pending_decisions(), [])

    def test_changed_task_contract_cannot_resume(self):
        ledger = self.open()
        contract = json.loads((self.root / "contract.json").read_text(encoding="utf-8"))
        contract["goal"] = "a different goal"
        (self.root / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
        from runbook.control import StaleReview

        with self.assertRaises(StaleReview):
            ledger.validate_contract()

    def test_duplicate_decision_only_delivers_once_and_requires_passed_checks(self):
        ledger = self.open()
        artifact = self.root / "result.md"
        artifact.write_text("result", encoding="utf-8")
        gate = ledger.open_gate("final:0", "acceptance", artifact, {"ok": False})
        from runbook.control import StaleReview

        with self.assertRaises(StaleReview):
            ledger.decide("accept", "", "bad-acceptance", gate["digest"])
        ledger.open_gate("final:1", "acceptance", artifact, {"ok": True})
        ledger.decide("accept", "", "acceptance-1", gate["digest"])
        ledger.decide("accept", "", "acceptance-1", gate["digest"])
        self.assertEqual(len(ledger.pending_decisions()), 1)
        ledger.mark_delivered("acceptance-1")
        self.assertEqual(ledger.pending_decisions(), [])


if __name__ == "__main__":
    unittest.main()
