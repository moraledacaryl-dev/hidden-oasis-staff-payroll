"""Fictional DB / actual API, no live configuration or record access."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sqlite3
from pathlib import Path
import tempfile
import threading
from contextlib import closing, contextmanager
from uuid import uuid4
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from api import payroll_mark_paid
from api.security import sign_payload
from api.server import create_app
from api.payroll_adjustments import ensure_schema as ensure_adjustments
from api.payroll_revision_service import ensure_workflow_schema
from api.cash_advance_service import calculate_balance
from core.db import get_conn, init_db, now_iso
from core.integration_outbox import canonical_accounting_payload, ensure_integration_schema
from core.integration_accounting import enqueue_payroll_run
from core.quality import build_payroll_preflight_checks
from core.integration_compat import ensure_legacy_integration_writer_compatibility
from tests.test_multi_cash_advance_payroll import _seed_employee, _seed_advance, _seed_run


class PayrollPaidAtomicBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'fictional.sqlite'
        self.env = patch.dict(os.environ, {
            'STAFF_PAYROLL_ENV': 'test', 'STAFF_PAYROLL_DB_PATH': str(self.path),
            'STAFF_PAYROLL_API_KEY': 'fictional-payroll-test-key',
            'STAFF_PAYROLL_SESSION_SECRET': 'fictional-isolated-test-secret-0123456789',
            'STAFF_PAYROLL_REQUIRE_PRIVILEGED_MFA': 'false',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        for target, value in [
            ('api.payroll_mark_paid.DB_PATH', self.path),
            ('api.payroll_mark_paid.build_payroll_preflight_checks', None),
        ]:
            if value is None:
                # Only unrelated attendance/statutory QA is stubbed; all monetary
                # and session authorization paths below run unchanged.
                context = patch(target, return_value=[])
            else:
                context = patch(target, value)
            context.start()
            self.addCleanup(context.stop)
        with get_conn(self.path) as conn:
            init_db(conn)
            ensure_adjustments(conn)
            ensure_workflow_schema(conn)
            ensure_integration_schema(conn)
            ensure_legacy_integration_writer_compatibility(conn)
            self.employee = _seed_employee(conn)
            self.run = _seed_run(conn, self.employee, deduction=150)
            self.advance = _seed_advance(conn, self.employee,
                advance_date='2026-08-01', amount=200, deduction_per_payroll=150)
            conn.execute("UPDATE payroll_runs SET status='Approved' WHERE id=?", (self.run,))
            self.owner = int(conn.execute(
                "INSERT INTO app_users(display_name,role,active,must_change_password,session_version,created_at) "
                "VALUES('Fixture Owner','Owner',1,0,1,?)", (now_iso(),)).lastrowid)
            self.payroll = int(conn.execute(
                "INSERT INTO app_users(display_name,role,active,must_change_password,session_version,created_at) "
                "VALUES('Fixture Payroll','Payroll',1,0,1,?)", (now_iso(),)).lastrowid)
            conn.commit()
        self.app = create_app()

    def headers(self, user=None):
        return {'X-API-Key':'fictional-payroll-test-key',
                'Authorization':'Bearer ' + sign_payload({
                    'sub': self.owner if user is None else user,
                    'sv': 1, 'exp': int(time.time())+3600,
                    'role':'owner',
                })}

    def pay(self, run=None, user=None, *, surface_server_exceptions=False):
        with closing(TestClient(self.app, raise_server_exceptions=surface_server_exceptions)) as client:
            return client.post(f'/api/v1/payroll/runs/{run or self.run}/mark-paid',
                headers=self.headers(user), json={'confirmation':'MARK PAID','reference':'fixture-payment'})

    def rows(self, sql, values=()):
        with get_conn(self.path) as conn:
            return [dict(row) for row in conn.execute(sql, values)]

    def status(self, run=None):
        return self.rows('SELECT status,paid_at FROM payroll_runs WHERE id=?', (run or self.run,))[0]

    def count(self, table, where='', values=()):
        return self.rows(f'SELECT COUNT(*) AS n FROM {table} {where}',values)[0]['n']

    def assert_held(self):
        self.assertEqual(self.status(), {'status':'Approved','paid_at':None})
        self.assertEqual(self.count('cash_advance_repayments', 'WHERE payroll_run_id=?', (self.run,)),0)
        self.assertEqual(self.count('accounting_export_queue', 'WHERE source_id=?', (self.run,)),0)
        self.assertEqual(self.count('integration_outbox', "WHERE event_type='payroll.run.paid'"),0)

    def test_balance_reduced_after_approval_blocks_underallocated_payment(self):
        # A genuine manual repayment arrives after payroll was approved.
        with get_conn(self.path) as conn:
            conn.execute("INSERT INTO cash_advance_repayments(cash_advance_id,employee_id,"
                         "repayment_date,payment_date,amount,source,method,payment_method,active,created_at) "
                         "VALUES(?,?,'2026-08-30','2026-08-30',100,'Manual','GCash','GCash',1,?)",
                         (self.advance,self.employee,now_iso()))
            conn.commit()
        response=self.pay()
        self.assertEqual(response.status_code,409,response.text)
        self.assert_held()
        with get_conn(self.path) as conn:
            self.assertEqual(calculate_balance(conn,self.advance)['balance'],100)

    def test_outbox_failure_does_not_commit_paid_or_deduction(self):
        with patch('core.integration_accounting.enqueue_payroll_run', side_effect=RuntimeError('synthetic outbox failure')):
            response=self.pay()
        self.assertEqual(response.status_code,503,response.text)
        self.assert_held()
        with get_conn(self.path) as conn:
            self.assertEqual(calculate_balance(conn,self.advance)['balance'],200)

    def test_exact_payment_and_retry_one_outbox_one_ledger(self):
        response=self.pay()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.status()['status'],'Paid')
        retry=self.pay()
        self.assertEqual(retry.status_code,409,retry.text)
        self.assertEqual(self.count('cash_advance_repayments', 'WHERE payroll_run_id=? AND active=1',(self.run,)),1)
        events=self.rows("SELECT * FROM integration_outbox WHERE event_type='payroll.run.paid'")
        self.assertEqual(len(events),1)
        event=events[0]
        payload=json.loads(event['payload_json'])
        self.assertEqual(payload['totals']['cash_advance_deduction'],150)
        self.assertEqual(payload['totals']['net_pay'],850)
        self.assertEqual(canonical_accounting_payload(event['event_type'],payload)['amount'],850)
        self.assertEqual(self.count('audit_logs', "WHERE action='Payroll status changed from Approved to Paid'"),1)
        with get_conn(self.path) as conn:
            self.assertEqual(calculate_balance(conn,self.advance)['balance'],50)

    def test_failure_after_event_insert_rolls_back_entire_transaction(self):
        def insert_then_fail(conn, run_id, **kwargs):
            enqueue_payroll_run(conn, run_id, **kwargs)
            raise RuntimeError("injected failure after durable insert")
        with patch('core.integration_accounting.enqueue_payroll_run',side_effect=insert_then_fail):
            response=self.pay()
        self.assertEqual(response.status_code,503,response.text)
        self.assert_held()
        self.assertEqual(self.count('audit_logs',"WHERE action='Payroll status changed from Approved to Paid'"),0)
        self.assertEqual(self.pay().status_code,200)
        self.assertEqual(self.count('integration_outbox',"WHERE event_type='payroll.run.paid'"),1)

    def test_preexisting_active_row_without_item_proof_is_not_silently_reused(self):
        with get_conn(self.path) as conn:
            conn.execute("INSERT INTO cash_advance_repayments(cash_advance_id,employee_id,payroll_run_id,"
                         "repayment_date,payment_date,amount,source,method,payment_method,active,created_at) "
                         "VALUES(?,?,?,'2026-08-31','2026-09-01',150,'Payroll','Payroll deduction','Payroll deduction',1,?)",
                         (self.advance,self.employee,self.run,now_iso()))
            conn.commit()
        previous=self.rows("SELECT * FROM cash_advance_repayments WHERE payroll_run_id=?",(self.run,))
        response=self.pay()
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.status(),{'status':'Approved','paid_at':None})
        self.assertEqual(self.rows("SELECT * FROM cash_advance_repayments WHERE payroll_run_id=?",(self.run,)),previous)
        self.assertEqual(self.count('integration_outbox',"WHERE event_type='payroll.run.paid'"),0)

    def test_duplicate_requests_same_run_cannot_duplicate_payment(self):
        barrier=threading.Barrier(2)
        def parallel(_):
            barrier.wait(timeout=10)
            # Preserve exact status assertions, but expose an unexpected server
            # exception and traceback rather than an opaque HTTP 500.
            return self.pay(surface_server_exceptions=True).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(parallel,(1,2)))
        self.assertEqual(sorted(results),[200,409],results)
        self.assertEqual(self.count('cash_advance_repayments','WHERE active=1'),1)
        self.assertEqual(self.count('audit_logs',"WHERE action='Payroll status changed from Approved to Paid'"),1)
        self.assertEqual(self.count('integration_outbox',"WHERE event_type='payroll.run.paid'"),1)

    def test_competing_sqlite_write_returns_safe_conflict_not_500(self):
        with patch.dict(os.environ, {'STAFF_PAYROLL_DB_TIMEOUT_SECONDS':'1'}):
            other=get_conn(self.path)
            try:
                other.execute('BEGIN IMMEDIATE')
                response=self.pay()
                self.assertEqual(response.status_code,409,response.text)
                self.assertIn('Refresh the original run',response.json()['detail'])
            finally:
                other.rollback();other.close()
        self.assert_held()
        self.assertEqual(self.pay().status_code,200)
        self.assertEqual(self.count('integration_outbox',"WHERE event_type='payroll.run.paid'"),1)

    def test_session_read_contention_before_payment_is_controlled_and_fails_closed(self):
        # Account-security middleware validates the signed session before
        # mark-paid's own transaction begins. A busy database must never
        # bypass that validation or present an ambiguous payment failure.
        with patch("api.main.db_conn", side_effect=sqlite3.OperationalError("database is locked")), patch(
            "api.payroll_mark_paid.get_conn"
        ) as payment_connection:
            response = self.pay()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("Refresh the original run", response.json()["detail"])
        payment_connection.assert_not_called()
        self.assert_held()
        self.assertEqual(self.pay().status_code, 200)
        self.assertEqual(self.count('integration_outbox', "WHERE event_type='payroll.run.paid'"), 1)

    def _session_schema_contention_response(self, *, initialize_reader):
        uri = f"file:{uuid4().hex}?mode=memory&cache=shared"
        with closing(sqlite3.connect(uri, uri=True)) as holder:
            holder.execute("CREATE TABLE fictional_session_lock(id INTEGER)")
            holder.commit()
            holder.execute("BEGIN EXCLUSIVE")

            @contextmanager
            def blocked_session_read(*args, **kwargs):
                with closing(sqlite3.connect(uri, uri=True)) as reader:
                    reader.row_factory = sqlite3.Row
                    # Production db_conn makes this exact PRAGMA before
                    # yielding. A schema lock can fail before session lookup.
                    if initialize_reader:
                        reader.execute("PRAGMA foreign_keys = ON")
                    yield reader

            with patch("api.main.db_conn", side_effect=blocked_session_read), patch(
                "api.payroll_mark_paid.get_conn"
            ) as payment_connection:
                response = self.pay()
            payment_connection.assert_not_called()
            holder.rollback()
        self.assert_held()
        return response

    def test_real_sqlite_schema_contention_during_session_connection_setup_is_conflict(self):
        response = self._session_schema_contention_response(initialize_reader=True)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("Refresh the original run", response.json()["detail"])

    def test_real_session_verification_contention_remains_unavailable(self):
        # If the connection was already open, session revocation verification
        # translates its own SQLite failure to 503. Keep that fail-closed
        # HTTPException distinct from raw connection initialization errors.
        response = self._session_schema_contention_response(initialize_reader=False)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["detail"], "Session verification unavailable.")

    def test_session_read_unexpected_error_is_not_a_payment_conflict(self):
        with patch("api.main.db_conn", side_effect=sqlite3.OperationalError("no such table: app_users")), patch(
            "api.payroll_mark_paid.get_conn"
        ) as payment_connection:
            response = self.pay()
        self.assertEqual(response.status_code, 500, response.text)
        payment_connection.assert_not_called()
        self.assert_held()

    def test_connection_initialization_busy_is_controlled(self):
        with patch('api.payroll_mark_paid.get_conn',side_effect=sqlite3.OperationalError('database is locked')):
            response=self.pay()
            self.assertEqual(response.status_code,409,response.text)
        self.assert_held()

    def test_unexpected_sqlite_error_is_not_disguised_as_a_retry(self):
        with patch('api.payroll_mark_paid.get_conn',side_effect=sqlite3.OperationalError('no such table: payroll_runs')):
            response=self.pay()
            self.assertEqual(response.status_code,500,response.text)
        self.assert_held()

    def test_existing_paid_outbox_identity_is_not_overwritten(self):
        with get_conn(self.path) as conn:
            conn.execute("INSERT INTO integration_outbox(destination,event_type,external_source,external_id,"
                         "source_type,source_id,payload_json,status,created_at,updated_at) "
                         "VALUES('accounting','payroll.run.paid','hidden_oasis_staff_payroll',?,"
                         "'Payroll Run',?,'{}','Completed',?,?)",
                         (f'payroll-run:{self.run}:Paid', self.run, now_iso(), now_iso()))
            conn.commit()
        old=self.rows("SELECT * FROM integration_outbox WHERE event_type='payroll.run.paid'")
        response=self.pay()
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.status(),{'status':'Approved','paid_at':None})
        self.assertEqual(self.count('cash_advance_repayments','WHERE payroll_run_id=?',(self.run,)),0)
        self.assertEqual(self.rows("SELECT * FROM integration_outbox WHERE event_type='payroll.run.paid'"),old)

    def test_real_qa_ready_run_with_actual_owner_and_no_stub(self):
        with get_conn(self.path) as conn:
            conn.execute("UPDATE employees SET hourly_rate=100 WHERE id=?",(self.employee,))
            conn.commit()
            run=conn.execute("SELECT period_start,period_end FROM payroll_runs WHERE id=?",(self.run,)).fetchone()
            checks=build_payroll_preflight_checks(conn,*run)
            self.assertEqual([c for c in checks if c["severity"]=="Blocker"],[],checks)
        with patch.object(payroll_mark_paid,'build_payroll_preflight_checks',build_payroll_preflight_checks):
            response=self.pay()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.count('integration_outbox',"WHERE event_type='payroll.run.paid'"),1)

    def test_paid_adjustment_remains_reference_only_and_preserves_original_repayment(self):
        self.assertEqual(self.pay().status_code,200)
        with get_conn(self.path) as conn:
            revision=int(conn.execute(
                "INSERT INTO payroll_runs(period_start,period_end,payout_date,run_label,status,"
                "revision_of_run_id,revision_treatment,created_at) "
                "VALUES('2026-08-16','2026-08-31','2026-09-01','Adjustment fixture','Approved',?,'adjust_paid',?)",
                (self.run,now_iso())).lastrowid)
            conn.execute("INSERT INTO payroll_items(payroll_run_id,employee_id,gross_pay,"
                         "cash_advance_deduction,total_deductions,net_pay,created_at) "
                         "VALUES(?,?,1000,150,150,850,?)",(revision,self.employee,now_iso()))
            conn.commit()
        prior=self.rows("SELECT * FROM cash_advance_repayments WHERE payroll_run_id=?",(self.run,))
        response=self.pay(revision)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.rows("SELECT * FROM cash_advance_repayments WHERE payroll_run_id=?",(self.run,)),prior)
        self.assertEqual(self.count('cash_advance_repayments','WHERE payroll_run_id=?',(revision,)),0)
        self.assertEqual(self.count('accounting_export_queue','WHERE source_id=?',(revision,)),0)
        event=self.rows("SELECT * FROM integration_outbox WHERE event_type='payroll.run.paid' AND source_id=?",(revision,))[0]
        wire=canonical_accounting_payload(event['event_type'],json.loads(event['payload_json']))
        self.assertEqual(wire['financial_effect'],'reference_only')
        self.assertEqual(wire['amount'],0)
        self.assertTrue(wire['proposed_links']['requires_manual_reconciliation'])

    def test_wrong_role_does_not_mutate(self):
        response=self.pay(user=self.payroll)
        self.assertEqual(response.status_code,403,response.text)
        self.assert_held()

    def test_competing_payrolls_cannot_spend_same_advance(self):
        with get_conn(self.path) as conn:
            other=_seed_run(conn,self.employee,deduction=150,period_end='2026-09-15')
            conn.execute("UPDATE payroll_runs SET status='Approved' WHERE id=?",(other,))
            conn.commit()
        # Concurrent requests via the actual API; no mocked SQL or locks.
        barrier=threading.Barrier(2)
        def concurrent(run):
            barrier.wait(timeout=10)
            return self.pay(run).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(concurrent,(self.run,other)))
        self.assertEqual(sorted(results),[200,409],results)
        self.assertEqual(self.count('cash_advance_repayments','WHERE active=1'),1)
        self.assertEqual(self.count('integration_outbox',"WHERE event_type='payroll.run.paid'"),1)
        with get_conn(self.path) as conn:
            self.assertEqual(calculate_balance(conn,self.advance)['balance'],50)


if __name__=='__main__':
    unittest.main()
