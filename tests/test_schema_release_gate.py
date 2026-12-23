from __future__ import annotations

import contextlib
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.auth import hash_password
from core.db import get_conn, init_db, now_iso, run_schema_migrations
from scripts import schema_release_gate as gate
from scripts.production_preflight import check_schema_and_outbox

ROOT = Path(__file__).resolve().parents[1]
LEGACY_COLUMNS = (
    "display_name", "role", "active", "must_change_password", "password_hash", "session_version", "employee_id"
)


class SchemaReleaseGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "prior-schema.sqlite"
        stamp = now_iso()
        conn = get_conn(self.db)
        try:
            init_db(conn)
            employee = conn.execute(
                "INSERT INTO employees(employee_code,full_name,created_at,updated_at) VALUES('SYN001','Fixture Staff',?,?)",
                (stamp, stamp),
            ).lastrowid
            run = conn.execute(
                "INSERT INTO payroll_runs(period_start,period_end,payout_date,run_label,status,created_at) "
                "VALUES('2026-12-01','2026-12-15','2026-12-16','Fixture','Paid',?)",
                (stamp,),
            ).lastrowid
            conn.execute(
                "INSERT INTO payroll_items(payroll_run_id,employee_id,gross_pay,net_pay,created_at) VALUES(?,?,1550,1500,?)",
                (run, employee, stamp),
            )
            conn.execute(
                "INSERT INTO app_users(display_name,role,active,password_hash,must_change_password,session_version,employee_id,created_at) "
                "VALUES('Fixture Staff','Staff',1,?,1,7,?,?)",
                (hash_password("SyntheticStaffPassword"), employee, stamp),
            )
            conn.execute("ALTER TABLE app_users DROP COLUMN password_change_enforced")
            conn.execute("DELETE FROM schema_migrations WHERE version=8")
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()

    def read(self):
        return contextlib.closing(gate.readonly_connection(self.db))

    def mutate(self, sql: str):
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            conn.execute(sql)
            conn.commit()

    def result(self, *, pending=False, outbox=False):
        with self.read() as conn, contextlib.redirect_stdout(io.StringIO()) as output:
            fn = check_schema_and_outbox if outbox else gate.check_migration_schema
            status = fn(conn, rehearse_pending_v8=pending)
        return status, output.getvalue()

    def test_default_refuses_old_schema_but_explicit_predeploy_rehearsal_passes_read_only(self):
        before = self.db.read_bytes()
        self.assertEqual(self.result()[0], 1)
        status, output = self.result(pending=True, outbox=True)
        self.assertEqual(status, 0, output)
        self.assertIn("canonical rehearsal passed", output)
        self.assertIn("historical integration dead letters", output)
        self.assertEqual(before, self.db.read_bytes())
        with self.read() as conn:
            self.assertEqual(gate.versions(conn), set(range(1, 8)))
            self.assertNotIn("password_change_enforced", [r[1] for r in gate.columns(conn, "app_users")])
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("UPDATE payroll_items SET net_pay=0")

    def test_rehearsal_never_allows_missing_prior_version(self):
        self.mutate("DELETE FROM schema_migrations WHERE version=5")
        self.assertEqual(self.result(pending=True)[0], 1)

    def test_rehearsal_never_allows_unknown_version(self):
        self.mutate("INSERT INTO schema_migrations VALUES(9,'Unexpected','2026-12-01')")
        self.assertEqual(self.result(pending=True)[0], 1)

    def test_does_not_accept_unrecorded_existing_column(self):
        self.mutate("ALTER TABLE app_users ADD COLUMN password_change_enforced INTEGER NOT NULL DEFAULT 0")
        self.assertEqual(self.result(pending=True)[0], 1)

    def test_strict_post_gate_catches_ledger_without_column(self):
        self.mutate("INSERT INTO schema_migrations VALUES(8,'enforce new staff temporary passwords','2026-12-01')")
        self.assertEqual(self.result()[0], 1)
        self.assertEqual(self.result(pending=True)[0], 1)

    def test_rehearsal_rejects_mutation_of_existing_account(self):
        def mutated(conn):
            run_schema_migrations(conn)
            conn.execute("UPDATE app_users SET password_hash='modified',session_version=99")
            conn.commit()
        with patch.object(gate, "run_schema_migrations", side_effect=mutated):
            status, output = self.result(pending=True)
        self.assertEqual(status, 1)
        self.assertIn("changed an existing table row", output)
        self.assertNotIn("modified", output)

    def test_rehearsal_rejects_mutation_of_payroll(self):
        def mutated(conn):
            run_schema_migrations(conn)
            conn.execute("UPDATE payroll_items SET net_pay=0")
            conn.commit()
        with patch.object(gate, "run_schema_migrations", side_effect=mutated):
            self.assertEqual(self.result(pending=True)[0], 1)

    def test_rehearsal_rejects_other_schema_change(self):
        def mutated(conn):
            run_schema_migrations(conn)
            conn.execute("CREATE TABLE unexpected(id INTEGER)")
            conn.commit()
        with patch.object(gate, "run_schema_migrations", side_effect=mutated):
            self.assertEqual(self.result(pending=True)[0], 1)

    def test_rehearsal_rejects_account_enforcement_for_existing_rows(self):
        def mutated(conn):
            run_schema_migrations(conn)
            conn.execute("UPDATE app_users SET password_change_enforced=1")
            conn.commit()
        with patch.object(gate, "run_schema_migrations", side_effect=mutated):
            self.assertEqual(self.result(pending=True)[0], 1)

    def test_rehearsal_has_bounded_memory(self):
        with patch.object(gate, "MAX_REHEARSAL_BYTES", 1):
            self.assertEqual(self.result(pending=True)[0], 1)

    def test_outbox_gate_not_relaxed(self):
        self.mutate("DROP TABLE integration_outbox")
        self.assertEqual(self.result(pending=True, outbox=True)[0], 1)

    def test_strict_post_gate_rejects_predecessor_flag_and_missing_path(self):
        env = {**os.environ, "STAFF_PAYROLL_DB_PATH": str(self.db)}
        cmd = [sys.executable, str(ROOT / "scripts/schema_release_gate.py")]
        run = subprocess.run([*cmd, "--rehearse-pending-v8"], env=env, capture_output=True)
        self.assertNotEqual(run.returncode, 0)
        run = subprocess.run(cmd, env={**env, "STAFF_PAYROLL_DB_PATH": ""}, capture_output=True)
        self.assertNotEqual(run.returncode, 0)
        run = subprocess.run(cmd, env=env, capture_output=True)
        self.assertNotEqual(run.returncode, 0)

    def test_actual_api_startup_applies_migration_and_existing_password_payroll_unchanged(self):
        from fastapi.testclient import TestClient
        from api.server import app
        from api import users
        self.assertEqual(self.result(pending=True)[0], 0)
        projection = ", ".join(LEGACY_COLUMNS)
        with self.read() as conn:
            account_before = conn.execute(f"SELECT {projection} FROM app_users WHERE display_name='Fixture Staff'").fetchone()
            payroll_before = conn.execute("SELECT * FROM payroll_items").fetchone()
        with patch.dict(os.environ, {"STAFF_PAYROLL_DB_PATH": str(self.db), "STAFF_PAYROLL_ENV": "test",
                                    "STAFF_PAYROLL_REQUIRE_PRIVILEGED_MFA": "false", "STAFF_PAYROLL_API_KEY": ""}), \
                patch.object(users, "DB_PATH", self.db), TestClient(app) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(self.result()[0], 0)
            with self.read() as conn:
                account = conn.execute(f"SELECT {projection},password_change_enforced FROM app_users WHERE display_name='Fixture Staff'").fetchone()
                self.assertEqual(tuple(account[:-1]), tuple(account_before))
                self.assertEqual(account[-1], 0)
                self.assertEqual(conn.execute("SELECT * FROM payroll_items").fetchone(), payroll_before)
            login = client.post("/api/v1/auth/login", json={"display_name":"Fixture Staff","password":"SyntheticStaffPassword"})
            self.assertEqual(login.status_code, 200, login.text)
            self.assertEqual(login.json()["user"]["password_change_required"], 0)
        env = {**os.environ, "STAFF_PAYROLL_DB_PATH": str(self.db)}
        run = subprocess.run([sys.executable, str(ROOT/"scripts/schema_release_gate.py")], env=env, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stdout.decode())

    def test_only_canonical_predeploy_can_rehearse_and_post_gate_rolls_back_before_marker(self):
        deploy = (ROOT / "scripts/deploy_production.sh").read_text()
        preflight = (ROOT / "scripts/production_preflight.py").read_text()
        activator = (ROOT / "scripts/activate_staged_release.sh").read_text()
        self.assertIn('"$SOURCE_PYTHON" scripts/production_preflight.py --rehearse-pending-v8', deploy)
        self.assertLess(deploy.index("scripts/backup_database.py"), deploy.index("scripts/production_preflight.py"))
        self.assertIn("readonly_connection(db)", preflight)
        self.assertIn("rehearse_pending_v8=args.rehearse_pending_v8", preflight)
        check = '''if ! "$RELEASE_DIR/.venv-api/bin/python" "$RELEASE_DIR/scripts/schema_release_gate.py"; then
  rollback 1
fi'''
        self.assertIn(check, activator)
        switch = activator.index('mv -Tf "$RUNTIME_BASE/.current.new" "$CURRENT_LINK"')
        self.assertLess(activator.index("if ! wait_runtime_ready; then", switch), activator.index(check))
        self.assertLess(activator.index(check), activator.index("printf '%s\\n' \"$SHA\" >"))
