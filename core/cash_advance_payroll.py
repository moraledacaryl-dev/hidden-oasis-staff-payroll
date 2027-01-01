from __future__ import annotations

import sqlite3
from typing import Any

from api.cash_advance_service import calculate_balance, ensure_schema, now_iso, recalculate_balance
from api.payroll_advance_allocations import allocation_total, read_allocations
from core.db import fetchall, fetchone
from core.money import money, money_decimal


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _insert_repayment(conn: sqlite3.Connection, values: dict[str, Any]) -> None:
    columns = _columns(conn, "cash_advance_repayments")
    insert_values = {column: value for column, value in values.items() if column in columns}
    column_list = ", ".join(insert_values)
    placeholders = ", ".join("?" for _ in insert_values)
    conn.execute(
        f"INSERT INTO cash_advance_repayments({column_list}) VALUES({placeholders})",
        list(insert_values.values()),
    )


def apply_payroll_cash_advance_repayments(conn: sqlite3.Connection, run_id: int, actor: str | None = None, reference: str | None = None, *, transactional: bool = False) -> None:
    """Record cash-advance repayments from an authoritative paid payroll run.

    A paid adjustment revision is difference-only. Its payroll items mirror the
    revised full payroll so the system can calculate the net adjustment against
    the original paid run, but those mirrored deductions must not post a second
    cash-advance repayment. The original paid run remains the authoritative
    repayment event for that cutoff.
    """
    if transactional and not conn.in_transaction:
        raise RuntimeError("Payroll payment requires an open SQLite transaction.")
    ensure_schema(conn, commit=not transactional)
    run = fetchone(conn, "SELECT * FROM payroll_runs WHERE id=?", (run_id,))
    if not run:
        return

    if str(run.get("revision_treatment") or "").strip().lower() == "adjust_paid":
        if transactional and fetchone(
            conn, "SELECT id FROM cash_advance_repayments WHERE payroll_run_id=? AND COALESCE(active,1)=1 LIMIT 1",
            (run_id,),
        ):
            raise ValueError("Paid adjustment already has active repayments; reconcile before finalizing.")
        return

    # Match the editor's eligibility window: funds issued by payday may be
    # deducted, even when payday follows the attendance cutoff.
    from datetime import date
    try:
        eligibility_date = max(
            date.fromisoformat(str(run.get("period_end") or "")[:10]),
            date.fromisoformat(str(run.get("payout_date") or "")[:10]),
        ).isoformat()
    except (ValueError, TypeError):
        eligibility_date = str(run.get("period_end") or "")[:10]

    items = fetchall(
        conn,
        "SELECT * FROM payroll_items WHERE payroll_run_id=? AND COALESCE(cash_advance_deduction,0) > 0",
        (run_id,),
    )
    for item in items:
        remaining = money(item.get("cash_advance_deduction") or 0)
        if remaining <= 0:
            continue
        advances = fetchall(
            conn,
            """
            SELECT * FROM cash_advances
            WHERE employee_id=?
              -- Cached zero balances and Fully Paid labels can be left behind
              -- by old draft code; recalculate from actual paid repayments
              -- before choosing an amount.
              AND COALESCE(status,'') NOT IN ('Cancelled','Rejected','Void','Voided')
              AND lower(COALESCE(repayment_method,'Payroll deduction')) LIKE '%payroll%'
              AND date(COALESCE(advance_date, request_date)) <= date(?)
              AND (NULLIF(TRIM(COALESCE(released_at,'')), '') IS NULL OR date(released_at) <= date(?))
            ORDER BY date(COALESCE(advance_date, request_date)), id
            """,
            (item["employee_id"], eligibility_date, eligibility_date),
        )
        adjustment = None
        if "payroll_item_adjustments" in {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='payroll_item_adjustments'"
            )
        }:
            adjustment = fetchone(
                conn,
                "SELECT * FROM payroll_item_adjustments WHERE payroll_run_id=? AND employee_id=?",
                (run_id, item["employee_id"]),
            )
        specific = str((adjustment or {}).get("cash_advance_allocation_mode") or "automatic") == "manual"
        if specific:
            plan = read_allocations(adjustment)
            if allocation_total(plan) != remaining:
                raise ValueError(
                    f"Payroll run #{run_id}: saved specific advance allocations do not match "
                    f"the deduction for employee #{item['employee_id']}. Reopen the Draft to correct it."
                )
            eligible = {int(advance["id"]): advance for advance in advances}
            targets = []
            for allocation in plan:
                advance_id = int(allocation["cash_advance_id"])
                if advance_id not in eligible:
                    raise ValueError(f"Advance #{advance_id} is no longer eligible for this payroll.")
                existing_for_run = fetchone(
                    conn,
                    "SELECT amount,active FROM cash_advance_repayments "
                    "WHERE cash_advance_id=? AND payroll_run_id=? ORDER BY id DESC LIMIT 1",
                    (advance_id, run_id),
                )
                if existing_for_run and int(existing_for_run.get("active") if existing_for_run.get("active") is not None else 1) == 1:
                    if money(existing_for_run.get("amount") or 0) != money(allocation["amount"]):
                        raise ValueError(f"Advance #{advance_id} already has a different posted repayment for this run.")
                else:
                    balance = money(recalculate_balance(conn, advance_id).get("balance") or 0)
                    if balance < money(allocation["amount"]):
                        raise ValueError(f"Advance #{advance_id} has only ₱{balance:,.2f} left; edit the Draft deduction.")
                targets.append((eligible[advance_id], money(allocation["amount"])))
        else:
            targets = [(advance, None) for advance in advances]

        for advance, assigned_amount in targets:
            if remaining <= 0:
                break
            existing = fetchone(
                conn,
                """
                SELECT *
                FROM cash_advance_repayments
                WHERE cash_advance_id=?
                  AND payroll_run_id=?
                ORDER BY id DESC
                LIMIT 1
                """,
                (advance["id"], run_id),
            )

            if existing and int(
                existing.get("active")
                if existing.get("active") is not None
                else 1
            ) == 1:
                existing_amount = money(existing.get("amount") or 0)
                if assigned_amount is not None and existing_amount != assigned_amount:
                    raise ValueError(
                        f"Advance #{advance['id']} already has a different active repayment for this run."
                    )
                remaining = money(max(0.0, remaining - existing_amount))
                continue

            current = recalculate_balance(
                conn,
                int(advance["id"]),
            )
            balance = money(current.get("balance") or 0)
            if balance <= 0:
                continue

            if assigned_amount is not None and balance < assigned_amount:
                raise ValueError(f"Advance #{advance['id']} no longer has the planned amount available.")
            amount = money(assigned_amount if assigned_amount is not None else min(remaining, balance))
            stamp = now_iso()
            payment_date = run.get("payout_date") or now_iso()[:10]
            method = "Payroll deduction"

            values = {
                "cash_advance_id": advance["id"],
                "employee_id": item["employee_id"],
                "repayment_date": payment_date,
                "payment_date": payment_date,
                "amount": amount,
                "source": "Payroll",
                "payment_method": method,
                "method": method,
                "payroll_run_id": run_id,
                "payroll_item_id": item.get("id"),
                "reference": reference or f"Payroll run {run_id}",
                "notes": (
                    f"Specifically allocated from payroll run {run_id}"
                    if assigned_amount is not None else f"Auto-applied from payroll run {run_id}"
                ),
                "active": 1,
                "created_by": actor,
                "created_at": stamp,
                "updated_by": actor,
                "updated_at": stamp,
            }

            if existing:
                repayment_columns = _columns(
                    conn,
                    "cash_advance_repayments",
                )

                update_values = {
                    key: value
                    for key, value in values.items()
                    if key in repayment_columns
                    and key not in {
                        "cash_advance_id",
                        "payroll_run_id",
                        "created_at",
                        "created_by",
                    }
                }

                for field in (
                    "reversed_by",
                    "reversed_at",
                    "reversal_reason",
                ):
                    if field in repayment_columns:
                        update_values[field] = None

                assignments = ", ".join(
                    f"{column}=?"
                    for column in update_values
                )

                conn.execute(
                    f"""
                    UPDATE cash_advance_repayments
                    SET {assignments}
                    WHERE id=?
                    """,
                    [
                        *update_values.values(),
                        existing["id"],
                    ],
                )
            else:
                _insert_repayment(conn, values)

            recalculate_balance(
                conn,
                int(advance["id"]),
            )
            remaining = money(remaining - amount)


    if transactional:
        _assert_exact_payroll_repayments(conn, run_id, eligibility_date)


def _assert_exact_payroll_repayments(conn, run_id: int, eligibility_date: str) -> None:
    """Verify every centavo before changing Approved to Paid.

    Existing draft-era rows are not proof of a settled payment. A mismatch
    must leave the whole Approved run untouched for explicit correction.
    """
    records = fetchall(conn, """
        SELECT id, employee_id, cash_advance_deduction
        FROM payroll_items WHERE payroll_run_id=?
    """, (run_id,))
    expected = {int(item["id"]): (int(item["employee_id"]),
                money_decimal(item.get("cash_advance_deduction") or 0)) for item in records}
    actual = {item_id: money_decimal(0) for item_id in expected}
    rows = fetchall(conn, """
        SELECT r.*, ca.employee_id AS advance_employee_id,
               ca.repayment_method, ca.status AS advance_status,
               date(COALESCE(ca.advance_date,ca.request_date)) AS advance_on,
               ca.released_at, date(ca.released_at) AS released_on
        FROM cash_advance_repayments r
        LEFT JOIN cash_advances ca ON ca.id=r.cash_advance_id
        WHERE r.payroll_run_id=? AND COALESCE(r.active,1)=1
    """, (run_id,))
    for row in rows:
        item_id = row.get("payroll_item_id")
        amount = money_decimal(row.get("amount") or 0)
        item = expected.get(item_id)
        if (
            item is None or not amount.is_finite() or amount <= 0
            or row.get("source") != "Payroll"
            or str(row.get("payment_method") or "").strip().lower() != "payroll deduction"
            or row.get("employee_id") != item[0] or row.get("advance_employee_id") != item[0]
            or row.get("advance_status") in {"Cancelled", "Rejected", "Void", "Voided"}
            or "payroll" not in str(row.get("repayment_method") or "Payroll deduction").lower()
            or not row.get("advance_on") or row["advance_on"] > eligibility_date
            or (str(row.get("released_at") or "").strip()
                and (not row.get("released_on") or row["released_on"] > eligibility_date))
        ):
            raise ValueError("Existing payroll repayment evidence is inconsistent; review the approved run.")
        # The current run is still Approved, so its own staged repayments
        # are excluded from this authoritative balance.
        balance = money_decimal(calculate_balance(conn, int(row["cash_advance_id"]))["balance"])
        if amount > balance:
            raise ValueError("Cash advance balance changed after approval; reopen the draft to correct the deduction.")
        actual[item_id] += amount

    for item_id, (employee_id, deduction) in expected.items():
        if not deduction.is_finite() or deduction < 0 or actual[item_id] != deduction:
            raise ValueError(
                f"Cash advance deduction for employee #{employee_id} does not match current eligible "
                "repayments. Reopen the draft to correct the deduction before marking paid."
            )


def reverse_payroll_cash_advance_repayments(conn: sqlite3.Connection, run_id: int, actor: str | None = None, reason: str | None = None) -> None:
    ensure_schema(conn)
    stamp = now_iso()
    rows = fetchall(conn, "SELECT * FROM cash_advance_repayments WHERE payroll_run_id=? AND COALESCE(active,1)=1", (run_id,))
    for row in rows:
        conn.execute(
            """
            UPDATE cash_advance_repayments
            SET active=0, reversed_by=?, reversed_at=?, reversal_reason=?, updated_by=?, updated_at=?
            WHERE id=?
            """,
            (actor, stamp, reason or f"Payroll run {run_id} reopened/reversed", actor, stamp, row["id"]),
        )
        recalculate_balance(conn, int(row["cash_advance_id"]))
