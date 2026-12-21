from pathlib import Path
import unittest

from training import catalogue


class DecemberPayrollParity(unittest.TestCase):
    def test_training_route_and_boundary_match_cutoff_selector(self):
        lesson = catalogue.BY_ID["payroll-draft"]
        self.assertEqual(lesson["role"], "payroll")
        self.assertTrue(lesson["route"].startswith("/cutoff?"))
        self.assertTrue(any("not earlier than To" in step for step in lesson["steps"]))
        selector = Path("apps/web/components/CutoffDateSelector.tsx").read_text()
        self.assertIn("min={selectedEnd || undefined}", selector)
        self.assertNotIn("min={today}", selector)

    def test_request_is_not_release_and_owner_remains_issuer(self):
        requested = catalogue.BY_ID["cash-request"]
        released = catalogue.BY_ID["cash-release"]
        self.assertIn("Pending", requested["brief"])
        self.assertTrue(any("not a repayment" in step for step in requested["steps"]))
        self.assertEqual(released["role"], "owner")
        self.assertIn("Approved", released["brief"])
        self.assertTrue(any("actually handed out" in step for step in released["steps"]))
