from __future__ import annotations

import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from core.integration_accounting import build_employee_payload
from core.integration_compat import ensure_legacy_integration_writer_compatibility
from core.integration_operations import build_employee_status_payload
from core.integration_outbox import (
    claim_events,
    enqueue_employee_sync,
    enqueue_event,
    ensure_integration_schema,
    process_claimed_event,
)
from core.operations_v2_adapter import canonical_operations_payload


class IntegrationOutboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """
            CREATE TABLE employees (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                employee_code TEXT NOT NULL,
                full_name TEXT NOT NULL,
                department TEXT,
                position TEXT,
                employment_type TEXT,
                status TEXT,
                updated_at TEXT
            )
            """
        )
        ensure_integration_schema(self.conn)
        ensure_legacy_integration_writer_compatibility(self.conn)

    def tearDown(self) -> None:
        self.conn.close()

    def _enqueue(self, *, destination: str = "accounting", external_id: str = "event-1", max_attempts: int = 8) -> int:
        event_id = enqueue_event(
            self.conn,
            destination=destination,
            event_type="employee.sync",
            external_source="hidden_oasis_staff_payroll",
            external_id=external_id,
            source_type="Employee",
            source_id=1,
            payload={"external_id": external_id},
            max_attempts=max_attempts,
        )
        self.conn.commit()
        return event_id

    def test_employee_status_agrees_across_all_identity_exports(self) -> None:
        cases = [
            ("Resigned", False), ("  rEsIgNeD ", False), ("inactive", False),
            (" TERMINATED ", False), (" separated ", False), ("Active", True),
            ("On Leave", True), ("Unknown", True), (None, True),
        ]
        expected = {}
        for number, (status, active) in enumerate(cases, 1):
            with self.subTest(status=status):
                employee_id = self.conn.execute(
                    """INSERT INTO employees(employee_code,full_name,department,employment_type,status,updated_at)
                       VALUES(?, 'Fixture', 'Kitchen', 'Regular', ?, '2030-01-01 08:00:00')""",
                    (f"FIX-{number}", status),
                ).lastrowid
                expected[employee_id] = active
                enqueue_employee_sync(self.conn, employee_id)
                rows = self.conn.execute(
                    "SELECT destination,payload_json FROM integration_outbox WHERE source_id=?", (employee_id,)
                ).fetchall()
                self.assertEqual({r["destination"] for r in rows}, {"accounting", "operations", "pos", "inventory"})
                accounting = build_employee_payload(self.conn, employee_id)["payload"]["employees"][0]
                self.assertEqual(accounting.pop("source_revision"), 1)
                operations = build_employee_status_payload(self.conn, employee_id)
                self.assertEqual(accounting["source_staff_id"], employee_id)
                self.assertIs(accounting["active"], active)
                self.assertEqual(operations["employee"], accounting)
                self.assertEqual(operations["payload"]["employee"], accounting)
                for row in rows:
                    event = json.loads(row["payload_json"])
                    expected_row = dict(accounting, source_revision=1) if row["destination"] == "accounting" else accounting
                    self.assertEqual(event["payload"]["employees"], [expected_row])
                    if row["destination"] == "operations":
                        sent = canonical_operations_payload("employee.sync", event)
                        self.assertEqual(sent["event_type"], "employee.status.changed")
                        self.assertIs(sent["payload"]["employees"][0]["active"], active)
                        self.assertTrue(sent["summary"].endswith(" is active." if active else " is inactive."))
        bulk = build_employee_payload(self.conn)["payload"]["employees"]
        self.assertEqual({row["source_staff_id"]: row["active"] for row in bulk}, expected)
        self.assertTrue(all(row["role"] == "Regular" and row["department"] == "Kitchen" for row in bulk))

    def test_same_second_revision_and_outbox_are_transactional(self):
        self.conn.execute("INSERT INTO employees VALUES(1,'F1','Fixture',NULL,NULL,NULL,'Active','2030-01-01 10:00:00')")
        self.conn.execute("INSERT INTO employees VALUES(2,'F2','Other',NULL,NULL,NULL,'Active','2031-01-01 10:00:00')")
        first = build_employee_payload(self.conn)
        for status in ("Active", "Resigned", "Active"):
            self.conn.execute("UPDATE employees SET status=? WHERE id=1", (status,))
            enqueue_employee_sync(self.conn, 1)
        self.conn.commit()
        last = build_employee_payload(self.conn)
        self.assertNotEqual(first["external_id"], last["external_id"])
        self.assertEqual([r["source_revision"] for r in last["payload"]["employees"]], [3, 1])
        self.conn.execute("UPDATE employees SET status='Resigned' WHERE id=1")
        enqueue_employee_sync(self.conn, 1)
        self.conn.rollback()
        enqueue_employee_sync(self.conn, 1)
        rows = self.conn.execute("SELECT payload_json FROM integration_outbox WHERE destination='accounting' ORDER BY id")
        events = [json.loads(row[0]) for row in rows]
        self.assertEqual([e["external_id"] for e in events], [f"employee-sync:r1:1:{i}" for i in (1, 2, 3)])
        self.assertEqual([e["payload"]["employees"][0]["active"] for e in events], [True, False, True])
        self.assertEqual(events[-1]["external_id"], build_employee_payload(self.conn, 1)["external_id"])

    def test_no_clock_fallback_or_legacy_backfill(self):
        self.conn.execute("INSERT INTO employees VALUES(1,'F1','Fixture',NULL,NULL,NULL,'Active',NULL)")
        with self.assertRaisesRegex(ValueError, "timestamp"):
            enqueue_employee_sync(self.conn, 1)
        self.conn.execute("DELETE FROM employee_sync_revisions")
        ensure_integration_schema(self.conn)
        self.conn.execute("UPDATE employees SET updated_at='2030-01-01 10:00:00' WHERE id=1")
        with self.assertRaisesRegex(ValueError, "source revision"):
            build_employee_payload(self.conn)
        self.assertEqual(len(enqueue_employee_sync(self.conn, 1)), 3)
        self.conn.execute("UPDATE employees SET status='Resigned' WHERE id=1")
        self.assertEqual(build_employee_payload(self.conn)["payload"]["employees"][0]["source_revision"], 1)

    def test_employee_sync_queues_all_destinations_without_sensitive_fields(self) -> None:
        employee_id = self.conn.execute(
            """
            INSERT INTO employees(employee_code,full_name,department,position,employment_type,status,updated_at)
            VALUES('EMP-001','Safe Name','Admin','Clerk','Regular','Active','2026-07-13 10:00:00')
            """
        ).lastrowid
        ids = enqueue_employee_sync(self.conn, int(employee_id))
        self.conn.commit()
        rows = self.conn.execute("SELECT destination,payload_json FROM integration_outbox ORDER BY destination").fetchall()
        self.assertEqual(len(ids), 4)
        self.assertEqual({row["destination"] for row in rows}, {"accounting", "operations", "pos", "inventory"})
        for row in rows:
            payload = json.loads(row["payload_json"])
            employee = payload["payload"]["employees"][0]
            self.assertEqual(employee["employee_code"], "EMP-001")
            self.assertEqual(
                set(employee) - ({"source_revision"} if row["destination"] == "accounting" else set()),
                {
                    "employee_code",
                    "display_name",
                    "department",
                    "position",
                    "role",
                    "active",
                    "primary_department",
                    "source_staff_id",
                },
            )
            serialized = row["payload_json"].lower()
            for forbidden in ("hourly_rate", "salary", "government", "password", "mfa", "emergency_contact"):
                self.assertNotIn(forbidden, serialized)

    def test_same_destination_and_external_id_is_idempotent(self) -> None:
        first = enqueue_event(
            self.conn,
            destination="accounting",
            event_type="employee.sync",
            external_source="hidden_oasis_staff_payroll",
            external_id="employee-sync:1:v1",
            source_type="Employee",
            source_id=1,
            payload={"value": 1},
        )
        second = enqueue_event(
            self.conn,
            destination="accounting",
            event_type="employee.sync",
            external_source="hidden_oasis_staff_payroll",
            external_id="employee-sync:1:v1",
            source_type="Employee",
            source_id=1,
            payload={"value": 2},
        )
        self.conn.commit()
        self.assertEqual(first, second)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM integration_outbox").fetchone()[0], 1)

    def test_claim_is_atomic_and_marks_processing(self) -> None:
        self._enqueue(external_id="claim-me")
        claimed = claim_events(self.conn, worker_id="test-worker")
        self.assertEqual(len(claimed), 1)
        row = self.conn.execute("SELECT status,locked_by FROM integration_outbox").fetchone()
        self.assertEqual(row["status"], "Processing")
        self.assertEqual(row["locked_by"], "test-worker")
        self.assertEqual(claim_events(self.conn, worker_id="other-worker"), [])

    def test_receiver_duplicate_response_completes_event(self) -> None:
        self._enqueue(external_id="duplicate-safe")
        row = claim_events(self.conn, worker_id="test-worker")[0]
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_ACCOUNTING_SYNC_URL": "https://accounting.example",
            "STAFF_PAYROLL_ACCOUNTING_SYNC_TOKEN": "secret",
        }), patch("core.integration_outbox._post", return_value=(200, '{"status":"already_applied"}')):
            result = process_claimed_event(self.conn, row)
        self.assertEqual(result["status"], "Completed")
        self.assertEqual(self.conn.execute("SELECT status FROM integration_outbox").fetchone()[0], "Completed")

    def test_explicit_duplicate_conflict_acknowledges_delivery(self) -> None:
        self._enqueue(external_id="duplicate-409")
        row = claim_events(self.conn, worker_id="test-worker")[0]
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_ACCOUNTING_SYNC_URL": "https://accounting.example",
            "STAFF_PAYROLL_ACCOUNTING_SYNC_TOKEN": "secret",
        }), patch("core.integration_outbox._post", return_value=(409, '{"status":"already_applied"}')):
            result = process_claimed_event(self.conn, row)
        self.assertEqual(result["status"], "Completed")
        self.assertEqual(self.conn.execute("SELECT status FROM integration_outbox").fetchone()[0], "Completed")

    def test_unacknowledged_conflicts_do_not_disappear_as_completed(self) -> None:
        for response in ('{"detail":"revision mismatch"}', '{"status":"conflict"}', 'Conflict'):
            with self.subTest(response=response):
                event_id = self._enqueue(external_id=f"conflict-{len(response)}-{response[0:5]}")
                row = claim_events(self.conn, worker_id="test-worker")[0]
                with patch.dict(os.environ, {
                    "STAFF_PAYROLL_ACCOUNTING_SYNC_URL": "https://accounting.example",
                    "STAFF_PAYROLL_ACCOUNTING_SYNC_TOKEN": "secret",
                }), patch("core.integration_outbox._post", return_value=(409, response)):
                    result = process_claimed_event(self.conn, row)
                self.assertEqual(result["status"], "Dead Letter")
                stored = self.conn.execute(
                    "SELECT status,last_error FROM integration_outbox WHERE id=?", (event_id,),
                ).fetchone()
                self.assertEqual(stored["status"], "Dead Letter")
                self.assertIn("HTTP 409", stored["last_error"])

    def test_operations_v2_rejects_reused_event_id_with_different_payload(self) -> None:
        from core.operations_v2_adapter import _process_operations_event

        event_id = self._enqueue(destination="operations", external_id="operation-payload-clash")
        row = claim_events(self.conn, worker_id="operations-worker")[0]
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_OPERATIONS_SYNC_URL": "https://operations.example",
            "STAFF_PAYROLL_OPERATIONS_SYNC_TOKEN": "secret",
        }), patch("core.integration_outbox._post", return_value=(
            409, '{"detail":"event_id was already used with a different payload"}',
        )):
            result = _process_operations_event(self.conn, row)
        self.assertEqual(result["status"], "Dead Letter")
        stored = self.conn.execute(
            "SELECT status,last_error FROM integration_outbox WHERE id=?", (event_id,),
        ).fetchone()
        self.assertEqual(stored["status"], "Dead Letter")
        self.assertIn("HTTP 409", stored["last_error"])

    def test_operations_v2_accepts_explicit_idempotent_acknowledgment(self) -> None:
        from core.operations_v2_adapter import _process_operations_event

        event_id = self._enqueue(destination="operations", external_id="operation-duplicate")
        row = claim_events(self.conn, worker_id="operations-worker")[0]
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_OPERATIONS_SYNC_URL": "https://operations.example",
            "STAFF_PAYROLL_OPERATIONS_SYNC_TOKEN": "secret",
        }), patch("core.integration_outbox._post", return_value=(
            200, '{"status":"already_applied","delivery_id":42}',
        )):
            result = _process_operations_event(self.conn, row)
        self.assertEqual(result["status"], "Completed")
        self.assertEqual(
            self.conn.execute("SELECT status FROM integration_outbox WHERE id=?", (event_id,)).fetchone()[0],
            "Completed",
        )

    def test_unconfigured_destination_retries_without_losing_event(self) -> None:
        self._enqueue(destination="inventory", external_id="not-configured")
        row = claim_events(self.conn, worker_id="test-worker")[0]
        with patch.dict(os.environ, {"STAFF_PAYROLL_INVENTORY_SYNC_URL": ""}, clear=False):
            result = process_claimed_event(self.conn, row)
        self.assertEqual(result["status"], "Retry")
        stored = self.conn.execute("SELECT status,attempt_count,next_attempt_at,payload_json FROM integration_outbox").fetchone()
        self.assertEqual(stored["status"], "Retry")
        self.assertEqual(stored["attempt_count"], 1)
        self.assertTrue(stored["next_attempt_at"])
        self.assertIn("not-configured", stored["payload_json"])

    def test_server_error_is_retried_with_backoff(self) -> None:
        self._enqueue(external_id="server-error")
        row = claim_events(self.conn, worker_id="test-worker")[0]
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_ACCOUNTING_SYNC_URL": "https://accounting.example",
            "STAFF_PAYROLL_ACCOUNTING_SYNC_TOKEN": "secret",
        }), patch("core.integration_outbox._post", return_value=(503, '{"detail":"temporarily unavailable"}')):
            result = process_claimed_event(self.conn, row)
        self.assertEqual(result["status"], "Retry")
        stored = self.conn.execute("SELECT status,attempt_count,next_attempt_at,last_error FROM integration_outbox").fetchone()
        self.assertEqual(stored["status"], "Retry")
        self.assertEqual(stored["attempt_count"], 1)
        self.assertTrue(stored["next_attempt_at"])
        self.assertIn("HTTP 503", stored["last_error"])

    def test_contract_error_goes_directly_to_dead_letter(self) -> None:
        self._enqueue(external_id="bad-contract")
        row = claim_events(self.conn, worker_id="test-worker")[0]
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_ACCOUNTING_SYNC_URL": "https://accounting.example",
            "STAFF_PAYROLL_ACCOUNTING_SYNC_TOKEN": "secret",
        }), patch("core.integration_outbox._post", return_value=(422, '{"detail":"unsupported payload"}')):
            result = process_claimed_event(self.conn, row)
        self.assertEqual(result["status"], "Dead Letter")
        stored = self.conn.execute("SELECT status,dead_letter_at,last_error FROM integration_outbox").fetchone()
        self.assertEqual(stored["status"], "Dead Letter")
        self.assertTrue(stored["dead_letter_at"])
        self.assertIn("HTTP 422", stored["last_error"])

    def test_retry_exhaustion_goes_to_dead_letter(self) -> None:
        self._enqueue(external_id="exhausted", max_attempts=1)
        row = claim_events(self.conn, worker_id="test-worker")[0]
        with patch.dict(os.environ, {
            "STAFF_PAYROLL_ACCOUNTING_SYNC_URL": "https://accounting.example",
            "STAFF_PAYROLL_ACCOUNTING_SYNC_TOKEN": "secret",
        }), patch("core.integration_outbox._post", return_value=(500, "failure")):
            result = process_claimed_event(self.conn, row)
        self.assertEqual(result["status"], "Dead Letter")
        stored = self.conn.execute("SELECT status,attempt_count,dead_letter_at FROM integration_outbox").fetchone()
        self.assertEqual(stored["attempt_count"], 1)
        self.assertTrue(stored["dead_letter_at"])

    def test_delivery_sends_all_supported_auth_headers(self) -> None:
        self._enqueue(destination="inventory", external_id="headers")
        row = claim_events(self.conn, worker_id="test-worker")[0]
        captured: dict[str, str] = {}

        def fake_post(url: str, body: str, token: str, timeout: int):
            captured.update({"url": url, "body": body, "token": token, "timeout": str(timeout)})
            return 201, '{"status":"accepted"}'

        with patch.dict(os.environ, {
            "STAFF_PAYROLL_INVENTORY_SYNC_URL": "https://inventory.example",
            "STAFF_PAYROLL_INVENTORY_SYNC_TOKEN": "destination-secret",
        }), patch("core.integration_outbox._post", side_effect=fake_post):
            result = process_claimed_event(self.conn, row)
        self.assertEqual(result["status"], "Completed")
        self.assertEqual(captured["token"], "destination-secret")
        self.assertEqual(captured["url"], "https://inventory.example/api/v1/integrations/staff/employees")

    def test_completed_event_remains_immutable_on_reenqueue(self) -> None:
        event_id = self._enqueue(external_id="immutable")
        self.conn.execute(
            "UPDATE integration_outbox SET status='Completed',completed_at='2026-07-13 10:00:00' WHERE id=?",
            (event_id,),
        )
        self.conn.commit()
        same_id = enqueue_event(
            self.conn,
            destination="accounting",
            event_type="employee.sync",
            external_source="hidden_oasis_staff_payroll",
            external_id="immutable",
            source_type="Employee",
            source_id=1,
            payload={"new": "payload"},
        )
        self.conn.commit()
        stored = self.conn.execute(
            "SELECT id,status,completed_at,payload_json,source_id FROM integration_outbox"
        ).fetchone()
        self.assertEqual(same_id, event_id)
        self.assertEqual(stored["status"], "Completed")
        self.assertTrue(stored["completed_at"])
        self.assertEqual(json.loads(stored["payload_json"]), {"external_id": "immutable"})
        self.assertEqual(stored["source_id"], 1)

    def test_processing_event_cannot_be_requeued_or_rewritten_while_claimed(self) -> None:
        event_id = self._enqueue(external_id="in-flight")
        claimed = claim_events(self.conn, worker_id="first-worker")
        self.assertEqual(len(claimed), 1)
        same_id = enqueue_event(
            self.conn,
            destination="accounting",
            event_type="employee.sync",
            external_source="hidden_oasis_staff_payroll",
            external_id="in-flight",
            source_type="Employee",
            source_id=99,
            payload={"injected": "different value"},
        )
        self.conn.commit()
        stored = self.conn.execute(
            "SELECT status,locked_by,source_id,payload_json FROM integration_outbox WHERE id=?",
            (event_id,),
        ).fetchone()
        self.assertEqual(same_id, event_id)
        self.assertEqual(stored["status"], "Processing")
        self.assertEqual(stored["locked_by"], "first-worker")
        self.assertEqual(stored["source_id"], 1)
        self.assertEqual(json.loads(stored["payload_json"]), {"external_id": "in-flight"})
        self.assertEqual(claim_events(self.conn, worker_id="second-worker"), [])

    def test_legacy_writer_preserves_processing_claim_and_payload(self) -> None:
        from core.integration_accounting import enqueue_payload

        event_id = enqueue_payload(
            self.conn, "payroll.run.approved", "legacy-inflight",
            "Payroll Run", 12, {"value": "original"},
        )
        claimed = claim_events(self.conn, worker_id="worker-1")
        self.assertEqual(len(claimed), 1)
        self.assertEqual(int(claimed[0]["id"]), event_id)

        same_id = enqueue_payload(
            self.conn, "payroll.run.approved", "legacy-inflight",
            "Payroll Run", 99, {"value": "rewritten"},
        )
        self.assertEqual(same_id, event_id)
        stored = self.conn.execute(
            "SELECT status,locked_by,source_id,payload_json FROM integration_outbox WHERE id=?",
            (event_id,),
        ).fetchone()
        self.assertEqual(stored["status"], "Processing")
        self.assertEqual(stored["locked_by"], "worker-1")
        self.assertEqual(stored["source_id"], 12)
        self.assertEqual(json.loads(stored["payload_json"]), {"value": "original"})
        self.assertEqual(claim_events(self.conn, worker_id="worker-2"), [])

    def test_legacy_writer_does_not_change_completed_delivery(self) -> None:
        from core.integration_accounting import enqueue_payload

        event_id = enqueue_payload(
            self.conn, "payroll.run.paid", "legacy-completed",
            "Payroll Run", 12, {"value": "original"},
        )
        self.conn.execute(
            "UPDATE integration_outbox SET status='Completed',completed_at='2026-10-20 12:00:00' WHERE id=?",
            (event_id,),
        )
        self.conn.commit()
        same_id = enqueue_payload(
            self.conn, "payroll.run.paid", "legacy-completed",
            "Payroll Run", 99, {"value": "changed"},
        )
        self.assertEqual(same_id, event_id)
        stored = self.conn.execute(
            "SELECT status,source_id,payload_json,completed_at FROM integration_outbox WHERE id=?",
            (event_id,),
        ).fetchone()
        self.assertEqual(stored["status"], "Completed")
        self.assertEqual(stored["source_id"], 12)
        self.assertEqual(json.loads(stored["payload_json"]), {"value": "original"})
        self.assertEqual(stored["completed_at"], "2026-10-20 12:00:00")

    def test_dead_letter_requires_explicit_retry_and_preserves_payload(self) -> None:
        from core.integration_accounting import enqueue_payload

        event_id = enqueue_payload(
            self.conn, "payroll.run.paid", "review-dead-letter",
            "Payroll Run", 12, {"value": "original"},
        )
        self.conn.execute(
            "UPDATE integration_outbox SET status='Dead Letter',"
            "dead_letter_at='2026-10-20 12:00:00',last_error='HTTP 409: payload mismatch' "
            "WHERE id=?", (event_id,),
        )
        self.conn.commit()
        same_id = enqueue_payload(
            self.conn, "payroll.run.paid", "review-dead-letter",
            "Payroll Run", 99, {"value": "different"},
        )
        self.assertEqual(same_id, event_id)
        stored = self.conn.execute(
            "SELECT status,source_id,payload_json,dead_letter_at,last_error "
            "FROM integration_outbox WHERE id=?", (event_id,),
        ).fetchone()
        self.assertEqual(stored["status"], "Dead Letter")
        self.assertEqual(stored["source_id"], 12)
        self.assertEqual(json.loads(stored["payload_json"]), {"value": "original"})
        self.assertEqual(stored["dead_letter_at"], "2026-10-20 12:00:00")
        self.assertIn("HTTP 409", stored["last_error"])

    def test_legacy_ready_insert_is_normalized(self) -> None:
        self.conn.execute(
            """
            INSERT INTO integration_outbox(event_type,external_source,external_id,source_type,source_id,payload_json,status,created_at,updated_at)
            VALUES('payroll.run.paid','hidden_oasis_staff_payroll','legacy-1','Payroll Run',1,'{}','Ready','2026-07-13','2026-07-13')
            """
        )
        self.conn.commit()
        row = self.conn.execute("SELECT destination,status FROM integration_outbox WHERE external_id='legacy-1'").fetchone()
        self.assertEqual(row["destination"], "accounting")
        self.assertEqual(row["status"], "Pending")


if __name__ == "__main__":
    unittest.main()
