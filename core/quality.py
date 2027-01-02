from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any
import sqlite3

from .db import fetchall, fetchone
from .schedule_source import table_exists, trusted_scheduled_workdays


CLEARED_ATTENDANCE_STATUSES = {"approved", "reviewed", "on-time", "on time"}


def _date_str(v: Any) -> str:
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def canonical_attendance_review_items(
    conn: sqlite3.Connection,
    period_start: str,
    period_end: str,
) -> list[dict[str, Any]]:
    """Return the exact attendance rows that may block payroll approval.

    This is the single source of truth for both:
    - the visible Cutoff Review Queue; and
    - payroll preflight approval blockers.

    Shift-linked logs are canonical per scheduled shift. Legacy/unlinked logs
    remain canonical per employee/date and are never silently hidden merely
    because they have no scheduled_shift_id.
    """
    scheduled_rows = trusted_scheduled_workdays(
        conn,
        period_start,
        period_end,
    )

    # Explicit rest days take precedence over imported empty time-log placeholders.
    # Only the attendance display/preflight is filtered here; nothing is deleted.
    rest_day_keys: set[tuple[int, str]] = set()
    if table_exists(conn, "schedule_day_markers"):
        rest_day_keys = {
            (int(row["employee_id"]), str(row["work_date"])[:10])
            for row in fetchall(
                conn,
                """
                SELECT employee_id, work_date
                FROM schedule_day_markers
                WHERE marker_type='Rest Day' AND active=1
                  AND date(work_date) BETWEEN date(?) AND date(?)
                """,
                (period_start, period_end),
            )
        }

    scheduled_shift_ids = {
        int(row.get("scheduled_shift_id") or 0)
        for row in scheduled_rows
        if int(row.get("scheduled_shift_id") or 0) > 0
    }

    scheduled_day_keys = {
        (
            int(row.get("employee_id") or 0),
            str(row.get("work_date") or "")[:10],
        )
        for row in scheduled_rows
        if row.get("employee_id") and row.get("work_date")
    }

    time_log_columns = {
        str(row.get("name") or "")
        for row in fetchall(
            conn,
            "PRAGMA table_info(time_logs)",
        )
    }
    has_shift_link = "scheduled_shift_id" in time_log_columns

    shift_select = (
        "tl.scheduled_shift_id"
        if has_shift_link
        else "NULL AS scheduled_shift_id"
    )
    shift_order = (
        "COALESCE(tl.scheduled_shift_id, 0)"
        if has_shift_link
        else "CAST(0 AS INTEGER)"
    )

    rows = fetchall(
        conn,
        f"""
        SELECT
            tl.*,
            {shift_select},
            e.employee_code,
            e.full_name,
            e.department,
            e.position
        FROM time_logs tl
        JOIN employees e ON e.id=tl.employee_id
        WHERE date(tl.work_date) BETWEEN date(?) AND date(?)
        ORDER BY
            tl.employee_id,
            date(tl.work_date),
            {shift_order},
            tl.id DESC
        """,
        (period_start, period_end),
    )

    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)

    for row in rows:
        shift_id = int(row.get("scheduled_shift_id") or 0)
        employee_id = int(row.get("employee_id") or 0)
        work_date = str(row.get("work_date") or "")[:10]

        if shift_id > 0:
            key: tuple[Any, ...] = ("shift", shift_id)
        else:
            key = ("legacy-day", employee_id, work_date)

        grouped[key].append(row)

    review_statuses = {
        "needs review",
        "needs correction",
        "rejected",
        "pending",
        "pending review",
        "for review",
    }

    items: list[dict[str, Any]] = []

    for rows_for_key in grouped.values():
        statuses = {
            str(row.get("attendance_status") or "")
            .strip()
            .lower()
            for row in rows_for_key
        }

        # A cleared newer/duplicate record supersedes stale imported
        # Needs Review placeholders for the same canonical shift/day.
        if statuses & CLEARED_ATTENDANCE_STATUSES:
            continue

        canonical = rows_for_key[0]
        status = str(
            canonical.get("attendance_status") or ""
        ).strip().lower()

        if status not in review_statuses:
            continue

        employee_id = int(canonical.get("employee_id") or 0)
        work_date = str(canonical.get("work_date") or "")[:10]
        shift_id = int(canonical.get("scheduled_shift_id") or 0)

        has_schedule = (
            shift_id in scheduled_shift_ids
            if shift_id > 0
            else (employee_id, work_date) in scheduled_day_keys
        )

        # Evaluate the whole canonical group so an older punch or OT request
        # cannot be hidden by a newer empty placeholder.
        has_punch = any(
            str(row.get("actual_in") or "").strip()
            or str(row.get("actual_out") or "").strip()
            for row in rows_for_key
        )
        has_ot = any(
            str(row.get("ot_status") or "").strip().lower() == "pending"
            or float(row.get("approved_ot_hours") or 0) > 0
            or float(row.get("detected_ot_hours") or 0) > 0
            for row in rows_for_key
        )
        has_recorded_absence = any(
            int(row.get("is_absent") or 0) == 1
            or str(row.get("absence_type") or "").strip()
            for row in rows_for_key
        )
        rest_day = (employee_id, work_date) in rest_day_keys
        absence_is_rest_day = (
            str(canonical.get("absence_type") or "").strip().lower() == "rest day"
        )

        # A marked rest day (or an explicit legacy Rest Day classification)
        # with no work/OT is normal, even if an import incorrectly tagged the
        # empty row as absent or attached a "Needs Review" note.
        if (
            not has_schedule
            and not has_punch
            and not has_ot
            and (rest_day or absence_is_rest_day)
        ):
            continue

        # An unscheduled, unpunched generic placeholder is not an exception.
        # Keep explicit absences and correction/dispute records, even if empty.
        has_actual_evidence = bool(
            has_punch
            or has_ot
            or has_recorded_absence
            or (status in {"needs correction", "rejected"} and str(canonical.get("notes") or "").strip())
        )
        if not has_schedule and not has_actual_evidence:
            continue

        item = dict(canonical)
        item["has_schedule"] = has_schedule
        item["has_actual_evidence"] = has_actual_evidence
        items.append(item)

    items.sort(
        key=lambda row: (
            str(row.get("work_date") or ""),
            str(row.get("full_name") or ""),
            int(row.get("scheduled_shift_id") or 0),
            int(row.get("id") or 0),
        )
    )

    return items


def _attendance_review_count(
    conn: sqlite3.Connection,
    period_start: str,
    period_end: str,
) -> int:
    return len(
        canonical_attendance_review_items(
            conn,
            period_start,
            period_end,
        )
    )


def build_payroll_preflight_checks(conn: sqlite3.Connection, period_start: str, period_end: str) -> list[dict[str, Any]]:
    """Return payroll QA checks that should be reviewed before saving/approving payroll."""
    checks: list[dict[str, Any]] = []

    def add(severity: str, category: str, issue: str, count: int | float | None = None, action: str = ""):
        checks.append({
            "severity": severity,
            "category": category,
            "issue": issue,
            "count": count if count is not None else "",
            "recommended_action": action,
        })

    pending_logs = _attendance_review_count(conn, period_start, period_end)
    if pending_logs:
        add("Blocker", "Attendance", "Attendance review items exist inside cutoff.", pending_logs, "Approve the visible Review Queue items before creating/finalizing payroll.")

    pending_ot = fetchone(conn, "SELECT COUNT(*) AS c FROM time_logs WHERE work_date BETWEEN ? AND ? AND ot_status='Pending'", (period_start, period_end))["c"]
    if pending_ot:
        add("Blocker", "Overtime", "Pending OT requests exist inside cutoff.", pending_ot, "Approve/reject OT with reason before final payroll.")

    pending_leaves = fetchone(conn, "SELECT COUNT(*) AS c FROM leave_requests WHERE start_date <= ? AND end_date >= ? AND status='Pending'", (period_end, period_start))["c"]
    if pending_leaves:
        add("Warning", "Leaves", "Pending leave requests overlap the cutoff.", pending_leaves, "Approve/reject or classify before payroll approval.")

    # A log for one shift must not clear the missing-log warning for a
    # second shift on the same employee-day. Legacy day-level logs can
    # establish coverage only when the day's shift is unambiguous.
    scheduled_rows = trusted_scheduled_workdays(conn, period_start, period_end)
    shifts_per_day: dict[tuple[int, str], int] = defaultdict(int)
    for sched in scheduled_rows:
        shifts_per_day[(int(sched["employee_id"]), str(sched["work_date"])[:10])] += 1
    time_log_columns = {str(row["name"]) for row in fetchall(conn, "PRAGMA table_info(time_logs)")}
    has_shift_link = "scheduled_shift_id" in time_log_columns
    shift_select = "scheduled_shift_id" if has_shift_link else "NULL AS scheduled_shift_id"
    logs = fetchall(
        conn,
        f"""
        SELECT employee_id, work_date, {shift_select}
        FROM time_logs
        WHERE date(work_date) BETWEEN date(?) AND date(?)
          AND attendance_status!='Rejected'
        """,
        (period_start, period_end),
    )
    linked_logs = {
        (int(row["employee_id"]), str(row["work_date"])[:10], int(row["scheduled_shift_id"]))
        for row in logs if row.get("scheduled_shift_id")
    }
    unlinked_days = {
        (int(row["employee_id"]), str(row["work_date"])[:10])
        for row in logs if not row.get("scheduled_shift_id")
    }
    missing_logs = 0
    for sched in scheduled_rows:
        employee_id = int(sched["employee_id"])
        work_date = str(sched["work_date"])[:10]
        day = (employee_id, work_date)
        shift_id = int(sched.get("scheduled_shift_id") or 0)
        covered = (employee_id, work_date, shift_id) in linked_logs or (
            shifts_per_day[day] == 1 and day in unlinked_days
        )
        leave = fetchone(
            conn,
            """
            SELECT id FROM leave_requests
            WHERE employee_id=? AND status='Approved'
              AND date(start_date)<=date(?) AND date(end_date)>=date(?)
            LIMIT 1
            """,
            (employee_id, work_date, work_date),
        )
        if not covered and not leave:
            missing_logs += 1
    if missing_logs:
        add("Warning", "Attendance", "Scheduled workdays have shifts with no matching time log and no approved leave.", missing_logs, "Verify or link the missing shift evidence; an unlinked day log cannot cover multiple shifts.")

    missing_out = fetchone(conn, "SELECT COUNT(*) AS c FROM time_logs WHERE work_date BETWEEN ? AND ? AND is_absent=0 AND NULLIF(TRIM(COALESCE(actual_in,'')), '') IS NOT NULL AND NULLIF(TRIM(COALESCE(actual_out,'')), '') IS NULL", (period_start, period_end))["c"]
    if missing_out:
        add("Warning", "Attendance", "Logs with missing time-out exist.", missing_out, "Correct or mark as rejected/verified before final approval.")

    no_rate = fetchone(conn, "SELECT COUNT(*) AS c FROM employees WHERE status NOT IN ('Inactive','Terminated') AND employment_type!='Freelance' AND COALESCE(hourly_rate,0)<=0", ())["c"]
    if no_rate:
        add("Blocker", "Employee Setup", "Active non-freelance employees have no hourly rate.", no_rate, "Set hourly rate before computing actual-hours payroll.")

    benefits_no_base = fetchone(conn, "SELECT COUNT(*) AS c FROM employees WHERE status NOT IN ('Inactive','Terminated') AND (benefits_philhealth=1 OR benefits_pagibig=1) AND COALESCE(declared_monthly_base,0)<=0", ())["c"]
    if benefits_no_base:
        add("Warning", "Benefits", "Employees with PhilHealth/Pag-IBIG enabled have no declared monthly base.", benefits_no_base, "Set declared monthly base or turn off benefits for that employee.")

    ca_not_released = fetchone(conn, "SELECT COUNT(*) AS c FROM cash_advances WHERE outstanding_balance>0 AND status='Approved'", ())["c"]
    if ca_not_released:
        add("Warning", "Cash Advances", "Approved cash advances are still not marked Released.", ca_not_released, "Only released advances should usually be deducted from payroll.")

    duplicate_runs = fetchone(conn, "SELECT COUNT(*) AS c FROM payroll_runs WHERE period_start=? AND period_end=? AND status IN ('For Owner Review','Reviewed','Approved','Paid','Locked')", (period_start, period_end))["c"]
    if duplicate_runs:
        add("Warning", "Payroll Runs", "There are already reviewed/approved/paid/locked payroll runs for this cutoff.", duplicate_runs, "Do not duplicate contributions; use reopen/replace intentionally.")

    sss_rows = fetchone(conn, "SELECT COUNT(*) AS c FROM sss_contribution_table WHERE active=1", ())["c"]
    if not sss_rows:
        add("Blocker", "SSS", "No active SSS table rows.", 0, "Import or seed the SSS contribution table.")
    else:
        max_msc = fetchone(conn, "SELECT MAX(msc) AS m FROM sss_contribution_table WHERE active=1", ())["m"]
        if float(max_msc or 0) < 35000:
            add("Warning", "SSS", "Active SSS table max MSC is below ₱35,000.", max_msc, "Validate against the current official table before live payroll.")

    return checks


def summarize_checks(checks: list[dict[str, Any]]) -> str:
    if not checks:
        return "No blockers or warnings detected."
    blockers = sum(1 for c in checks if c.get("severity") == "Blocker")
    warnings = sum(1 for c in checks if c.get("severity") == "Warning")
    return f"{blockers} blocker(s), {warnings} warning(s). Review QA checks before approval."
