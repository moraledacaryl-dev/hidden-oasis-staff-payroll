import unittest
from unittest.mock import patch

from core.integration_accounting import build_cash_advance_repayment_payload, build_13th_month_payload

from core.integration_outbox import (
    ACCOUNTING_EMPLOYEE_ENDPOINT,
    ACCOUNTING_FINANCIAL_ENDPOINT,
    canonical_accounting_payload,
    endpoint_for,
)


def _envelope(event_type: str, payload: dict):
    return {
        "external_source": "hidden_oasis_staff_payroll",
        "external_id": f"{event_type}:42:v1",
        "event_type": event_type,
        "source_record_type": "PayrollRun",
        "source_record_id": 42,
        "source_revision": 1,
        "correlation_id": "payroll-run:42",
        "payload": payload,
    }


class AccountingOutboxAdapterTests(unittest.TestCase):
    def test_accounting_routes_identity_and_financial_events_separately(self):
        self.assertEqual(
            endpoint_for("accounting", "employee.sync"),
            ACCOUNTING_EMPLOYEE_ENDPOINT,
        )
        self.assertEqual(
            endpoint_for("accounting", "payroll.run.paid"),
            ACCOUNTING_FINANCIAL_ENDPOINT,
        )

    def test_approved_payroll_becomes_reviewable_payable(self):
        result = canonical_accounting_payload(
            "payroll.run.approved",
            _envelope(
                "payroll.run.approved",
                {
                    "totals": {"net_pay": 12500},
                    "run": {"payment_date": "2026-07-31"},
                },
            ),
        )
        self.assertEqual(result["source_app"], "staff")
        self.assertEqual(result["financial_effect"], "payable")
        self.assertEqual(result["amount"], 12500)
        self.assertEqual(result["proposed_links"]["supplier_name"], "Employees")
        self.assertEqual(
            result["idempotency_key"],
            "hidden_oasis_staff_payroll:payroll.run.approved:42:v1:1",
        )

    def test_approval_links_staff_payout_date_and_exact_net(self):
        result = canonical_accounting_payload(
            "payroll.run.approved",
            _envelope("payroll.run.approved", {
                "totals": {"net_pay": 874.75, "gross_pay": 1000},
                "run": {"id": 42, "payout_date": "2026-09-01"},
            }),
        )
        self.assertEqual(result["financial_effect"], "payable")
        self.assertEqual(result["amount"], 874.75)
        self.assertEqual(result["proposed_links"]["due_date"], "2026-09-01")

    def test_zero_net_approval_and_payment_are_reference_only_not_gross(self):
        for event_type in ("payroll.run.approved", "payroll.run.paid"):
            with self.subTest(event_type=event_type):
                envelope = _envelope(event_type, {
                    "totals": {"net_pay": 0, "gross_pay": 1000},
                    "run": {"id": 42, "payout_date": "2026-09-01"},
                    "amount": 900,
                })
                result = canonical_accounting_payload(event_type, envelope)
                self.assertEqual(result["financial_effect"], "reference_only")
                self.assertEqual(result["amount"], 0)
                self.assertEqual(result["proposed_links"]["net_pay_evidence"], "reported")
                self.assertEqual(result["proposed_links"]["reported_net_pay"], 0)
                self.assertEqual(result["proposed_links"]["target_type"], "staff_payroll_run")
                self.assertEqual(result["proposed_links"]["target_id"], "42")
                self.assertFalse(result["proposed_links"]["requires_manual_reconciliation"])
                self.assertIsNone(result["proposed_account_id"])
                self.assertEqual(result["payload"], envelope)
                self.assertEqual(result, canonical_accounting_payload(event_type, envelope))

    def test_missing_invalid_or_conflicting_net_is_not_a_guessed_payable(self):
        inputs = (
            ({"totals": {"gross_pay": 1000}}, "not_reported"),
            ({"totals": {"net_pay": None, "gross_pay": 1000}}, "not_reported"),
            ({"totals": {"net_pay": "unknown"}}, "invalid"),
            ({"totals": {"net_pay": -1}}, "invalid"),
            ({"totals": {"net_pay": 700}, "run": {"net_pay": 800}}, "conflicting"),
        )
        for body, evidence in inputs:
            with self.subTest(body=body):
                result = canonical_accounting_payload("payroll.run.approved", _envelope("payroll.run.approved", body))
                self.assertEqual(result["financial_effect"], "reference_only")
                self.assertEqual(result["amount"], 0)
                self.assertEqual(result["proposed_links"]["net_pay_evidence"], evidence)
                self.assertIsNone(result["proposed_links"]["reported_net_pay"])
                self.assertTrue(result["proposed_links"]["requires_manual_reconciliation"])
                self.assertEqual(result["proposed_links"]["target_id"], "42")

    def test_paid_payroll_becomes_cash_out_for_daily_reconciliation(self):
        result = canonical_accounting_payload(
            "payroll.run.paid",
            _envelope(
                "payroll.run.paid",
                {
                    "totals": {"net_pay": 12000},
                    "run": {"payment_method": "bank_transfer"},
                },
            ),
        )
        self.assertEqual(result["financial_effect"], "cash_out")
        self.assertEqual(result["amount"], 12000)
        self.assertEqual(result["proposed_links"]["category"], "Payroll")
        self.assertEqual(
            result["proposed_links"]["payment_method"],
            "bank_transfer",
        )

    def test_paid_adjustment_revision_does_not_create_second_full_cash_out(self):
        result = canonical_accounting_payload(
            "payroll.run.paid",
            _envelope(
                "payroll.run.paid",
                {
                    "totals": {"net_pay": 12000},
                    "run": {
                        "id": 42,
                        "revision_of_run_id": 30,
                        "revision_treatment": "adjust_paid",
                    },
                },
            ),
        )
        self.assertEqual(result["financial_effect"], "reference_only")
        self.assertEqual(result["amount"], 0.0)
        self.assertIsNone(result["proposed_journal"])
        self.assertTrue(result["proposed_links"]["requires_manual_reconciliation"])
        self.assertEqual(result["proposed_links"]["reported_full_net_pay"], 12000)
        self.assertEqual(result["proposed_links"]["revision_of_run_id"], 30)

    def test_paid_adjustment_approval_does_not_create_second_full_payable(self):
        result = canonical_accounting_payload(
            "payroll.run.approved",
            _envelope(
                "payroll.run.approved",
                {
                    "totals": {"net_pay": 11000},
                    "run": {
                        "id": 42,
                        "revision_of_run_id": 30,
                        "revision_treatment": "adjust_paid",
                    },
                },
            ),
        )
        self.assertEqual(result["financial_effect"], "reference_only")
        self.assertEqual(result["amount"], 0.0)
        self.assertEqual(result["proposed_links"]["reported_full_net_pay"], 11000)

    def test_paid_payroll_without_documented_method_does_not_assume_bank_transfer(self):
        result = canonical_accounting_payload(
            "payroll.run.paid",
            _envelope("payroll.run.paid", {"totals": {"net_pay": 12000}, "run": {}}),
        )
        self.assertEqual(result["financial_effect"], "cash_out")
        self.assertEqual(result["amount"], 12000)
        self.assertIsNone(result["proposed_links"]["payment_method"])

    def test_explicit_payroll_payment_method_is_preserved(self):
        for method in ("cash", "gcash", "bank_transfer"):
            with self.subTest(method=method):
                result = canonical_accounting_payload(
                    "payroll.run.paid",
                    _envelope(
                        "payroll.run.paid",
                        {"totals": {"net_pay": 12000}, "run": {"payment_method": method}},
                    ),
                )
                self.assertEqual(result["proposed_links"]["payment_method"], method)

    def test_thirteenth_month_without_method_remains_unspecified(self):
        result = canonical_accounting_payload(
            "payroll.13th_month.paid",
            _envelope("payroll.13th_month.paid", {"run": {"net_13th_pay": 9000, "status": "Paid"}}),
        )
        self.assertIsNone(result["proposed_links"]["payment_method"])

    def test_cash_advance_release_is_real_cash_out(self):
        released = canonical_accounting_payload(
            "cash_advance.released",
            _envelope(
                "cash_advance.released",
                {"cash_advance": {"amount": 1500, "release_method": "cash"}},
            ),
        )
        self.assertEqual(released["financial_effect"], "cash_out")
        self.assertEqual(released["amount"], 1500)

    def test_cash_advance_release_without_method_is_not_assumed_cash(self):
        result = canonical_accounting_payload(
            "cash_advance.released",
            _envelope("cash_advance.released", {"cash_advance": {"amount": 1500}}),
        )
        self.assertEqual(result["financial_effect"], "cash_out")
        self.assertEqual(result["amount"], 1500)
        self.assertIsNone(result["proposed_links"]["payment_method"])

    def test_cash_advance_release_explicit_method_is_preserved(self):
        result = canonical_accounting_payload(
            "cash_advance.released",
            _envelope(
                "cash_advance.released",
                {"cash_advance": {"amount": 1500, "release_method": "GCash"}},
            ),
        )
        self.assertEqual(result["proposed_links"]["payment_method"], "GCash")

    def test_payroll_deducted_repayment_does_not_create_fictitious_cash_in(self):
        for repayment in (
            {"amount": 500, "payment_method": "payroll_deduction", "payroll_run_id": 12},
            {"amount": 500, "method": "Payroll Deduction", "payroll_run_id": 12},
            {"amount": 500, "method": "salary deduction"},
            {"amount": 500, "source": "Payroll"},
        ):
            with self.subTest(repayment=repayment):
                result = canonical_accounting_payload(
                    "cash_advance.repaid",
                    _envelope("cash_advance.repaid", {"repayment": repayment}),
                )
                self.assertEqual(result["financial_effect"], "reference_only")
                self.assertEqual(result["amount"], 500)
                self.assertEqual(result["proposed_links"]["payment_method"], "payroll_deduction")
                self.assertEqual(result["proposed_links"]["settlement_source"], "payroll_deduction_non_cash")
                self.assertIsNone(result["proposed_journal"])

    def test_unknown_repayment_method_stays_review_only_not_fictitious_cash(self):
        for repayment in (
            {"amount": 500},
            {"amount": 500, "source": "Manual"},
            {"amount": 500, "source": "Manual", "method": "Manual repayment"},
        ):
            with self.subTest(repayment=repayment):
                result = canonical_accounting_payload(
                    "cash_advance.repaid",
                    _envelope("cash_advance.repaid", {"repayment": repayment}),
                )
                self.assertEqual(result["financial_effect"], "reference_only")
                self.assertIsNone(result["proposed_links"]["payment_method"])
                self.assertTrue(
                    result["proposed_links"]["requires_manual_payment_method_verification"]
                )
                self.assertNotIn("settlement_source", result["proposed_links"])

    def test_conflicting_repayment_evidence_requires_manual_reconciliation(self):
        for repayment in (
            {"amount": 500, "source": "Manual", "payment_method": "Payroll deduction"},
            {"amount": 500, "source": "Manual", "method": "salary_deduction",
             "payroll_run_id": 12},
            {"amount": 500, "source": "Payroll", "payment_method": "Cash",
             "payroll_run_id": 12},
            {"amount": 500, "source": "Payroll", "payment_method": "GCash"},
            {"amount": 500, "payment_method": "Bank Transfer", "payroll_run_id": 12},
        ):
            with self.subTest(repayment=repayment):
                result = canonical_accounting_payload(
                    "cash_advance.repaid",
                    _envelope("cash_advance.repaid", {"repayment": repayment}),
                )
                self.assertEqual(result["financial_effect"], "reference_only")
                self.assertEqual(result["amount"], 500)
                self.assertIsNone(result["proposed_journal"])
                links = result["proposed_links"]
                self.assertIsNone(links["payment_method"])
                self.assertTrue(links["requires_manual_reconciliation"])
                self.assertTrue(links["requires_manual_payment_method_verification"])
                self.assertNotIn("settlement_source", links)
                self.assertEqual(links["payroll_run_id"], repayment.get("payroll_run_id"))

    def test_consistent_payroll_repayment_link_is_non_cash(self):
        result = canonical_accounting_payload(
            "cash_advance.repaid",
            _envelope(
                "cash_advance.repaid",
                {"repayment": {"amount": 500, "source": "Payroll",
                               "payment_method": "Payroll deduction",
                               "payroll_run_id": 12}},
            ),
        )
        self.assertEqual(result["financial_effect"], "reference_only")
        self.assertEqual(result["proposed_links"]["payment_method"], "payroll_deduction")
        self.assertEqual(result["proposed_links"]["settlement_source"], "payroll_deduction_non_cash")
        self.assertNotIn("requires_manual_reconciliation", result["proposed_links"])

    def test_manual_cash_and_bank_repayments_are_cash_in(self):
        for payment_method in ("Cash", "GCash", "Bank Transfer"):
            with self.subTest(payment_method=payment_method):
                result = canonical_accounting_payload(
                    "cash_advance.repaid",
                    _envelope(
                        "cash_advance.repaid",
                        {"repayment": {"amount": 500, "payment_method": payment_method}},
                    ),
                )
                self.assertEqual(result["financial_effect"], "cash_in")
                self.assertEqual(result["amount"], 500)
                self.assertEqual(result["proposed_links"]["payment_method"], payment_method)

    def test_repayment_sender_preview_matches_accounting_classification(self):
        for evidence, kind in (
            ({"source": "Payroll", "method": "Cash", "payroll_run_id": 9}, "conflict"),
            ({"source": "Manual", "method": "salary deduction"}, "conflict"),
            ({"method": "Bank Transfer", "payroll_run_id": 9}, "conflict"),
            ({"source": "Payroll", "method": "Payroll deduction", "payroll_run_id": 9}, "payroll"),
            ({"source": "Manual", "method": "GCash"}, "receipt"),
            ({"source": "Manual", "method": "Unverified"}, "unknown"),
        ):
            with self.subTest(evidence=evidence):
                repayment = {"id": 42, "cash_advance_id": 4, "amount": 500.25, **evidence}
                advance = {"id": 4, "employee_id": 2}
                employee = {"employee_code": "SYN", "full_name": "Synthetic"}
                with patch("core.integration_accounting.fetchone", side_effect=[repayment, advance, employee]), patch(
                    "core.integration_accounting.get_setting", side_effect=lambda conn, key, default: default
                ):
                    event = build_cash_advance_repayment_payload(None, 42)
                adapted = canonical_accounting_payload(event["event_type"], event)
                self.assertEqual(event["external_id"], "cash-advance-repayment:42")
                self.assertEqual(adapted["source_entity_id"], "42")
                self.assertEqual(adapted["idempotency_key"], "hidden_oasis_staff_payroll:cash-advance-repayment:42:1")
                self.assertEqual(adapted["payload"], event)
                self.assertEqual(adapted, canonical_accounting_payload(event["event_type"], event))
                self.assertEqual(adapted["amount"], 500.25)
                self.assertEqual(adapted["proposed_links"]["target_type"], "staff_cash_advance_repayment")
                self.assertEqual(adapted["proposed_links"]["target_id"], "42")
                self.assertEqual(adapted["proposed_links"]["cash_advance_id"], "4")
                self.assertEqual(adapted["financial_effect"], "cash_in" if kind == "receipt" else "reference_only")
                self.assertEqual(bool(event["journal_preview"]), kind == "payroll")
                if kind == "payroll":
                    self.assertEqual(event["journal_preview"][0]["amount"], 500.25)
                    self.assertEqual(adapted["proposed_links"]["settlement_source"], "payroll_deduction_non_cash")
                if kind == "conflict":
                    self.assertIn("Conflicting", event["receiver_instruction"])
                    self.assertTrue(adapted["proposed_links"]["requires_manual_reconciliation"])
                    self.assertNotIn("settlement_source", adapted["proposed_links"])

    def test_13th_month_sender_requires_paid_status_and_saved_positive_net(self):
        for status, net, effect in (
            ("Approved", 750.25, "reference_only"),
            ("Locked", 750.25, "reference_only"),
            ("Draft", 750.25, "reference_only"),
            (None, 750.25, "reference_only"),
            ("Paid", 0, "reference_only"),
            ("Paid", None, "reference_only"),
            ("Paid", -1, "reference_only"),
            ("Paid", 750.25, "cash_out"),
        ):
            with self.subTest(status=status, net=net):
                run = {"id": 42, "employee_id": 2, "year": 2026,
                       "status": status, "net_13th_pay": net, "release_date": "2026-12-20"}
                employee = {"employee_code": "SYN", "full_name": "Synthetic"}
                with patch("core.integration_accounting.fetchone", side_effect=[run, employee]), patch(
                    "core.integration_accounting.fetchall", return_value=[]
                ), patch("core.integration_accounting.get_setting", side_effect=lambda conn, key, default: default):
                    event = build_13th_month_payload(None, 42)
                # A legacy amount field cannot override missing or zero net.
                event["payload"]["amount"] = 1000
                adapted = canonical_accounting_payload(event["event_type"], event)
                self.assertEqual(adapted["financial_effect"], effect)
                self.assertEqual(adapted["source_entity_id"], "42")
                self.assertEqual(adapted["idempotency_key"], f"hidden_oasis_staff_payroll:13th-month:42:{status}:1")
                self.assertEqual(adapted["proposed_links"]["release_date"], "2026-12-20")
                self.assertEqual(adapted, canonical_accounting_payload(event["event_type"], event))
                self.assertEqual(bool(event["journal_preview"]), effect == "cash_out")
                if effect == "cash_out":
                    self.assertEqual(adapted["amount"], 750.25)
                    self.assertEqual(event["journal_preview"][0]["amount"], 750.25)
                else:
                    self.assertEqual(adapted["amount"], 0)
                    self.assertIsNone(adapted["proposed_account_id"])
                    self.assertEqual(adapted["proposed_links"]["target_type"], "staff_13th_month_run")
                    self.assertEqual(adapted["proposed_links"]["target_id"], "42")

    def test_13th_month_payment_is_cash_out(self):
        result = canonical_accounting_payload(
            "payroll.13th_month.paid",
            _envelope(
                "payroll.13th_month.paid",
                {"run": {"net_13th_pay": 9000, "status": "Paid"}},
            ),
        )
        self.assertEqual(result["financial_effect"], "cash_out")
        self.assertEqual(result["amount"], 9000)
        self.assertEqual(
            result["proposed_links"]["subcategory"],
            "13th Month Pay",
        )


if __name__ == "__main__":
    unittest.main()
