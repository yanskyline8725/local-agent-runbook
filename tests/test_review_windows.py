"""Regression windows between control commits and DBOS step checkpoints."""

import tempfile
import unittest
from pathlib import Path

from runbook.control import Ledger, StaleReview
from runbook.engine import consume_decision, finish_run


class ReviewWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="runbook-review-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "workspace").mkdir()
        self.input = self.root / "workspace" / "input.txt"
        self.input.write_text("original input", encoding="utf-8")
        self.ledger = Ledger.create(self.root, {"goal": "review window"})
        self.artifact = self.root / "review.md"
        self.artifact.write_text("reviewed output", encoding="utf-8")

    def approval(self, kind="review", action="approve"):
        gate = self.ledger.open_gate("gate-0", kind, self.artifact, {"ok": True})
        decision = self.ledger.decide(action, "", "decision-0", gate["digest"])
        return gate, decision

    def test_consumption_can_replay_after_control_commit_before_checkpoint(self):
        gate, decision = self.approval()
        first = consume_decision(str(self.root), gate, decision)
        second = consume_decision(str(self.root), gate, decision)
        self.assertEqual(first, second)

    def test_cached_approval_does_not_authorize_changed_workspace_dispatch(self):
        gate, decision = self.approval()
        consume_decision(str(self.root), gate, decision)
        self.input.write_text("changed after cached approval", encoding="utf-8")
        with self.assertRaises(StaleReview):
            self.ledger.reserve("implement", 0)
        self.assertEqual(self.ledger.snapshot()["attempts"], [])

    def test_cached_acceptance_does_not_accept_later_changed_workspace(self):
        gate, decision = self.approval("acceptance", "accept")
        consume_decision(str(self.root), gate, decision)
        self.input.write_text("changed after cached acceptance", encoding="utf-8")
        with self.assertRaises(StaleReview):
            finish_run(str(self.root), "ACCEPTED")
        self.assertFalse(self.ledger.snapshot()["accepted"])

    def test_stop_after_acceptance_message_before_finish_wins(self):
        gate, decision = self.approval("acceptance", "accept")
        consume_decision(str(self.root), gate, decision)
        self.ledger.stop()
        result = finish_run(str(self.root), "ACCEPTED")
        self.assertEqual(result["state"], "STOPPED")
        self.assertFalse(self.ledger.snapshot()["accepted"])


if __name__ == "__main__":
    unittest.main()
