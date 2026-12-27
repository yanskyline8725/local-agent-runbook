import unittest


class EvidenceTests(unittest.TestCase):
    def test_normal_exit_is_unverified_and_missing_usage_is_unknown(self):
        from runbook.evidence import render_receipt

        output = render_receipt(
            {
                "status": "execution_complete_unverified",
                "session_id": "ses_demo",
                "summary": "中文摘要",
                "independently_verified": False,
                "tools": 3,
                "errors": 0,
            }
        )
        self.assertIn("待独立验收", output)
        self.assertIn("中文摘要", output)
        self.assertIn("ses_demo", output)
        self.assertIn("unknown", output.lower())
        self.assertNotIn("已验收通过", output)

    def test_actual_verified_flag_is_not_derived_from_exit_status(self):
        from runbook.evidence import render_receipt

        output = render_receipt(
            {"status": "execution_complete_unverified", "independently_verified": True}
        )
        self.assertIn("已独立验证", output)


if __name__ == "__main__":
    unittest.main()
