from __future__ import annotations

from typing import Any

from api.active_money_boundary_closure import install_active_money_boundary_closure
from api.payroll_advance_allocations import ALLOCATION_MODES, allocation_total, read_allocations
from core.db import fetchall
from core.money import money


def _rows_by_employee(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        employee_id = int(row.get("employee_id") or 0)
        grouped.setdefault(employee_id, []).append(row)
    return grouped


def _recompute_summary(result: dict[str, Any]) -> dict[str, Any]:
    rows = list(result.get("rows") or [])
    result["expected_total"] = money(
        sum(float(row.get("expected") or 0) for row in rows)
    )
    result["applied_total"] = money(
        sum(float(row.get("applied") or 0) for row in rows)
    )
    issue_statuses = {"PARTIAL", "OVER", "NOT APPLIED", "UNALLOCATED"}
    result["issue_count"] = sum(
        1 for row in rows if str(row.get("status") or "") in issue_statuses
    )
    result["status"] = "OK" if result["issue_count"] == 0 else "Needs Review"
    return result


def _mark_employee_mismatch(
    employee_rows: list[dict[str, Any]],
    *,
    expected_total: float,
    applied_total: float,
) -> None:
    delta = money(applied_total - expected_total)
    if abs(delta) < 0.005:
        return
    candidates = [
        row
        for row in employee_rows
        if "manual" not in str(row.get("repayment_method") or "").lower()
    ]
    if not candidates:
        return
    target = next(
        (row for row in candidates if float(row.get("applied") or 0) > 0),
        candidates[0],
    )
    target["status"] = "OVER" if delta > 0 else "PARTIAL"


def _issue_row(
    employee_id: int, name: str, expected: float, reason: str,
) -> dict[str, Any]:
    """A missing or invalid allocation still needs a visible run-level issue."""
    return {
        "employee_id": employee_id, "name": name, "cash_advance_id": None,
        "expected": expected, "applied": 0.0, "status": "UNALLOCATED",
        "reason": reason,
    }


def normalize_cash_advance_run_check(
    conn: Any,
    run_id: int,
    result: dict[str, Any],
) -> dict[str, Any]:
    """Project exact saved manual plans, FIFO automatic plans, or paid receipts.

    Invalid manual plans are never replaced with an automatic allocation.
    No draft, balance, repayment or payroll record is written here.
    """
    rows = list(result.get("rows") or [])
    result["rows"] = rows
    payroll_items = fetchall(
        conn,
        """
        SELECT pi.employee_id, COALESCE(pi.cash_advance_deduction,0) AS deduction,
               e.full_name AS name
        FROM payroll_items pi LEFT JOIN employees e ON e.id=pi.employee_id
        WHERE pi.payroll_run_id=?
        """,
        (run_id,),
    )
    deduction_by_employee = {
        int(row.get("employee_id") or 0): money(row.get("deduction") or 0)
        for row in payroll_items
    }
    names = {
        int(row.get("employee_id") or 0): row.get("name") or f"Employee {row['employee_id']}"
        for row in payroll_items
    }
    grouped = _rows_by_employee(rows)

    if str(result.get("source") or "") == "posted_repayments":
        for employee_id in sorted(grouped.keys() | deduction_by_employee.keys()):
            employee_rows = grouped.get(employee_id, [])
            deduction = deduction_by_employee.get(employee_id, 0.0)
            for row in employee_rows:
                # Current advance settings cannot erase an actual historical receipt.
                applied = money(row.get("applied") or 0)
                row["expected"] = applied
                row["status"] = (
                    "APPLIED" if applied > 0 else
                    "MANUAL REPAYMENT" if "manual" in str(row.get("repayment_method") or "").lower()
                    else "NOT SELECTED"
                )
            posted_total = money(sum(float(row.get("applied") or 0) for row in employee_rows))
            if deduction != posted_total:
                if any("manual" not in str(row.get("repayment_method") or "").lower() for row in employee_rows):
                    _mark_employee_mismatch(employee_rows, expected_total=deduction, applied_total=posted_total)
                else:
                    rows.append(_issue_row(employee_id, names.get(employee_id, f"Employee {employee_id}"),
                                           deduction, "Posted repayments do not match the payroll deduction."))
        return _recompute_summary(result)

    adjustments = {
        int(row["employee_id"]): row
        for row in fetchall(conn, "SELECT * FROM payroll_item_adjustments WHERE payroll_run_id=?", (run_id,))
    }
    for employee_id in sorted(grouped.keys() | deduction_by_employee.keys()):
        employee_rows = grouped.get(employee_id, [])
        deduction = deduction_by_employee.get(employee_id, 0.0)
        name = names.get(employee_id, f"Employee {employee_id}")
        adjustment = adjustments.get(employee_id) or {}
        mode = str(adjustment.get("cash_advance_allocation_mode") or "automatic")

        available_rows: dict[int, dict[str, Any]] = {}
        duplicates: set[int] = set()
        for row in employee_rows:
            advance_id = int(row["cash_advance_id"])
            before = money(max(0, float(row.get("balance_before_run") or 0)))
            row.update(expected=0.0, applied=0.0, balance_after_run=before,
                       status="NOT SELECTED")
            method = str(row.get("repayment_method") or "Payroll deduction").lower()
            if "manual" in method:
                row["status"] = "MANUAL REPAYMENT"
            if "payroll" not in method or not row.get("eligible", True) or before <= 0:
                continue
            if advance_id in available_rows:
                duplicates.add(advance_id)
            available_rows[advance_id] = row

        if mode not in ALLOCATION_MODES:
            rows.append(_issue_row(employee_id, name, deduction, "Saved cash-advance allocation mode is invalid."))
            continue
        if mode == "manual":
            try:
                plan = read_allocations(adjustment)
                if allocation_total(plan) != deduction:
                    raise ValueError("Saved specific advance allocations do not match the payroll deduction.")
                for allocation in plan:
                    advance_id = allocation["cash_advance_id"]
                    amount = money(allocation["amount"])
                    row = available_rows.get(advance_id)
                    if row is None or advance_id in duplicates:
                        raise ValueError(f"Selected advance #{advance_id} is no longer eligible or has ambiguous evidence.")
                    if amount > money(row.get("balance_before_run") or 0):
                        raise ValueError(f"Selected advance #{advance_id} has insufficient available balance.")
                    if row.get("repayment_id") and amount != money(row.get("posted_repayment") or 0):
                        raise ValueError(f"Selected advance #{advance_id} has a conflicting active repayment.")
            except (ValueError, ArithmeticError, TypeError) as exc:
                rows.append(_issue_row(employee_id, name, deduction, str(exc)))
                continue
            # Validate the entire plan first: no partial or guessed allocation.
            for allocation in plan:
                row = available_rows[allocation["cash_advance_id"]]
                amount = money(allocation["amount"])
                row.update(expected=amount, applied=amount,
                           balance_after_run=money(row["balance_before_run"] - amount), status="APPLIED")
            continue

        remaining = deduction
        # Per-cutoff amounts are suggestions, not caps on a saved automatic deduction.
        for row in available_rows.values():
            if row["cash_advance_id"] in duplicates:
                continue
            amount = money(min(max(0, remaining), row["balance_before_run"]))
            row.update(expected=amount, applied=amount,
                       balance_after_run=money(row["balance_before_run"] - amount),
                       status="APPLIED" if amount > 0 else "NOT SELECTED")
            remaining = money(remaining - amount)
        if remaining > 0:
            rows.append(_issue_row(employee_id, name, remaining, "Deduction exceeds eligible advance balances."))

    return _recompute_summary(result)


def install_aggregate_cash_advance_review(payroll_review_module: Any) -> None:
    install_active_money_boundary_closure()
    current = payroll_review_module._cash_advance_run_check
    if getattr(current, "_aggregate_cash_review", False):
        return

    def wrapped(
        conn: Any,
        run_id: int,
        period_start: str,
        period_end: str,
    ) -> dict[str, Any]:
        result = current(conn, run_id, period_start, period_end)
        return normalize_cash_advance_run_check(conn, run_id, result)

    wrapped._aggregate_cash_review = True  # type: ignore[attr-defined]
    payroll_review_module._cash_advance_run_check = wrapped
