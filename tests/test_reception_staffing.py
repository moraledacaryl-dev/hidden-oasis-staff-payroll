from contextlib import contextmanager
from datetime import datetime
import os
import sqlite3
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import reception_staffing as rs

KEY = "a9b8c7d6e5f4a3b2c1d9e8f7a6b5c4d3"


def fixture():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE employees(id INTEGER, employee_code TEXT,full_name TEXT, department TEXT,position TEXT,status TEXT,salary REAL);
        CREATE TABLE schedule_publications(week_start TEXT,published_at TEXT,status TEXT);
        CREATE TABLE schedule_publication_shifts(employee_id INTEGER,department TEXT,position TEXT,shift_date TEXT,start_time TEXT,end_time TEXT,week_start TEXT,status TEXT,notes TEXT);
        CREATE TABLE time_logs(id INTEGER,employee_id INTEGER,work_date TEXT,actual_in TEXT,actual_out TEXT,source TEXT,verification_type TEXT,attendance_status TEXT,updated_at TEXT,is_absent INTEGER,notes TEXT);
        INSERT INTO employees VALUES (1,'EMP-A','Fictional A','Reception','Lead','Active',10000),
                                     (2,'EMP-B','Fictional B','Kitchen','Cook','Regular',10000),
                                     (3,'EMP-C','Fictional C','Kitchen','Cook','Separated',10000),
                                     (4,'EMP-D','Fictional D','Cafe','Barista','Active',10000);
        INSERT INTO schedule_publications VALUES ('2026-12-21','2026-12-20 14:00','Published');
        INSERT INTO schedule_publication_shifts VALUES
            (1,'Reception','Lead','2026-12-26','22:00','06:00','2026-12-21','Draft','private'),
            (2,'Kitchen','Cook','2026-12-27','01:00','05:00','2026-12-21','Draft','private'),
            (3,'Kitchen','Cook','2026-12-27','00:00','08:00','2026-12-21','Draft','private'),
            (4,'Cafe','Barista','2026-12-27','00:00','08:00','2026-12-21','Cancelled','private');
        INSERT INTO time_logs VALUES
            (1,1,'2026-12-27','00:30',NULL,'manual','Manual','Approved','00:31',0,'private'),
            (2,2,'2026-12-27','00:00','00:15','template_upload','Template Upload','Approved','00:16',0,'private'),
            (3,3,'2026-12-27','00:00',NULL,'manual','Manual','Approved','00:15',0,'private'),
            (4,4,'2026-12-27','00:00',NULL,'legacy_schedule','Legacy Schedule','Approved','00:15',0,'private');
    """)
    db.execute("PRAGMA query_only=ON")
    return db


class ReceptionStaffingTests(unittest.TestCase):
    def test_published_coverage_and_recorded_attendance_distinct(self):
        with fixture() as db:
            now = datetime(2026,12,27,2,tzinfo=rs.MANILA)
            result = rs.build_reception_staffing(db, now)
            assert result["business_date"] == "2026-12-27"
            shifts = result["schedule"]["shifts_today"]
            assert {s["source_staff_id"] for s in shifts} == {1,2}
            assert all(s["scheduled_now"] for s in shifts)
            assert shifts[0]["scheduled_end"] == "2026-12-27T06:00:00+08:00"
            attendance = result["attendance"]
            assert attendance["physical_presence_verified"] is False
            assert {r["record_state"] for r in attendance["records"]} == {"open_record","closed_record"}
            assert "salary" not in str(result) and "private" not in str(result)
            assert all(r["source_staff_id"] in {1,2} for r in attendance["records"])


    def test_missing_publication_and_ambiguous_attendance_stay_unverified(self):
        db = fixture()
        db.execute("PRAGMA query_only=OFF")
        db.execute("DELETE FROM schedule_publications")
        db.execute("UPDATE time_logs SET actual_in='06:00' WHERE employee_id=1")
        db.execute("UPDATE time_logs SET attendance_status='Needs Review' WHERE employee_id=2")
        db.execute("PRAGMA query_only=ON")
        result = rs.build_reception_staffing(db, datetime(2026,12,27,2,tzinfo=rs.MANILA))
        assert result["schedule"] == {"state":"unavailable","shifts_today":None}
        assert result["attendance"]["state"] == "unverified"
        assert result["attendance"]["records"] is None
        db.close()


    def test_conflicting_sources_hold_only_that_person_and_keep_schedule(self):
        now = datetime(2026, 12, 27, 1, tzinfo=rs.MANILA)
        for start, end in (("00:00", "00:15"), ("00:10", "00:20"), ("00:10", None),
                           ("00:00", None), ("00:00", "00:10")):
            with self.subTest(start=start, end=end):
                db = fixture()
                self.addCleanup(db.close)
                db.execute("PRAGMA query_only=OFF")
                db.execute("""INSERT INTO time_logs VALUES
                    (5,2,'2026-12-27',?,?,'manual','Manual','Approved','00:45',0,'private')""", (start, end))
                db.execute("PRAGMA query_only=ON")
                result = rs.build_reception_staffing(db, now)
                self.assertEqual(result, rs.build_reception_staffing(db, now))
                self.assertEqual([r["source_staff_id"] for r in result["attendance"]["records"]], [1])
                self.assertEqual(len(result["schedule"]["shifts_today"]), 2)

    def test_touching_splits_and_final_open_record_survive_out_of_order_input(self):
        db = fixture()
        self.addCleanup(db.close)
        db.execute("PRAGMA query_only=OFF")
        db.execute("""INSERT INTO time_logs VALUES
            (5,2,'2026-12-27','00:40',NULL,'manual','Manual','Approved','00:41',0,'private'),
            (6,2,'2026-12-27','00:15','00:30','manual','Manual','Approved','00:31',0,'private')""")
        db.execute("PRAGMA query_only=ON")
        result = rs.build_reception_staffing(db, datetime(2026, 12, 27, 1, tzinfo=rs.MANILA))
        self.assertEqual(len(result["attendance"]["records"]), 4)

    def test_all_conflicting_records_are_unverified(self):
        db = fixture()
        self.addCleanup(db.close)
        db.execute("PRAGMA query_only=OFF")
        db.execute("UPDATE time_logs SET attendance_status='Pending' WHERE employee_id=2")
        db.execute("""INSERT INTO time_logs VALUES
            (5,1,'2026-12-27','00:40',NULL,'manual','Manual','Approved','00:41',0,'private')""")
        db.execute("PRAGMA query_only=ON")
        result = rs.build_reception_staffing(db, datetime(2026, 12, 27, 1, tzinfo=rs.MANILA))
        self.assertEqual(result["attendance"]["state"], "unverified")
        self.assertIsNone(result["attendance"]["records"])

    def test_local_scope_credential_and_no_cache(self):
        app = FastAPI()
        app.include_router(rs.router)

        @contextmanager
        def fixture_context(read_only=False):
            assert read_only
            db = fixture()
            try:
                yield db
            finally:
                db.close()

        self.enterContext(patch.object(rs, "db_conn", fixture_context))
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        os.environ["STAFF_RECEPTION_STATUS_KEY"] = KEY
        os.environ.pop("STAFF_RECEPTION_STATUS_ENABLED", None)
        path="/api/v1/integrations/reception/staffing"
        with TestClient(app, client=("127.0.0.1",50000)) as client:
            auth={"X-Staff-Reception-Key":KEY}
            assert client.get(path, headers=auth).status_code==503
            os.environ["STAFF_RECEPTION_STATUS_ENABLED"] = "true"
            assert client.get(path).status_code==401
            assert client.get(path, headers={**auth,"x-real-ip":"192.0.2.1"}).status_code==404
            response=client.get(path,headers=auth)
            assert response.status_code==200
            assert response.headers["Cache-Control"]=="no-store"
            assert "private" not in response.text
            os.environ["STAFF_PAYROLL_API_KEY"] = KEY
            assert client.get(path,headers=auth).status_code==503
        with TestClient(app,client=("192.0.2.1",50000)) as client:
            assert client.get(path,headers={"X-Staff-Reception-Key":KEY}).status_code==404
