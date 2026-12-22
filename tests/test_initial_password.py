import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from api.server import app
from api import users
from core.auth import provision_owner, hash_password
from core.db import get_conn, init_db, now_iso

class InitialPasswordTests(unittest.TestCase):
    def test_initial_staff_password_is_blocked_until_changed_and_reset_revokes_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"staff-test.sqlite"
            conn=get_conn(path); init_db(conn)
            provision_owner(conn,"Synthetic Owner","OwnerPassword1234",must_change=False)
            conn.execute("INSERT INTO app_users(display_name,role,password_hash,active,must_change_password,created_at) VALUES ('Existing Staff','Staff',?,1,1,?)",(hash_password("OldStaffPassword123"),now_iso()))
            conn.commit(); conn.close()
            with patch.dict("os.environ",{"STAFF_PAYROLL_DB_PATH":str(path),"STAFF_PAYROLL_REQUIRE_PRIVILEGED_MFA":"false","STAFF_PAYROLL_API_KEY":""}), patch.object(users,"DB_PATH",path):
                c=TestClient(app)
                def login(name,pw):
                    return c.post("/api/v1/auth/login",json={"display_name":name,"password":pw})
                def headers(response):
                    return {"Authorization":"Bearer "+response.json()["access_token"]}
                owner=headers(login("Synthetic Owner","OwnerPassword1234"))
                existing=login("Existing Staff","OldStaffPassword123")
                assert existing.json()["user"]["password_change_required"] == 0
                r=c.post("/api/v1/users",headers=owner,json={"display_name":"Synthetic Staff","role":"Staff","initial_password":"InitialPassword123"})
                assert r.status_code==200, r.text
                uid=r.json()["user"]["id"]
                initial=login("Synthetic Staff","InitialPassword123")
                assert initial.json()["user"]["password_change_required"]==1
                temp=headers(initial)
                assert c.get("/api/v1/auth/me",headers=temp).status_code==200
                assert c.get("/api/v1/meta",headers=temp).status_code==428
                assert c.get("/api/v1/me/published-self-service",headers=temp).status_code==428
                assert c.post("/api/v1/me/leave-requests",headers=temp,json={}).status_code==428
                assert c.get("/api/v1/users",headers=temp).status_code==428
                assert c.post("/api/v1/auth/change-password", headers=temp,json={"current_password":"InitialPassword123","new_password":"InitialPassword123"}).status_code==422
                r=c.post("/api/v1/auth/change-password",headers=temp,json={"current_password":"InitialPassword123","new_password":"PrivatePassword123"})
                assert r.status_code==200,r.text
                assert c.get("/api/v1/auth/me",headers=temp).status_code==401
                assert login("Synthetic Staff","InitialPassword123").status_code==401
                current=login("Synthetic Staff","PrivatePassword123")
                assert current.json()["user"]["password_change_required"]==0
                now=headers(current)
                assert c.get("/api/v1/meta",headers=now).status_code!=428
                reset=c.post(f"/api/v1/users/{uid}/reset-password",headers=owner,json={"initial_password":"ResetPassword1234"})
                assert reset.status_code==200,reset.text
                assert c.get("/api/v1/auth/me",headers=now).status_code==401
                assert login("Synthetic Staff","PrivatePassword123").status_code==401
                assert login("Synthetic Staff","ResetPassword1234").json()["user"]["password_change_required"]==1
                assert c.get("/api/v1/users",headers=owner).status_code==200
