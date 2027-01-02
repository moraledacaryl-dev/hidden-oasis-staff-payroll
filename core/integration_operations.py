from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

from core.active_employee_status import is_active_employee_status
from core.db import fetchall, fetchone, now_iso
from core.integration_accounting import EXTERNAL_SOURCE, SCHEMA_VERSION, enqueue_payload
from core.quality import build_payroll_preflight_checks, summarize_checks

OPERATIONS_APP = "operations-command-center"


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _event(event_type: str, external_id: str, source_record_type: str, source_record_id: int | str | None, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "external_source": EXTERNAL_SOURCE,
        "external_id": external_id,
        "event_type": event_type,
        "source_record_type": source_record_type,
        "source_record_id": source_record_id,
        "generated_at": now_iso(),
        "schema_version": SCHEMA_VERSION,
        "payload": payload,
    }


def build_operations_snapshot_payload(conn) -> dict[str, Any]:
    """One safe cross-app dashboard payload for Operations.

    This intentionally exports statuses/counts and linked identifiers only. It does
    not expose salary/rates, government IDs, payroll line amounts per employee, or
    private HR notes.
    """
    # Count the complete queues in one read, without loading private detail.
    exceptions = fetchone(
        conn,
        """
        SELECT COUNT(CASE WHEN COALESCE(tl.attendance_status,'Pending') IN
                                   ('Pending','Disputed','Needs Manager','Needs Review')
                            OR COALESCE(tl.ot_status,'') IN ('Pending','Review')
                          THEN 1 END) AS attendance_exceptions,
               COUNT(CASE WHEN COALESCE(tl.ot_status,'Pending') IN ('Pending','Review')
                           AND COALESCE(tl.detected_ot_hours,0) > 0
                          THEN 1 END) AS ot_pending,
               (SELECT COUNT(*)
                FROM leave_requests lr
                JOIN employees le ON le.id=lr.employee_id
                JOIN leave_types lt ON lt.id=lr.leave_type_id
                WHERE lr.status IN ('Pending','Review')) AS leave_pending
        FROM time_logs tl
        JOIN employees e ON e.id=tl.employee_id
        """,
    )
    # These are totals, not preview lists. Count at the source so queue
    # size cannot be silently capped by an unrelated pagination limit,
    # and no names, advance amounts or private memo subjects are loaded.
    queue_counts = fetchone(
        conn,
        """
        SELECT
            (SELECT COUNT(*) FROM cash_advances ca
             JOIN employees e ON e.id=ca.employee_id
             WHERE ca.status IN ('Requested','Pending','Approved')) AS cash_advance_pending,
            (SELECT COUNT(*) FROM payroll_runs
             WHERE status IN ('Draft','For Owner Review','Reviewed','Approved')) AS payroll_ready,
            (SELECT COUNT(*) FROM payroll_runs
             WHERE status IN ('Draft','For Owner Review','Reviewed','Approved')
               AND COALESCE(validation_summary,'') NOT IN ('','{}','[]','OK','Passed')) AS payroll_warnings,
            (SELECT COUNT(*) FROM employees
             WHERE status IN ('Active','Probationary','Regular')) AS annual_due,
            (SELECT COUNT(*) FROM memos
             WHERE status NOT IN ('Acknowledged','Closed','Archived')) AS memo_pending
        """,
    )
    business_date = datetime.now(ZoneInfo("Asia/Manila")).date().isoformat()
    counts = {
        "staff_on_duty_today": fetchone(
            conn,
            """
            SELECT COUNT(DISTINCT employee_id) AS c
            FROM time_logs
            WHERE date(work_date)=date(?) AND COALESCE(is_absent,0)=0
              AND COALESCE(attendance_status,'')!='Rejected'
              AND (NULLIF(TRIM(COALESCE(actual_in,'')),'') IS NOT NULL
                   OR NULLIF(TRIM(COALESCE(actual_out,'')),'') IS NOT NULL)
            """,
            (business_date,),
        )["c"],
        "attendance_exceptions": exceptions["attendance_exceptions"],
        "ot_pending": exceptions["ot_pending"],
        "leave_pending": exceptions["leave_pending"],
        "cash_advance_pending": queue_counts["cash_advance_pending"],
        "payroll_qa_warnings": queue_counts["payroll_warnings"],
        "payroll_ready_for_owner_review": queue_counts["payroll_ready"],
        "annual_reviews_due": queue_counts["annual_due"],
        "memo_acknowledgments_pending": queue_counts["memo_pending"],
    }
    payload = {
        "receiver_app": OPERATIONS_APP,
        "privacy_note": "Operations receives status/review context only. Salary/rates, government IDs, detailed payroll, and private HR notes stay in Staff/Payroll.",
        "counts": counts,
        "suggested_operations_actions": [
            "Create Review cards for attendance/OT/leave/cash advance items.",
            "Create Tasks only when a manager chooses to act.",
            "Route final decisions back to Staff/Payroll using the source record IDs; Operations must not compute payroll.",
        ],
    }
    return _event("staff.operations.snapshot", f"ops-snapshot:{business_date}", "Operations Snapshot", business_date, payload)


def build_payroll_ready_payload(conn, run_id: int) -> dict[str, Any]:
    run = fetchone(conn, "SELECT * FROM payroll_runs WHERE id=?", (run_id,))
    if not run:
        raise ValueError(f"Payroll run {run_id} not found")
    checks = build_payroll_preflight_checks(conn, run["period_start"], run["period_end"])
    payload = {
        "receiver_app": OPERATIONS_APP,
        "run": {
            "id": run["id"],
            "period_start": run["period_start"],
            "period_end": run["period_end"],
            "run_label": run["run_label"],
            "status": run["status"],
            "payout_date": run.get("payout_date"),
            "validation_summary": run.get("validation_summary"),
        },
        "qa": summarize_checks(checks),
        "receiver_instruction": "Show in Operations Review/Home as a management card. Final payroll approval still happens in Staff/Payroll.",
    }
    event = _event("payroll.ready_for_owner_review", f"ops-payroll-ready:{run_id}:{run.get('status')}", "Payroll Run", run_id, payload)
    event.update(payload)
    return event


def build_employee_status_payload(conn, employee_id: int) -> dict[str, Any]:
    emp = fetchone(
        conn,
        """
        SELECT id, employee_code, full_name, department, position, employment_type, status
        FROM employees WHERE id=?
        """,
        (employee_id,),
    )
    if not emp:
        raise ValueError(f"Employee {employee_id} not found")
    payload = {
        "receiver_app": OPERATIONS_APP,
        "employee": {
            "employee_code": emp.get("employee_code"),
            "display_name": emp.get("full_name"),
            "department": emp.get("department"),
            "position": emp.get("position"),
            "role": emp.get("employment_type"),
            "active": is_active_employee_status(emp.get("status")),
            "primary_department": emp.get("department"),
            "source_staff_id": emp.get("id"),
        },
        "privacy_note": "Operational identity only. No rates, payroll, government IDs, or private HR notes.",
    }
    event = _event("employee.status.changed", f"ops-employee-status:{employee_id}:{emp.get('status')}", "Employee", employee_id, payload)
    event.update(payload)
    return event


def enqueue_operations_snapshot(conn) -> int:
    payload = build_operations_snapshot_payload(conn)
    return enqueue_payload(conn, payload["event_type"], payload["external_id"], "Operations Snapshot", None, payload)


def enqueue_payroll_ready_for_operations(conn, run_id: int) -> int:
    payload = build_payroll_ready_payload(conn, run_id)
    return enqueue_payload(conn, payload["event_type"], payload["external_id"], "Payroll Run", run_id, payload)


def enqueue_employee_status_for_operations(conn, employee_id: int) -> int:
    payload = build_employee_status_payload(conn, employee_id)
    return enqueue_payload(conn, payload["event_type"], payload["external_id"], "Employee", employee_id, payload)
