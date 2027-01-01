from __future__ import annotations

import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import Depends
from fastapi.testclient import TestClient

from api.main import build_app
from api.security import require_api_key, session_reference, sign_payload, verify_token
from core.auth import hash_password
from core.db import get_conn, init_db, now_iso


class SessionLogoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "fictional.sqlite"
        self.env = patch.dict(os.environ, {
            "STAFF_PAYROLL_DB_PATH": str(self.path),
            "STAFF_PAYROLL_API_KEY": "fictional-api-key",
            "STAFF_PAYROLL_SESSION_SECRET": "fictional-session-secret",
            "STAFF_PAYROLL_REQUIRE_PRIVILEGED_MFA": "false",
        })
        self.env.start()
        conn = get_conn(self.path)
        try:
            init_db(conn)
            self.users = {}
            for role in ["Staff", "Owner"]:
                self.users[role] = conn.execute(
                    """INSERT INTO app_users(display_name,role,active,password_hash,must_change_password,
                       session_version,created_at) VALUES(?,?,1,?,0,1,?)""",
                    (f"Fictional {role}", role, hash_password("FictionalPassword123"), now_iso()),
                ).lastrowid
            conn.commit()
        finally:
            conn.close()
        app = build_app()

        @app.get("/api/v1/fixture-key-only", dependencies=[Depends(require_api_key)])
        def fixture_key_only():
            return {"ok": True}

        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.tmp.cleanup()

    def headers(self, token=None):
        return {"X-API-Key": "fictional-api-key"} | ({"Authorization": f"Bearer {token}"} if token else {})

    def login(self, role="Staff"):
        result = self.client.post("/api/v1/auth/login", headers=self.headers(), json={
            "display_name": f"Fictional {role}", "password": "FictionalPassword123",
        })
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["access_token"]

    def logout(self, token, expected=None, owner_token=None):
        reference = expected or session_reference(verify_token(token, allow_expired=True))
        return self.client.post("/api/v1/auth/logout", headers=self.headers(token),
                                json={"expected_session": reference, "owner_token": owner_token})

    def me(self, token):
        return self.client.get("/api/v1/auth/me", headers=self.headers(token))

    def fixture_token(self, role="Staff", **extra):
        return sign_payload({"sub": self.users[role], "role": role.lower(), "sv": 1,
                             "jti": secrets.token_urlsafe(32), "exp": int(time.time()) + 3600} | extra)

    def test_logout_revokes_exact_bearer_without_revoking_another_login(self):
        one, two = self.login(), self.login()
        self.assertNotEqual(one, two)
        reference = self.me(one).json()["user"]["session_reference"]
        self.assertEqual(reference, session_reference(verify_token(one)))
        self.assertEqual(self.logout(one, reference).json(), {"ok": True, "revoked": True})
        self.assertEqual(self.me(one).status_code, 401)
        self.assertEqual(self.me(two).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/fixture-key-only", headers=self.headers(one)).status_code, 401)
        self.assertEqual(self.client.get("/api/v1/fixture-key-only", headers=self.headers()).status_code, 200)
        self.assertEqual(self.logout(one, reference).status_code, 200)
        conn = get_conn(self.path)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM revoked_sessions").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT session_version FROM app_users WHERE id=?", (self.users["Staff"],)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM payroll_runs").fetchone()[0], 0)
        finally:
            conn.close()

    def test_stale_actor_session_reference_cannot_revoke_next_employee(self):
        staff, owner = self.login(), self.login("Owner")
        self.assertEqual(self.logout(owner, session_reference(verify_token(staff))).status_code, 409)
        self.assertEqual(self.me(staff).status_code, 200)
        self.assertEqual(self.me(owner).status_code, 200)

    def test_owner_view_logout_only_revokes_presented_view_and_parent(self):
        owner, unrelated_owner = self.login("Owner"), self.login("Owner")
        real_staff = self.login()
        parent = verify_token(owner)
        view = self.fixture_token(imp_by=self.users["Owner"], imp_sv=1,
                                  parent_session=session_reference(parent), parent_exp=parent["exp"])
        self.assertEqual(self.me(view).status_code, 200)
        self.assertEqual(self.logout(view, owner_token=unrelated_owner).status_code, 409)
        self.assertEqual(self.me(view).status_code, 200)
        self.assertEqual(self.logout(view, owner_token=owner).status_code, 200)
        for token in [view, owner]:
            self.assertEqual(self.me(token).status_code, 401)
        for token in [real_staff, unrelated_owner]:
            self.assertEqual(self.me(token).status_code, 200)

    def test_parent_logout_revokes_only_its_related_view(self):
        owner = self.login("Owner")
        parent = verify_token(owner)
        view = self.fixture_token(imp_by=self.users["Owner"], imp_sv=1,
                                  parent_session=session_reference(parent), parent_exp=parent["exp"])
        self.assertEqual(self.logout(owner).status_code, 200)
        self.assertEqual(self.me(view).status_code, 401)
        self.assertEqual(self.me(self.login()).status_code, 200)

    def test_expired_or_already_revoked_logout_is_idempotent_and_wrong_signatures_denied(self):
        expired = self.fixture_token(exp=int(time.time()) - 2)
        self.assertEqual(self.me(expired).status_code, 401)
        self.assertEqual(self.logout(expired).status_code, 200)
        response = self.client.post("/api/v1/auth/logout", headers=self.headers("bogus.invalid"),
                                    json={"expected_session": "a" * 64})
        self.assertEqual(response.status_code, 401)

    def test_temporary_password_session_may_logout_without_changing_password(self):
        conn = get_conn(self.path)
        try:
            conn.execute("UPDATE app_users SET must_change_password=1,password_change_enforced=1 WHERE id=?",
                         (self.users["Staff"],))
            conn.commit()
        finally:
            conn.close()
        token = self.fixture_token()
        self.assertEqual(self.me(token).status_code, 200)
        self.assertEqual(self.logout(token).status_code, 200)
        self.assertEqual(self.me(token).status_code, 401)

    def test_storage_unavailable_fails_closed(self):
        token = self.login()
        conn = get_conn(self.path)
        try:
            conn.execute("DROP TABLE revoked_sessions")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(self.me(token).status_code, 503)
        # A missing schema is an error, not an implicit no-op success.
        with TestClient(self.client.app, raise_server_exceptions=False) as failing:
            response = failing.post("/api/v1/auth/logout", headers=self.headers(token),
                                    json={"expected_session": session_reference(verify_token(token))})
            self.assertGreaterEqual(response.status_code, 500)
            self.assertNotIn('"revoked":true', response.text)


if __name__ == "__main__":
    unittest.main()
