from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from api.my_payroll import my_payroll
from core.db import get_conn, init_db, now_iso


class Group14EmployeePayrollIsolationTests(unittest.TestCase):
    """Exercise the real Staff payroll SQL against two unrelated employees."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "staff-test.sqlite"
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_ENV": "test",
            "STAFF_PAYROLL_DB_PATH": str(self.path),
            "STAFF_PAYROLL_API_KEY": "",
        }):
            with get_conn(self.path) as conn:
                init_db(conn)
                stamp = now_iso()
                self.employee_ids = []
                for code, name in [("G14-A", "Staff Example A"), ("G14-B", "Staff Example B")]:
                    self.employee_ids.append(int(conn.execute(
                        """INSERT INTO employees(employee_code,full_name,department,position,status,created_at,updated_at)
                           VALUES(?,?,'Front Desk','Receptionist','Active',?,?)""",
                        (code, name, stamp, stamp),
                    ).lastrowid))
                self.user_ids = []
                for i, employee_id in enumerate(self.employee_ids):
                    self.user_ids.append(int(conn.execute(
                        """INSERT INTO app_users(display_name,role,active,must_change_password,session_version,employee_id,created_at)
                           VALUES(?, 'Staff', 1, 0, 1, ?, ?)""",
                        (f"Staff Account {i}", employee_id, stamp),
                    ).lastrowid))
                self.inactive_user_id = int(conn.execute(
                    """INSERT INTO app_users(display_name,role,active,must_change_password,session_version,employee_id,created_at)
                       VALUES('Inactive Staff Account','Staff',0,0,1,?,?)""",
                    (self.employee_ids[0], stamp),
                ).lastrowid)
                self.unlinked_user_id = int(conn.execute(
                    """INSERT INTO app_users(display_name,role,active,must_change_password,session_version,created_at)
                       VALUES('Unlinked Staff Account','Staff',1,0,1,?)""",
                    (stamp,),
                ).lastrowid)
                run_id = int(conn.execute(
                    """INSERT INTO payroll_runs(period_start,period_end,payout_date,run_label,status,created_at)
                       VALUES('2026-10-01','2026-10-14','2026-10-15','Group 14 test','Paid',?)""",
                    (stamp,),
                ).lastrowid)
                for employee_id, net in zip(self.employee_ids, (1123.50, 1987.75)):
                    conn.execute(
                        """INSERT INTO payroll_items(payroll_run_id,employee_id,gross_pay,total_deductions,net_pay,created_at)
                           VALUES(?,?,?,100,?,?)""",
                        (run_id, employee_id, net + 100, net, stamp),
                    )
                conn.commit()

    def payroll(self, user_id: int, *, forged_employee_id: int | None = None):
        user = {"id": user_id, "role_key": "staff", "session_version": 1}
        if forged_employee_id is not None:
            user["employee_id"] = forged_employee_id
        with patch.dict(os.environ, {"STAFF_PAYROLL_ENV": "test", "STAFF_PAYROLL_API_KEY": ""}):
            with patch("api.my_payroll.DB_PATH", self.path):
                return my_payroll(user=user, x_api_key=None)

    def test_each_account_receives_only_its_own_payroll_item(self) -> None:
        for index, user_id in enumerate(self.user_ids):
            other = self.employee_ids[1 - index]
            result = self.payroll(user_id, forged_employee_id=other)
            self.assertTrue(result["ok"])
            self.assertEqual(result["employee"]["id"], self.employee_ids[index])
            self.assertEqual(len(result["items"]), 1)
            self.assertEqual(result["items"][0]["employee_id"], self.employee_ids[index])
            self.assertNotEqual(result["items"][0]["employee_id"], other)

    def test_inactive_and_unlinked_accounts_are_denied(self) -> None:
        for user_id in (self.inactive_user_id, self.unlinked_user_id):
            with self.assertRaises(HTTPException) as denied:
                self.payroll(user_id, forged_employee_id=self.employee_ids[0])
            self.assertEqual(denied.exception.status_code, 403)

    def test_separated_employees_cannot_read_payroll_or_staff_self_service(self) -> None:
        from api.staff_self_service import employee_for_user
        for separation in ("Inactive", "Terminated", "Resigned", "Separated", "  resigned  "):
            with self.subTest(status=separation):
                with get_conn(self.path) as conn:
                    conn.execute("UPDATE employees SET status=? WHERE id=?", (separation, self.employee_ids[0]))
                    conn.commit()
                with self.assertRaises(HTTPException) as payroll_denied:
                    self.payroll(self.user_ids[0])
                self.assertEqual(payroll_denied.exception.status_code, 403)
                with get_conn(self.path) as conn:
                    with self.assertRaises(HTTPException) as self_service_denied:
                        employee_for_user(conn, {"id": self.user_ids[0], "role_key": "staff", "session_version": 1})
                self.assertEqual(self_service_denied.exception.status_code, 403)

        with get_conn(self.path) as conn:
            conn.execute("UPDATE employees SET status='On Leave' WHERE id=?", (self.employee_ids[0],))
            conn.commit()
        result = self.payroll(self.user_ids[0])
        self.assertEqual(len(result["items"]), 1)

    def test_no_staff_mutation_during_employee_payroll_read(self) -> None:
        before = self.path.read_bytes()
        self.payroll(self.user_ids[0])
        self.assertEqual(self.path.read_bytes(), before)

    def test_owner_relink_revokes_old_session_without_changing_payroll(self) -> None:
        from api.security import session_users_from_payload
        from api.staff_self_service import employee_for_user
        from api.users import LinkUserEmployeeRequest, set_user_employee

        uid = self.user_ids[0]
        with get_conn(self.path) as conn:
            conn.execute("UPDATE app_users SET employee_id=NULL WHERE id=?", (self.inactive_user_id,))
            conn.commit()
            prior_payroll = [tuple(r) for r in conn.execute("SELECT * FROM payroll_items ORDER BY id")]
        with patch("api.users.DB_PATH", self.path), patch("api.users.require_owner", return_value={"id": 999, "display_name": "Synthetic Owner"}):
            # A no-op link does not revoke active sessions.
            set_user_employee(uid, LinkUserEmployeeRequest(employee_id=self.employee_ids[0]), None, None)
            with get_conn(self.path) as conn:
                session_users_from_payload(conn, {"sub": uid, "sv": 1})
            # Unlink then link a different employee without changing pay or time logs.
            set_user_employee(uid, LinkUserEmployeeRequest(employee_id=None), None, None)
            with get_conn(self.path) as conn:
                with self.assertRaises(HTTPException) as revoked:
                    session_users_from_payload(conn, {"sub": uid, "sv": 1})
                self.assertEqual(revoked.exception.status_code, 401)
                with self.assertRaises(HTTPException) as stale:
                    employee_for_user(conn, {"id": uid, "role_key": "staff", "session_version": 1})
                self.assertEqual(stale.exception.status_code, 401)
            with patch("api.my_payroll.DB_PATH", self.path), patch.dict(os.environ, {"STAFF_PAYROLL_ENV": "test", "STAFF_PAYROLL_API_KEY": ""}):
                with self.assertRaises(HTTPException) as stale:
                    my_payroll(user={"id": uid, "role_key": "staff", "session_version": 1}, x_api_key=None)
                self.assertEqual(stale.exception.status_code, 401)
            set_user_employee(self.user_ids[1], LinkUserEmployeeRequest(employee_id=None), None, None)
            set_user_employee(uid, LinkUserEmployeeRequest(employee_id=self.employee_ids[1]), None, None)
        with get_conn(self.path) as conn:
            account, _ = session_users_from_payload(conn, {"sub": uid, "sv": 3})
            self.assertEqual(account["employee_id"], self.employee_ids[1])
            self.assertEqual(prior_payroll, [tuple(r) for r in conn.execute("SELECT * FROM payroll_items ORDER BY id")])
        with patch("api.my_payroll.DB_PATH", self.path), patch.dict(os.environ, {"STAFF_PAYROLL_ENV": "test", "STAFF_PAYROLL_API_KEY": ""}):
            result = my_payroll(user={"id": uid, "role_key": "staff", "session_version": 3}, x_api_key=None)
        self.assertEqual(result["items"][0]["employee_id"], self.employee_ids[1])


if __name__ == "__main__":
    unittest.main()
