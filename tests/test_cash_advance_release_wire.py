"""Confirmed cash advance release evidence must survive the Accounting handoff."""
import unittest
from unittest.mock import patch

from core.integration_accounting import build_cash_advance_release_payload
from core.integration_outbox import canonical_accounting_payload


class CashAdvanceReleaseWireTests(unittest.TestCase):
    def payload(self, change=None, drawer_change=None, *, drawer_present=True):
        ca = {"id": 42, "employee_id": 7, "amount": 1500.25,
              "status": "Released", "release_confirmation_required": 1,
              "release_method": "Cash Drawer", "released_at": "2026-10-20",
              "approved_at": "2026-10-19", "released_by": "Synthetic Owner",
              "release_reference": "SYN-42", "drawer_movement_id": 8}
        ca.update(change or {})
        drawer = {"id": 8, "source_id": 42, "source_type": "Cash Advance",
                  "movement_type": "Cash Out", "amount": 1500.25,
                  "movement_date": "2026-10-20", "reference": "SYN-42"}
        drawer.update(drawer_change or {})
        with patch("core.integration_accounting.fetchone", side_effect=[
            ca, {"employee_code": "SYN", "full_name": "Synthetic Employee"},
            drawer if drawer_present else None
        ]), patch("core.integration_accounting.get_setting", side_effect=lambda conn, key, default: default):
            event = build_cash_advance_release_payload(None, 42)
        # The original amount cannot be replaced by a stray fallback field.
        event["payload"]["amount"] = 9999
        adapted = canonical_accounting_payload(event["event_type"], event)
        self.assertEqual(adapted["idempotency_key"], "hidden_oasis_staff_payroll:cash-advance-release:42:1")
        self.assertEqual(adapted["source_entity_id"], "42")
        self.assertEqual(adapted, canonical_accounting_payload(event["event_type"], event))
        return event, adapted

    def test_confirmed_drawer_release_preserves_original_identity(self):
        event, adapted = self.payload()
        self.assertEqual(adapted["financial_effect"], "cash_out")
        self.assertEqual(adapted["amount"], 1500.25)
        links = adapted["proposed_links"]
        self.assertEqual(links["counterparty_name"], "Synthetic Employee")
        self.assertEqual(links["staff_employee_id"], 7)
        self.assertEqual(links["release_date"], "2026-10-20")
        self.assertEqual(links["release_reference"], "SYN-42")
        self.assertEqual(links["drawer_movement_id"], 8)
        self.assertEqual(links["target_id"], "42")
        self.assertEqual(event["journal_preview"][0]["amount"], 1500.25)

    def test_inconsistent_release_never_proposes_cash_movement(self):
        for change, drawer_change, drawer_present in (
            ({"status": "Approved"}, {}, True),
            ({"amount": 0}, {}, True),
            ({"amount": None}, {}, True),
            ({"released_at": None}, {}, True),
            ({"historical_release_reason": "Historical"}, {}, True),
            ({}, {"amount": 1500.00}, True),
            ({}, {"source_id": 99}, True),
            ({}, {"reference": "OTHER"}, True),
            ({}, {}, False),
            ({"release_method": "GCash"}, {}, True),
        ):
            with self.subTest(change=change, drawer_change=drawer_change, drawer_present=drawer_present):
                event, adapted = self.payload(change, drawer_change, drawer_present=drawer_present)
                self.assertEqual(event["journal_preview"], [])
                self.assertEqual(adapted["financial_effect"], "reference_only")
                self.assertEqual(adapted["amount"], 0)
                self.assertIsNone(adapted["proposed_account_id"])
                self.assertEqual(adapted["proposed_links"]["target_type"], "staff_cash_advance")
                self.assertEqual(adapted["proposed_links"]["target_id"], "42")
                self.assertTrue(adapted["proposed_links"]["requires_manual_reconciliation"])

    def test_documented_digital_release_with_no_drawer_is_cash_out(self):
        event, adapted = self.payload({"release_method": "GCash", "drawer_movement_id": None},
                                      drawer_present=False)
        self.assertEqual(adapted["financial_effect"], "cash_out")
        self.assertEqual(adapted["amount"], 1500.25)
        self.assertEqual(adapted["proposed_links"]["payment_method"], "GCash")
        self.assertIsNone(adapted["proposed_links"]["drawer_movement_id"])
        self.assertEqual(event["journal_preview"][0]["amount"], 1500.25)
