from __future__ import annotations

import json
import os
import socket
import sqlite3
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import InvalidOperation
from typing import Any

from core.active_employee_status import is_active_employee_status
from core.db import fetchall, fetchone, now_iso
from core.money import money_decimal, money_or_zero
from core.observability import utc_now, utc_storage_iso

STATUS_PENDING = "Pending"
STATUS_PROCESSING = "Processing"
STATUS_RETRY = "Retry"
STATUS_COMPLETED = "Completed"
STATUS_DEAD_LETTER = "Dead Letter"

DESTINATION_ENV = {
    "accounting": ("STAFF_PAYROLL_ACCOUNTING_SYNC_URL", "STAFF_PAYROLL_ACCOUNTING_SYNC_TOKEN"),
    "operations": ("STAFF_PAYROLL_OPERATIONS_SYNC_URL", "STAFF_PAYROLL_OPERATIONS_SYNC_TOKEN"),
    "pos": ("STAFF_PAYROLL_POS_SYNC_URL", "STAFF_PAYROLL_POS_SYNC_TOKEN"),
    "inventory": ("STAFF_PAYROLL_INVENTORY_SYNC_URL", "STAFF_PAYROLL_INVENTORY_SYNC_TOKEN"),
}

ACCOUNTING_EMPLOYEE_ENDPOINT = "/api/integrations/payroll/employees"
ACCOUNTING_FINANCIAL_ENDPOINT = "/api/integration-review/service-intake"
ACCOUNTING_FINANCIAL_EVENTS = {
    "payroll.run.approved",
    "payroll.run.paid",
    "payroll.13th_month.paid",
    "cash_advance.released",
    "cash_advance.repaid",
}

DEFAULT_ENDPOINTS = {
    "operations": "/api/integrations/staff/events",
    "pos": "/api/integrations/staff/employees",
    "inventory": "/api/v1/integrations/staff/employees",
}


def ensure_integration_schema(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(integration_outbox)").fetchall()}
    if not columns:
        # Two requests may observe a missing table before either finishes
        # creating it. IF NOT EXISTS closes that metadata-check/create race
        # without rewriting a concurrent writer's new outbox.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS integration_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                destination TEXT NOT NULL,
                event_type TEXT NOT NULL,
                external_source TEXT NOT NULL,
                external_id TEXT NOT NULL,
                source_type TEXT,
                source_id INTEGER,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 8,
                next_attempt_at TEXT,
                last_attempt_at TEXT,
                last_error TEXT,
                response_json TEXT,
                locked_at TEXT,
                locked_by TEXT,
                completed_at TEXT,
                dead_letter_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(destination, external_source, external_id)
            )
            """
        )
    elif "destination" not in columns:
        conn.execute("ALTER TABLE integration_outbox RENAME TO integration_outbox_legacy")
        conn.execute(
            """
            CREATE TABLE integration_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                destination TEXT NOT NULL,
                event_type TEXT NOT NULL,
                external_source TEXT NOT NULL,
                external_id TEXT NOT NULL,
                source_type TEXT,
                source_id INTEGER,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 8,
                next_attempt_at TEXT,
                last_attempt_at TEXT,
                last_error TEXT,
                response_json TEXT,
                locked_at TEXT,
                locked_by TEXT,
                completed_at TEXT,
                dead_letter_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(destination, external_source, external_id)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO integration_outbox(
                destination,event_type,external_source,external_id,source_type,source_id,
                payload_json,status,attempt_count,last_error,completed_at,created_at,updated_at
            )
            SELECT
                CASE WHEN event_type IN ('employee.sync','payroll.run.approved','payroll.run.paid','payroll.13th_month.paid','cash_advance.released','cash_advance.repaid')
                     THEN 'accounting' ELSE 'operations' END,
                event_type,external_source,external_id,source_type,source_id,payload_json,
                CASE status WHEN 'Ready' THEN 'Pending' WHEN 'Sent' THEN 'Completed' WHEN 'Error' THEN 'Retry' ELSE status END,
                attempt_count,last_error,sent_at,created_at,updated_at
            FROM integration_outbox_legacy
            """
        )
        conn.execute("DROP TABLE integration_outbox_legacy")
    else:
        additions = {
            "max_attempts": "INTEGER NOT NULL DEFAULT 8",
            "next_attempt_at": "TEXT",
            "last_attempt_at": "TEXT",
            "response_json": "TEXT",
            "locked_at": "TEXT",
            "locked_by": "TEXT",
            "completed_at": "TEXT",
            "dead_letter_at": "TEXT",
        }
        for column, definition in additions.items():
            if column not in columns:
                conn.execute(f"ALTER TABLE integration_outbox ADD COLUMN {column} {definition}")
    # Normalize legacy delivery-state names that can remain in databases
    # which were upgraded after the destination-aware outbox schema already
    # existed. claim_events() intentionally processes only Pending/Retry.
    conn.execute(
        """
        UPDATE integration_outbox
        SET status = CASE status
            WHEN 'Ready' THEN 'Pending'
            WHEN 'Sent' THEN 'Completed'
            WHEN 'Error' THEN 'Retry'
            ELSE status
        END,
        completed_at = CASE
            WHEN status='Sent'
            THEN COALESCE(completed_at, updated_at)
            ELSE completed_at
        END
        WHERE status IN ('Ready', 'Sent', 'Error')
        """
    )

    conn.execute("CREATE INDEX IF NOT EXISTS idx_integration_outbox_delivery ON integration_outbox(status,next_attempt_at,destination,id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_integration_outbox_source ON integration_outbox(source_type,source_id,event_type)")
    conn.commit()


def enqueue_event(
    conn: sqlite3.Connection,
    *,
    destination: str,
    event_type: str,
    external_source: str,
    external_id: str,
    source_type: str | None,
    source_id: int | None,
    payload: dict[str, Any],
    max_attempts: int = 8,
    schema_ready: bool = False,
) -> int:
    if schema_ready:
        # Callers which must atomically commit the business write and event
        # have already initialized the outbox BEFORE BEGIN IMMEDIATE.
        # ensure_integration_schema commits, so do not call it here.
        if not conn.in_transaction:
            raise RuntimeError("Transactional enqueue requires an open SQLite transaction")
        conn.execute("SELECT id FROM integration_outbox LIMIT 0")
    else:
        ensure_integration_schema(conn)
    now = now_iso()
    conn.execute(
        """
        INSERT INTO integration_outbox(
            destination,event_type,external_source,external_id,source_type,source_id,
            payload_json,status,attempt_count,max_attempts,next_attempt_at,created_at,updated_at
        ) VALUES(?,?,?,?,?,?,?,'Pending',0,?,?,?,?)
        ON CONFLICT(destination,external_source,external_id) DO UPDATE SET
            event_type=excluded.event_type,
            source_type=excluded.source_type,
            source_id=excluded.source_id,
            payload_json=excluded.payload_json,
            max_attempts=excluded.max_attempts,
            status=CASE WHEN integration_outbox.status='Completed' THEN 'Completed' ELSE 'Pending' END,
            next_attempt_at=CASE WHEN integration_outbox.status='Completed' THEN integration_outbox.next_attempt_at ELSE excluded.next_attempt_at END,
            last_error=CASE WHEN integration_outbox.status='Completed' THEN integration_outbox.last_error ELSE NULL END,
            updated_at=excluded.updated_at
        WHERE integration_outbox.status NOT IN ('Completed', 'Processing', 'Dead Letter')
        """,
        (
            destination,
            event_type,
            external_source,
            external_id,
            source_type,
            source_id,
            json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
            max(1, int(max_attempts)),
            now,
            now,
            now,
        ),
    )
    row = fetchone(
        conn,
        "SELECT id FROM integration_outbox WHERE destination=? AND external_source=? AND external_id=?",
        (destination, external_source, external_id),
    )
    return int(row["id"])


def enqueue_employee_sync(conn: sqlite3.Connection, employee_id: int) -> list[int]:
    row = fetchone(
        conn,
        "SELECT id,employee_code,full_name,department,position,employment_type,status,updated_at FROM employees WHERE id=?",
        (employee_id,),
    )
    if not row:
        raise ValueError(f"Employee {employee_id} not found")
    generated_at = now_iso()
    employee = {
        "employee_code": row["employee_code"],
        "display_name": row["full_name"],
        "department": row.get("department"),
        "position": row.get("position"),
        "role": row.get("employment_type"),
        "active": is_active_employee_status(row.get("status")),
        "primary_department": row.get("department"),
        "source_staff_id": row["id"],
    }
    version = str(row.get("updated_at") or generated_at).replace(" ", "T")
    envelope = {
        "external_source": "hidden_oasis_staff_payroll",
        "external_id": f"employee-sync:{employee_id}:{version}",
        "event_type": "employee.sync",
        "source_record_type": "Employee",
        "source_record_id": employee_id,
        "generated_at": generated_at,
        "schema_version": "2026-06-v1",
        "payload": {"employees": [employee]},
    }
    return [
        enqueue_event(
            conn,
            destination=destination,
            event_type="employee.sync",
            external_source=envelope["external_source"],
            external_id=envelope["external_id"],
            source_type="Employee",
            source_id=employee_id,
            payload=envelope,
        )
        for destination in DESTINATION_ENV
    ]


def destination_config(destination: str) -> tuple[str, str]:
    if destination not in DESTINATION_ENV:
        raise ValueError(f"Unsupported integration destination: {destination}")
    url_env, token_env = DESTINATION_ENV[destination]
    return os.getenv(url_env, "").strip(), os.getenv(token_env, "").strip()


def endpoint_for(destination: str, event_type: str) -> str:
    if destination == "accounting":
        if event_type == "employee.sync":
            return ACCOUNTING_EMPLOYEE_ENDPOINT
        if event_type in ACCOUNTING_FINANCIAL_EVENTS:
            return ACCOUNTING_FINANCIAL_ENDPOINT
        raise ValueError(f"Accounting does not accept {event_type}")
    endpoint = DEFAULT_ENDPOINTS.get(destination)
    if not endpoint:
        raise ValueError(f"No endpoint configured for {destination}")
    if destination in {"pos", "inventory"} and event_type != "employee.sync":
        raise ValueError(f"{destination} only accepts employee.sync during integration rollout")
    return endpoint


def _money(value: Any) -> float:
    return money_or_zero(value)


def _first_positive(*values: Any) -> float:
    for value in values:
        amount = _money(value)
        if amount > 0:
            return amount
    return 0.0


def _payroll_net_evidence(totals: dict[str, Any], run: dict[str, Any], body: dict[str, Any], *, paid: bool) -> tuple[float | None, str]:
    """Use explicit net evidence, never gross as a substitute for a payable."""
    values = [record["net_pay"] for record in (totals, run) if "net_pay" in record]
    # Retain the legacy explicit payment amount when no net field was reported.
    # It must never replace an explicit zero, missing-value field or conflict.
    if not values and paid and "amount" in body:
        values = [body["amount"]]
    if not values:
        return None, "not_reported"
    if any(value is None or value == "" or isinstance(value, bool) for value in values):
        return None, "not_reported"
    try:
        amounts = [money_decimal(value) for value in values]
        if any(not amount.is_finite() or amount < 0 for amount in amounts):
            return None, "invalid"
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return None, "invalid"
    if any(amount != amounts[0] for amount in amounts):
        return None, "conflicting"
    return float(amounts[0]), "reported"


def thirteenth_month_net_evidence(run: dict[str, Any]) -> tuple[float | None, str]:
    """Only the saved run's explicit net is evidence of its payment amount."""
    evidence = {"net_pay": run["net_13th_pay"]} if "net_13th_pay" in run else {}
    return _payroll_net_evidence(evidence, {}, {}, paid=False)


def cash_advance_release_evidence(body: dict[str, Any]) -> tuple[float | None, list[str]]:
    """Check original release evidence without inferring a drawer or bank account."""
    ca = body.get("cash_advance") if isinstance(body.get("cash_advance"), dict) else {}
    drawer = body.get("drawer_movement") if isinstance(body.get("drawer_movement"), dict) else None
    amount, state = _payroll_net_evidence(
        {"net_pay": ca["amount"]} if "amount" in ca else {}, {}, {}, paid=False,
    )
    issues = []
    if state != "reported" or amount is None or amount <= 0:
        issues.append("positive_original_advance_amount_required")
    if str(ca.get("historical_release_reason") or "").strip():
        issues.append("historical_release_is_not_new_cash")
    if ca.get("status") and str(ca["status"]).strip() != "Released":
        issues.append("advance_not_explicitly_released")
    method = str(ca.get("release_method") or "").strip()
    confirmed = str(ca.get("release_confirmation_required") or "") == "1"
    if confirmed and not all(str(ca.get(key) or "").strip() for key in (
        "released_at", "approved_at", "released_by", "release_reference", "release_method",
    )):
        issues.append("attributed_release_evidence_required")
    if method.lower() == "cash drawer":
        # A legacy record with no drawer evidence remains reviewable only
        # when the newer confirmation contract does not apply.
        if confirmed or ca.get("drawer_movement_id") or drawer:
            drawer_amount, _ = _payroll_net_evidence(
                {"net_pay": drawer.get("amount")} if drawer else {}, {}, {}, paid=False,
            )
            if not drawer or not all((
                bool(ca.get("drawer_movement_id")),
                bool(ca.get("id")),
                str(drawer.get("id")) == str(ca.get("drawer_movement_id")),
                str(drawer.get("source_id")) == str(ca.get("id")),
                drawer.get("source_type") == "Cash Advance",
                drawer.get("movement_type") == "Cash Out",
                drawer_amount is not None and drawer_amount == amount,
                str(drawer.get("movement_date") or "")[:10] == str(ca.get("released_at") or "")[:10],
                drawer.get("reference") == ca.get("release_reference"),
            )):
                issues.append("drawer_release_evidence_mismatch")
    elif drawer or ca.get("drawer_movement_id"):
        issues.append("non_drawer_release_has_drawer_evidence")
    return amount, issues


def repayment_settlement_evidence(repayment: dict[str, Any], body: dict[str, Any]) -> tuple[Any, bool, bool, bool]:
    """Shared classification used by Staff preview and Accounting intake."""
    # Payroll deductions do not bring additional cash into the business.
    # Manual receipts must have a documented receiving method: otherwise
    # a guessed cash-in could inflate cash or land in the wrong account.
    raw_method = (
        repayment.get("payment_method")
        or repayment.get("method")
        or body.get("payment_method")
    )
    normalized_method = "_".join(
        str(raw_method or "").strip().lower().replace("-", " ").replace("_", " ").split()
    )
    source = str(repayment.get("source") or "").strip().lower()
    method_is_payroll = normalized_method in {"payroll_deduction", "salary_deduction"}
    method_is_receipt = normalized_method in {
        "cash", "gcash", "bank", "bank_transfer", "bank_deposit",
        "cheque", "check", "maya",
    }
    run_linked_as_payroll = repayment.get("payroll_run_id") is not None and source != "manual"
    # Legacy source, method, and payroll-run links can disagree. Do not
    # select either a cash receipt or an accepted payroll deduction when
    # their evidence conflicts. Accounting must reconcile these manually.
    settlement_conflict = (
        (source == "manual" and method_is_payroll)
        or (source == "payroll" and method_is_receipt)
        or (run_linked_as_payroll and method_is_receipt)
    )
    payroll_deduction = (
        not settlement_conflict
        and (method_is_payroll or source == "payroll" or run_linked_as_payroll)
    )
    documented_receipt = (
        not settlement_conflict and not payroll_deduction and method_is_receipt
    )
    return raw_method, settlement_conflict, payroll_deduction, documented_receipt


def canonical_accounting_payload(event_type: str, envelope: dict[str, Any]) -> dict[str, Any]:
    """Translate Staff's durable event envelope to Accounting's review contract."""
    if event_type not in ACCOUNTING_FINANCIAL_EVENTS:
        return envelope

    body = envelope.get("payload") if isinstance(envelope.get("payload"), dict) else envelope
    totals = body.get("totals") if isinstance(body.get("totals"), dict) else {}
    run = body.get("run") if isinstance(body.get("run"), dict) else {}
    cash_advance = body.get("cash_advance") if isinstance(body.get("cash_advance"), dict) else {}
    repayment = body.get("repayment") if isinstance(body.get("repayment"), dict) else {}

    external_source = str(envelope.get("external_source") or "hidden_oasis_staff_payroll")
    external_id = str(envelope.get("external_id") or f"{event_type}:{body.get('id') or now_iso()}")
    source_type = str(envelope.get("source_record_type") or "PayrollEvent")
    source_id = str(envelope.get("source_record_id") or body.get("id") or run.get("id") or external_id)
    revision = int(envelope.get("source_revision") or body.get("source_revision") or 1)
    correlation_id = str(envelope.get("correlation_id") or external_id)
    proposed_account_id = body.get("accounting_account_id") or body.get("financial_account_id")

    financial_effect = "journal_only"
    amount = 0.0
    links: dict[str, Any] = {}
    proposed_journal: dict[str, Any] | None = None

    if event_type in {"payroll.run.approved", "payroll.run.paid"}:
        paid = event_type == "payroll.run.paid"
        reported_net, net_state = _payroll_net_evidence(totals, run, body, paid=paid)
        if reported_net is not None and reported_net > 0:
            amount = reported_net
            financial_effect = "cash_out" if paid else "payable"
            links = {
                "category": "Payroll",
                "subcategory": "Net Pay",
                "payment_method": run.get("payment_method") or body.get("payment_method"),
                "counterparty_name": "Employees",
            } if paid else {
                "supplier_name": "Employees",
                "payable_type": "payroll",
                "due_date": run.get("payout_date") or run.get("payment_date") or body.get("payment_date"),
                "category": "Payroll",
            }
        else:
            # Accounting's reference-only intake cannot post a cash movement or
            # payable. Preserve the original source record link and distinguish
            # a genuinely reported zero from unavailable or conflicting net pay.
            financial_effect = "reference_only"
            amount = 0.0
            proposed_account_id = None
            links = {
                "category": "Payroll",
                "subcategory": "Net Pay Evidence",
                "net_pay_evidence": net_state,
                "reported_net_pay": reported_net,
                "requires_manual_reconciliation": net_state != "reported",
                "review_instruction": (
                    "Reported net pay is zero; reconcile any gross payroll and deductions separately."
                    if net_state == "reported" else
                    "Verify the original net pay evidence; do not infer a payable or cash release."
                ),
            }
            run_identity = envelope.get("source_record_id") or run.get("id")
            if run_identity is not None:
                links["target_type"] = "staff_payroll_run"
                links["target_id"] = str(run_identity)
    elif event_type == "payroll.13th_month.paid":
        # Legacy sender labelled even Approved and Locked snapshots as paid.
        # Only actual, explicit Paid status and positive net evidence may
        # propose a cash release. Locking is not a second payment.
        status = str(run.get("status") or "").strip()
        reported_net, evidence = thirteenth_month_net_evidence(run)
        links = {
            "category": "Payroll",
            "subcategory": "13th Month Pay",
            "payment_method": run.get("payment_method") or body.get("payment_method"),
            "counterparty_name": "Employees",
            "release_date": run.get("release_date"),
        }
        if status == "Paid" and reported_net is not None and reported_net > 0:
            amount = reported_net
            financial_effect = "cash_out"
        else:
            financial_effect = "reference_only"
            proposed_account_id = None
            links.update({
                "payment_method": None,
                "reported_status": status or None,
                "reported_net_13th_pay": reported_net,
                "net_pay_evidence": evidence,
                "requires_manual_reconciliation": True,
                "review_instruction": "Verify the original paid 13th-month record; never post approved, locked, zero or unavailable net as another cash release.",
            })
            run_identity = envelope.get("source_record_id") or run.get("id")
            if run_identity is not None:
                links["target_type"] = "staff_13th_month_run"
                links["target_id"] = str(run_identity)
    elif event_type == "cash_advance.released":
        released_amount, release_issues = cash_advance_release_evidence(body)
        employee = body.get("employee") if isinstance(body.get("employee"), dict) else {}
        amount = released_amount if released_amount is not None and not release_issues else 0.0
        financial_effect = "cash_out" if amount > 0 else "reference_only"
        links = {
            "category": "Employee Cash Advance",
            "subcategory": "Release",
            "payment_method": cash_advance.get("release_method") or body.get("payment_method"),
            "counterparty_name": cash_advance.get("employee_name") or employee.get("full_name") or body.get("employee_name"),
            "release_date": cash_advance.get("released_at"),
            "release_reference": cash_advance.get("release_reference"),
            "staff_employee_id": cash_advance.get("employee_id"),
            "drawer_movement_id": cash_advance.get("drawer_movement_id"),
        }
        advance_identity = cash_advance.get("id") or envelope.get("source_record_id")
        if advance_identity is not None:
            links["target_type"] = "staff_cash_advance"
            links["target_id"] = str(advance_identity)
        if release_issues:
            proposed_account_id = None
            links.update({
                "requires_manual_reconciliation": True,
                "release_evidence_issues": release_issues,
                "reported_release_amount": released_amount,
                "review_instruction": "Reconcile the original release and drawer evidence before posting.",
            })
    elif event_type == "cash_advance.repaid":
        amount = _first_positive(repayment.get("amount"), body.get("amount"))
        raw_method, settlement_conflict, payroll_deduction, documented_receipt = repayment_settlement_evidence(repayment, body)
        financial_effect = "cash_in" if documented_receipt else "reference_only"
        links = {
            "category": "Employee Cash Advance",
            "subcategory": "Repayment",
            "payment_method": (
                "payroll_deduction" if payroll_deduction
                else str(raw_method).strip() if documented_receipt
                else None
            ),
            "counterparty_name": repayment.get("employee_name") or body.get("employee_name"),
        }
        # Reference-only review requires a real source identity, not a
        # guessed financial account or a generated target. Preserve the
        # repayment record identity and the original advance when available.
        repayment_identity = repayment.get("id") or envelope.get("source_record_id")
        if repayment_identity is not None:
            links["target_type"] = "staff_cash_advance_repayment"
            links["target_id"] = str(repayment_identity)
        advance_identity = repayment.get("cash_advance_id") or cash_advance.get("id")
        if advance_identity is not None:
            links["cash_advance_id"] = str(advance_identity)
        if financial_effect == "reference_only":
            proposed_account_id = None
        if settlement_conflict:
            links["requires_manual_reconciliation"] = True
            links["requires_manual_payment_method_verification"] = True
            links["repayment_source"] = repayment.get("source")
            links["reported_payment_method"] = raw_method
            links["payroll_run_id"] = repayment.get("payroll_run_id")
            links["review_instruction"] = (
                "Conflicting repayment source, method, or payroll-run linkage. "
                "Reconcile the actual receipt and payroll deduction before posting."
            )
        elif payroll_deduction:
            links["settlement_source"] = "payroll_deduction_non_cash"
            links["payroll_run_id"] = repayment.get("payroll_run_id")
        elif not documented_receipt:
            links["requires_manual_payment_method_verification"] = True
            links["repayment_source"] = repayment.get("source")
            links["review_instruction"] = (
                "Verify whether the repayment was payroll-deducted or received "
                "in cash/bank/GCash before posting a financial movement."
            )

    if (
        event_type in {"payroll.run.approved", "payroll.run.paid"}
        and str(run.get("revision_treatment") or "").strip().lower() == "adjust_paid"
    ):
        # An adjustment revision mirrors the full original payroll but is
        # settled as a difference-only correction. Reporting its full net pay
        # as a second payable/cash disbursement would double count wages. The
        # receiver cannot infer the adjustment paid amount from this snapshot,
        # so keep it reviewable without authorizing a cash or payable posting.
        full_net_pay = _first_positive(totals.get("net_pay"), run.get("net_pay"))
        financial_effect = "reference_only"
        amount = 0.0
        links = {
            "category": "Payroll",
            "subcategory": "Paid Adjustment Revision",
            "revision_run_id": run.get("id"),
            "revision_of_run_id": run.get("revision_of_run_id"),
            "revision_treatment": "adjust_paid",
            "reported_full_net_pay": full_net_pay,
            "requires_manual_reconciliation": True,
            "review_instruction": (
                "Difference-only paid adjustment: reconcile net changes "
                "against the already paid original. Do not post full net pay again."
            ),
        }

    return {
        "source_app": "staff",
        "source_event_id": external_id,
        "source_entity_type": source_type,
        "source_entity_id": source_id,
        "source_revision": revision,
        "financial_effect": financial_effect,
        "amount": amount,
        "currency": str(body.get("currency") or "PHP").upper(),
        "proposed_account_id": proposed_account_id,
        "proposed_journal": proposed_journal,
        "proposed_links": links,
        "payload": envelope,
        "idempotency_key": f"{external_source}:{external_id}:{revision}",
        "correlation_id": correlation_id,
    }


def _join_url(base: str, endpoint: str) -> str:
    return f"{base.rstrip('/')}/{endpoint.lstrip('/')}"


def _post(url: str, body: str, token: str, timeout: int) -> tuple[int, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["X-Integration-Api-Key"] = token
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read().decode("utf-8", errors="replace")


def _backoff_seconds(attempt: int) -> int:
    return min(3600, 15 * (2 ** max(0, attempt - 1)))


def claim_events(conn: sqlite3.Connection, *, limit: int = 25, worker_id: str | None = None) -> list[dict[str, Any]]:
    ensure_integration_schema(conn)
    worker = worker_id or f"{socket.gethostname()}:{os.getpid()}"
    now = now_iso()
    conn.execute("BEGIN IMMEDIATE")
    rows = fetchall(
        conn,
        """
        SELECT * FROM integration_outbox
        WHERE status IN ('Pending','Retry')
          AND (next_attempt_at IS NULL OR next_attempt_at<=?)
        ORDER BY id
        LIMIT ?
        """,
        (now, max(1, int(limit))),
    )
    for row in rows:
        conn.execute(
            "UPDATE integration_outbox SET status='Processing',locked_at=?,locked_by=?,updated_at=? WHERE id=? AND status IN ('Pending','Retry')",
            (now, worker, now, row["id"]),
        )
    conn.commit()
    return fetchall(
        conn,
        f"SELECT * FROM integration_outbox WHERE id IN ({','.join('?' for _ in rows)}) AND locked_by=? ORDER BY id" if rows else "SELECT * FROM integration_outbox WHERE 0",
        (*[row["id"] for row in rows], worker) if rows else (),
    )


def process_claimed_event(conn: sqlite3.Connection, row: dict[str, Any], *, timeout: int = 20) -> dict[str, Any]:
    event_id = int(row["id"])
    attempt = int(row.get("attempt_count") or 0) + 1
    max_attempts = int(row.get("max_attempts") or 8)
    destination = str(row["destination"])
    event_type = str(row["event_type"])
    base_url, token = destination_config(destination)
    now = now_iso()
    if not base_url:
        error = f"{destination} destination is not configured"
        conn.execute(
            "UPDATE integration_outbox SET status='Retry',attempt_count=?,last_attempt_at=?,last_error=?,locked_at=NULL,locked_by=NULL,next_attempt_at=?,updated_at=? WHERE id=?",
            (attempt, now, error, utc_storage_iso(utc_now() + timedelta(hours=1)), now, event_id),
        )
        conn.commit()
        return {"id": event_id, "status": "Retry", "error": error}
    try:
        url = _join_url(base_url, endpoint_for(destination, event_type))
        envelope = json.loads(str(row["payload_json"]))
        outbound = canonical_accounting_payload(event_type, envelope) if destination == "accounting" else envelope
        status_code, response_body = _post(
            url,
            json.dumps(outbound, ensure_ascii=False, sort_keys=True, default=str),
            token,
            timeout,
        )
        # A generic HTTP 409 is a conflict, not proof that the receiver
        # applied this exact event. Only explicit duplicate acknowledgments
        # may be treated as delivered; other conflicts need human review.
        try:
            parsed = json.loads(response_body) if response_body else {}
        except json.JSONDecodeError:
            parsed = {}
        acknowledged_duplicate = (
            isinstance(parsed, dict)
            and str(parsed.get("status") or "").strip().lower() in {"already_applied", "already applied"}
        )
        if 200 <= status_code < 300 or (
            status_code == 409 and acknowledged_duplicate
        ):
            conn.execute(
                "UPDATE integration_outbox SET status='Completed',attempt_count=?,last_attempt_at=?,last_error=NULL,response_json=?,completed_at=?,locked_at=NULL,locked_by=NULL,updated_at=? WHERE id=?",
                (attempt, now, response_body, now, now, event_id),
            )
            conn.commit()
            return {"id": event_id, "status": "Completed", "http_status": status_code, "url": url}
        retryable = status_code >= 500 or status_code in {408, 425, 429}
        error = f"HTTP {status_code}: {response_body[:1000]}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
        retryable = True
        error = str(exc)
        status_code = None
    dead = (not retryable) or attempt >= max_attempts
    next_status = STATUS_DEAD_LETTER if dead else STATUS_RETRY
    next_at = None if dead else utc_storage_iso(utc_now() + timedelta(seconds=_backoff_seconds(attempt)))
    conn.execute(
        "UPDATE integration_outbox SET status=?,attempt_count=?,last_attempt_at=?,last_error=?,next_attempt_at=?,dead_letter_at=?,locked_at=NULL,locked_by=NULL,updated_at=? WHERE id=?",
        (next_status, attempt, now, error, next_at, now if dead else None, now, event_id),
    )
    conn.commit()
    return {"id": event_id, "status": next_status, "http_status": status_code, "error": error}


def process_due_events(conn: sqlite3.Connection, *, limit: int = 25, worker_id: str | None = None) -> dict[str, Any]:
    # Claim only the next event just before delivery. Claiming an entire batch
    # up front leaves every unattempted row in Processing if the process dies
    # during a slow HTTP request or deployment restart. We deliberately do
    # not auto-replay a claimed event after an unknown delivery outcome:
    # downstream financial effects require explicit evidence and review.
    results: list[dict[str, Any]] = []
    for _ in range(max(1, int(limit))):
        rows = claim_events(conn, limit=1, worker_id=worker_id)
        if not rows:
            break
        results.append(process_claimed_event(conn, rows[0]))
    return {
        "claimed": len(results),
        "completed": sum(result["status"] == STATUS_COMPLETED for result in results),
        "failed": sum(result["status"] == STATUS_RETRY for result in results),
        "dead_letter": sum(result["status"] == STATUS_DEAD_LETTER for result in results),
        "results": results,
    }
