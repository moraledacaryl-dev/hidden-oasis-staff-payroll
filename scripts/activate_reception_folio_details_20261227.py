"""Activate additive Accounting folio details for the already-approved existing private audience."""
import contextlib
import hashlib
import fcntl
import json
import os
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request
from urllib.error import HTTPError

PINS = {
    "pos": "d68cc26b9648131562afd5a746b198164e8f4d5f",
    "accounting": "72166dccd3c5f24d29e379d45ad1c27beae816e3",
    "staff": "1d62c678c475f104889f809b526a31a4e098ceaa",
    "operations": "470a0faaefdea5150203b8da8a4023e29108b915",
    "inventory": "2981f7f73160302638201df3f7574c234989f5aa",
}
PROPERTY = "253718"
APPROVED = [
    ("061faa41e77bb29a8e8c2817d9d4f4f078d6a4942b3542d2da23917084eed228", "1894732274100ef7375472f0c691eced10bd4738e4d7840a8f0d7e0e9e19864f"),
    ("ef569dc010e0aa1783c5d2169c61a3b7c5c60a98c7ff56e183c80fbe33d748f6", "b6645a4000bcc4fdd795293c627c91a7bdd4a8de52e0272bb9f53e26c6573b97"),
    ("f39ba31e01a0ae8b4af30a55c9dc72a08963745a90a461ae1033854dcd11d3a6", "6e1f3da6cf8847b5c2ced23d0fa63272e6cd630dabe13b73f1d2666b0cb1444d"),
]
UNITS = {
    "pos": ("pos-backend.service", Path("/etc/hiddenoasis/pos-backend.env")),
    "accounting": ("accounting-backend.service", Path("/etc/hiddenoasis/accounting-backend.env")),
    "staff": ("staff-payroll-api.service", Path("/etc/hiddenoasis/staff-payroll.env")),
    "operations": ("operations-backend.service", Path("/etc/hiddenoasis/operations.env")),
}
SCHEMAS = {
    "accounting": ("hiddenoasis_erp_live", "0020_breakfast_preselection"),
    "pos": ("hiddenoasis_pos_live", "0017_breakfast_drink_task"),
    "inventory": ("hiddenoasis_inventory_live", "0042_request_departments"),
}
LIST_PATH = "/api/integrations/reception/booking-mirror-list"
LIST_URL = "http://127.0.0.1:8000" + LIST_PATH
PUBLIC_LIST_URL = "https://accounting.hiddenoasis.app" + LIST_PATH
LIST_HEADER = "X-Reception-Booking-Key"
ACCOUNTING_FLAG = "ACCOUNTING_RECEPTION_FOLIO_DETAILS_ENABLED"
OPS_FLAG = "RECEPTION_ACCOUNTING_FOLIO_DETAILS_ENABLED"
OWNER_FLAG = "RECEPTION_ACCOUNTING_BOOKING_MIRROR_OWNER_ENABLED"
OPS_PROPERTY = "RECEPTION_ACCOUNTING_BOOKING_MIRROR_PROPERTY_ID"
OWNER_ID = "RECEPTION_ACCOUNTING_BOOKING_MIRROR_OWNER_USER_ID"
OPS_URL = "RECEPTION_ACCOUNTING_BOOKING_MIRROR_LIST_URL"
OWNER_EMAIL_SHA256 = "1be0d9e5b8c025f2948a150dda8314b7fa6e951962d4df128913d3706ec12c5e"
OFF = {"", "false", "0", "no", "off"}
SOURCE_ROUTES = [
    ("pos", "http://127.0.0.1:8100/api/kitchen/operations-summary", "https://pos.hiddenoasis.app/api/kitchen/operations-summary", "X-POS-Reception-Key", "pos"),
    ("staff", "http://127.0.0.1:8001/api/v1/integrations/reception/staffing", "https://staff.hiddenoasis.app/api/v1/integrations/reception/staffing", "X-Staff-Reception-Key", "staff"),
    ("drawer", "http://127.0.0.1:8000/api/integrations/reception/daily-drawer-summary", "https://accounting.hiddenoasis.app/api/integrations/reception/daily-drawer-summary", "X-Reception-Cash-Key", "drawer"),
    ("mirror", "http://127.0.0.1:8000/api/integrations/reception/booking-source-evidence", "https://accounting.hiddenoasis.app/api/integrations/reception/booking-source-evidence", "X-Reception-Booking-Key", "mirror"),
]
HELD = {
    "pos": ("POS_RECEPTION_BREAKFAST_PLANS_ENABLED", "POS_BREAKFAST_PRESELECTION_ENABLED"),
    "accounting": ("ACCOUNTING_RECEPTION_CASH_ENABLED", "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_ENABLED", "ACCOUNTING_BREAKFAST_PRESELECTION_ENABLED"),
    "staff": (),
    "operations": ("RECEPTION_ACCOUNTING_CASH_ENABLED", "RECEPTION_ACCOUNTING_BOOKING_SCHEDULE_ENABLED",
                   "RECEPTION_BREAKFAST_PLANS_ENABLED", "RECEPTION_WORK_SESSIONS_ENABLED",
                   "RECEPTION_PHYSICAL_CASH_ENABLED", "RECEPTION_PHYSICAL_CASH_CAPTURE_AUTHORITY",
                   "NEXT_PUBLIC_RECEPTION_ACCOUNTING_LINK_ENABLED"),
}
HOLD_KEYS = {
    "accounting": ("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN", "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY"),
    "operations": ("RECEPTION_ACCOUNTING_BOOKING_SCHEDULE_KEY",),
}
PRIVATE_BACKUP = Path("/var/backups/hiddenoasis/reception-folio-details-activation")
OPS_BACKEND = Path("/opt/operations-command-center/current/backend")
class Guard(RuntimeError):
    pass

def need(ok, label):
    if not ok:
        raise Guard(label)

def command(*args, stdin=None, env=None, cwd=None, timeout=60):
    p = subprocess.run(args, input=stdin, text=True, capture_output=True, env=env, cwd=cwd, timeout=timeout)
    if p.returncode:
        # Never surface raw tool output (could contain environment, staff or financial data).
        raise Guard("SERVER_COMMAND_FAILED")
    return p.stdout.strip()

def actual_env(unit):
    pid = int(command("systemctl", "show", unit, "--property=MainPID", "--value"))
    need(pid > 0, "SERVICE_NOT_RUNNING")
    out = {}
    for entry in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
        key, sep, value = entry.partition(b"=")
        if not sep:
            continue
        key = key.decode("utf-8")
        need(key not in out, "DUPLICATE_RUNTIME_ENV")
        out[key] = value.decode("utf-8")
    return out

def pg(db, query):
    need(bool(re.fullmatch(r"[A-Za-z0-9_]{1,63}", db)), "UNVERIFIED_DB_NAME")
    sql = "BEGIN READ ONLY; SET LOCAL statement_timeout='20s'; " + query + "; ROLLBACK;"
    return json.loads(command("sudo","-u","postgres","psql","-X","-q","-v","ON_ERROR_STOP=1","-d",db,"-At",stdin=sql,timeout=30))

def db_scope(oe, se):
    url = urlsplit(oe.get("DATABASE_URL", ""))
    need(url.scheme in {"postgresql","postgresql+psycopg","postgresql+psycopg2","postgres"} and url.hostname in {None,"127.0.0.1","localhost","::1"}, "OPS_DB_NOT_VERIFIED_LOCAL")
    need(url.path and re.fullmatch(r"[A-Za-z0-9_]{1,63}",url.path.lstrip("/")), "OPS_DB_NAME_INVALID")
    staffdb = Path(se.get("STAFF_PAYROLL_DB_PATH","")).resolve(strict=True)
    worker = actual_env("hiddenoasis-staff-integration-worker.service")
    need(staffdb.is_file() and staffdb == Path(worker.get("STAFF_PAYROLL_DB_PATH","")).resolve(strict=True), "STAFF_DB_SCOPE_MISMATCH")
    return url.path.lstrip("/"), staffdb

def fingerprint(value):
    return hashlib.sha256(" ".join(str(value or "").casefold().split()).encode()).hexdigest()

def approved_scope(opsdb, staffdb):
    # Same exact-full-name owner-approved crosswalk diagnostic #308. Aliases
    # are ambiguity detectors only: all three actual full named logins matched.
    rows = pg(opsdb, """SELECT COALESCE(json_agg(json_build_object('id',u.id,'name',u.name,'named_login',u.email IS NOT NULL AND length(trim(u.email))>0 AND u.password_hash IS NOT NULL)),'[]'::json) FROM users u WHERE u.is_active AND (
            EXISTS(SELECT 1 FROM departments d WHERE d.id=u.department_id AND d.name='Front Desk')
            OR EXISTS(SELECT 1 FROM user_departments ud JOIN departments d ON d.id=ud.department_id WHERE ud.user_id=u.id AND d.name='Front Desk'))""")
    with sqlite3.connect("file:"+quote(str(staffdb),safe="/")+"?mode=ro",uri=True,timeout=10) as con:
        con.execute("PRAGMA query_only=ON"); con.execute("BEGIN")
        staff = list(con.execute("SELECT id,full_name,department FROM employees WHERE status IN ('Active','Probationary','Regular')"))
        links = {}
        used_staff = set()
        for full, alias in APPROVED:
            employees = [r for r in staff if fingerprint(r[1]) == full and str(r[2]).strip().casefold() in {"front desk","frontdesk","reception"}]
            exact = [r for r in rows if fingerprint(r["name"]) == full and r["named_login"]]
            alias_rows = [r for r in rows if fingerprint(r["name"]) == alias and r["named_login"]]
            need(len(employees) == len(exact) == 1 and not alias_rows, "APPROVED_FULL_NAME_AMBIGUOUS")
            uid, eid = exact[0]["id"], employees[0][0]
            need(type(uid) is int and 0 < uid < 2**31 and type(eid) is int and 0 < eid < 2**63, "CANONICAL_ID_RANGE")
            need(str(uid) not in links and eid not in used_staff, "AMBIGUOUS_OWNER_CROSSWALK")
            links[str(uid)] = str(eid)
            used_staff.add(eid)
        need(len(links) == len(used_staff) == 3, "OWNER_SCOPE_NOT_EXACT")
        return links

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
opener = build_opener(ProxyHandler({}), NoRedirect())
def request(url, headers=None, json_body=False, limit=65536):
    try:
        with opener.open(Request(url,headers=headers or {},method="GET"),timeout=10) as r:
            body = r.read(limit+1) if json_body else None
            need(body is None or len(body) <= limit, "BODY_TOO_LARGE")
            return r.status, json.loads(body) if body is not None else None, r.headers.get("Cache-Control","")
    except HTTPError as e:
        # Don't read exception body or print response.
        return e.code, None, ""
    except Guard:
        raise
    except Exception:
        raise Guard("HTTP_REQUEST_FAILED") from None

def releases():
    need(all(re.fullmatch(r"[0-9a-f]{40}",v) for v in PINS.values()), "UNFILLED_RELEASE_PIN")
    live = {
        "operations":Path("/opt/operations-command-center/current").resolve().name,
        "accounting":Path("/opt/accounting-current").resolve().name,
        "pos":command("git","-C","/opt/pos-cloud-online","rev-parse","HEAD"),
        "staff":Path("/opt/hiddenoasis/staff-payroll/current").resolve().name,
        "inventory":command("git","-C","/opt/inventory-procurement-online","rev-parse","HEAD"),
    }
    need(live == PINS, "LIVE_RELEASE_PIN_MISMATCH")
    for unit,_ in UNITS.values():
        need(command("systemctl","is-active",unit) == "active", "SOURCE_SERVICE_NOT_ACTIVE")

def health():
    releases()
    for url in (
        "http://127.0.0.1:8000/healthz",
        "http://127.0.0.1:8100/readyz",
        "http://127.0.0.1:8100/readyz/integrations",
        "http://127.0.0.1:8001/health",
        "http://127.0.0.1:8200/api/readyz",
        "http://127.0.0.1:8300/api/v1/ready",
    ):
        need(request(url)[0] == 200, "HEALTH_GATE_FAILED")
    for url, key in (("http://127.0.0.1:8100/readyz","sales_ready"),("http://127.0.0.1:8100/readyz/integrations","integrations_ready")):
        status, payload, _ = request(url,json_body=True)
        need(status==200 and isinstance(payload,dict) and payload.get(key) is True,"POS_READINESS_GATE_FAILED")
    s, data, _ = request("http://127.0.0.1:8200/api/readyz", json_body=True)
    need(s == 200 and isinstance(data,dict) and data.get("ready") is True and data.get("release_sha") == PINS["operations"], "OPS_READINESS_PIN_MISMATCH")

def wait_health(url):
    for _ in range(30):
        try:
            if request(url)[0] == 200:
                return
        except Guard:
            pass
        time.sleep(2)
    raise Guard("RESTART_HEALTH_FAILED")

def off(runtime, app):
    for name in HELD[app]:
        need(runtime.get(name,"").strip().lower() in {"","false","0","no","off"}, "HELD_FEATURE_NOT_DISABLED")
    for name in HOLD_KEYS.get(app,()):
        need(not runtime.get(name,"").strip(), "DIRECT_SCHEDULE_KEY_PRESENT")

def private_file(path):
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not stat.S_IMODE(info.st_mode)&0o027,
         "ENV_NOT_ROOT_PROTECTED")
    fd = os.open(path, os.O_RDONLY|os.O_NOFOLLOW)
    try:
        checked = os.fstat(fd)
        need((checked.st_ino,checked.st_dev)==(info.st_ino,info.st_dev),"ENV_CHANGED_WHILE_OPENING")
        with os.fdopen(fd,"rb",closefd=False) as f:
            body=f.read(1024*1024+1)
        need(len(body)<=1024*1024,"ENV_TOO_LARGE")
        return body, info
    finally:
        os.close(fd)

def safe_dir(parent):
    # Existing shared backup directory may be present; root-private leaf required.
    if not parent.exists():
        parent.mkdir(mode=0o700,parents=False)
    s=parent.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o700,
         "BACKUP_DIRECTORY_UNSAFE")

def fsync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)

def atomic(path,data,mode,uid,gid):
    fd,tmp=tempfile.mkstemp(prefix=".reception-atomic-",dir=path.parent)
    try:
        os.fchown(fd,uid,gid); os.fchmod(fd,mode)
        with os.fdopen(fd,"wb",closefd=False) as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.close(fd);fd=None
        os.replace(tmp,path)
        fsync_dir(path.parent)
    finally:
        if fd is not None: os.close(fd)
        if os.path.exists(tmp): os.unlink(tmp)

def store_backups(originals):
    if not PRIVATE_BACKUP.parent.exists():
        PRIVATE_BACKUP.parent.mkdir(mode=0o700,parents=True)
    parent_info=PRIVATE_BACKUP.parent.lstat()
    need(stat.S_ISDIR(parent_info.st_mode) and parent_info.st_uid==0 and not stat.S_IMODE(parent_info.st_mode)&0o022,"BACKUP_PARENT_UNSAFE")
    safe_dir(PRIVATE_BACKUP)
    backup=Path(tempfile.mkdtemp(prefix="activation-",dir=PRIVATE_BACKUP))
    safe_dir(backup)
    state={"state":"prepared","files":{}}
    for app,(body,meta) in originals.items():
        backupfile=backup/(app+".original")
        fd=os.open(backupfile,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as f:
            f.write(body);f.flush();os.fsync(f.fileno())
        state["files"][app]={"path":str(UNITS[app][1]),"mode":stat.S_IMODE(meta.st_mode),"uid":meta.st_uid,"gid":meta.st_gid,"sha256":hashlib.sha256(body).hexdigest()}
        need(backupfile.read_bytes()==body,"BACKUP_READBACK_FAILED")
    write_state(backup,state,"prepared")
    return backup,state

def write_state(backup,state,phase):
    state["state"]=phase
    atomic(backup/"journal.json",json.dumps(state,sort_keys=True).encode()+b"\n",0o600,0,0)

def restart(app):
    command("systemctl","restart",UNITS[app][0],timeout=90)
    urls={"pos":"http://127.0.0.1:8100/readyz","staff":"http://127.0.0.1:8001/health",
          "accounting":"http://127.0.0.1:8000/healthz","operations":"http://127.0.0.1:8200/api/readyz"}
    wait_health(urls[app])


FOUR_FLAGS = {
    "pos": ("POS_RECEPTION_", {"POS_RECEPTION_SUMMARY_ENABLED"}),
    "staff": ("STAFF_RECEPTION_", {"STAFF_RECEPTION_STATUS_ENABLED"}),
    "accounting": ("ACCOUNTING_RECEPTION_", {"ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED",
                                              "ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_ENABLED",
                                              "ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED"}),
    "operations": ("RECEPTION_", {"RECEPTION_POS_SUMMARY_ENABLED", "RECEPTION_STAFFING_ENABLED",
                                    "RECEPTION_ACCOUNTING_DRAWER_SUMMARY_ENABLED",
                                    "RECEPTION_ACCOUNTING_BOOKINGS_EVIDENCE_ENABLED",
                                    "RECEPTION_ACCOUNTING_BOOKING_MIRROR_LIST_ENABLED",
                                    "RECEPTION_ACCOUNTING_BOOKING_MIRROR_OWNER_ENABLED"}),
}
SCOPE_IDS = (
    "RECEPTION_POS_SUMMARY_USER_IDS", "RECEPTION_STAFFING_USER_IDS",
    "RECEPTION_ACCOUNTING_DRAWER_SUMMARY_USER_IDS", "RECEPTION_ACCOUNTING_BOOKINGS_EVIDENCE_USER_IDS",
)
KEY_PAIRS = {
    "pos": ("pos", "POS_RECEPTION_SUMMARY_KEY", "RECEPTION_POS_SUMMARY_KEY"),
    "staff": ("staff", "STAFF_RECEPTION_STATUS_KEY", "RECEPTION_STAFFING_KEY"),
    "drawer": ("accounting", "ACCOUNTING_RECEPTION_CASH_KEY", "RECEPTION_ACCOUNTING_CASH_KEY"),
    "mirror": ("accounting", "ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", "RECEPTION_ACCOUNTING_BOOKINGS_EVIDENCE_KEY"),
}


def owner_account(opsdb):
    candidates = pg(opsdb, """SELECT COALESCE(json_agg(json_build_object(
        'id', id, 'email', lower(trim(email)),
        'eligible', is_active AND role='owner' AND length(trim(password_hash))>0
    )), '[]'::json) FROM users WHERE email IS NOT NULL""")
    rows = [row for row in candidates if hashlib.sha256(row["email"].encode()).hexdigest() == OWNER_EMAIL_SHA256]
    need(len(rows) == 1 and rows[0]["eligible"] is True, "EXACT_OWNER_ACCOUNT_UNVERIFIED")
    uid = rows[0]["id"]
    need(type(uid) is int and 0 < uid < 2**31, "EXACT_OWNER_ACCOUNT_UNVERIFIED")
    return uid


def runtime_guard(links, enabled, opsdb, settings):
    health()
    for db, expected in (*SCHEMAS.values(), (opsdb, "0024_reception_cash_observation")):
        revision = pg(db, "SELECT json_agg(version_num) FROM alembic_version")
        need(revision == [expected], "LIVE_SCHEMA_PIN_MISMATCH")
    envs = {app: actual_env(unit) for app, (unit, _) in UNITS.items()}
    for app, (prefix, required) in FOUR_FLAGS.items():
        runtime = envs[app]
        permitted = required | {key for key in settings.get(app, {}) if key.endswith("_ENABLED") and app in enabled}
        need(all(runtime.get(key) == "true" for key in permitted), "REQUIRED_PANEL_FLAG_NOT_ENABLED")
        need(all(value.strip().lower() in OFF for key, value in runtime.items()
                 if key.startswith(prefix) and key.endswith("_ENABLED") and key not in permitted),
             "UNEXPECTED_RECEPTION_FLAG")
        off(runtime, app)
        if app in enabled:
            need(all(runtime.get(k) == v for k, v in settings[app].items()), "ACTIVATION_RUNTIME_CONFIG_MISMATCH")
    ops = envs["operations"]
    need(envs["accounting"].get("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID") == PROPERTY, "BOOKING_PROPERTY_MISMATCH")
    need(ops.get(OPS_PROPERTY)==PROPERTY and ops.get(OPS_URL)==LIST_URL and
         ops.get(OWNER_FLAG)=="true" and ops.get(OWNER_ID)==str(owner_account(opsdb)),
         "EXISTING_ROOM_LIST_SCOPE_MISMATCH")
    need(json.loads(ops.get("RECEPTION_STAFF_EMPLOYEE_LINKS_JSON", "{}")) == links, "EXISTING_CROSSWALK_MISMATCH")
    for field in SCOPE_IDS:
        ids = [part.strip() for part in ops.get(field, "").split(",")]
        need(len(ids) == 3 and set(ids) == set(links), "EXISTING_NAMED_SCOPE_MISMATCH")
    keys = {}
    for label, (app, source, receiver) in KEY_PAIRS.items():
        key = envs[app].get(source, "")
        need(len(key) >= 32 and key == ops.get(receiver) and re.fullmatch(r"[!-~]+", key), "EXISTING_SOURCE_KEY_MISMATCH")
        keys[label] = key
    need(len(set(keys.values())) == len(keys), "EXISTING_SOURCE_KEY_NOT_DISTINCT")
    for label, local, public, header, keyid in SOURCE_ROUTES:
        need(request(public)[0] == 404 and request(local)[0] == 401, "EXISTING_SOURCE_DENIAL_FAILED")
        need(request(local, {header: keys[keyid], "X-Forwarded-For": "127.0.0.1"})[0] == 404,
             "EXISTING_SOURCE_FORWARD_DENIAL_FAILED")
        status, payload, cc = request(local, {header: keys[keyid]}, json_body=True, limit=131072)
        need(status == 200 and isinstance(payload, dict) and "no-store" in cc.lower(), "EXISTING_SOURCE_READ_FAILED")
    breakfast = "http://127.0.0.1:8100/api/kitchen/operations-breakfast-plans"
    need(request(breakfast)[0] == 401, "POS_BREAKFAST_AUTH_DENIAL_FAILED")
    state, data, _ = request(breakfast, {"X-POS-Reception-Key": keys["pos"]}, json_body=True)
    need(state == 200 and isinstance(data, dict) and len(data.get("days", [])) == 2
         and all(row.get("state") == "disabled" for row in data["days"]), "POS_BREAKFAST_NOT_HELD")
    need(request("https://operations.hiddenoasis.app/api/reception")[0] == 401, "PUBLIC_RECEPTION_AUTH_FAILED")
    need(request("https://operations.hiddenoasis.app/reception")[0] == 200, "RECEPTION_PAGE_UNREACHABLE")
    return envs, keys


def verify_list(key, active):
    # The original room list remains active throughout; only additive local
    # Accounting ledger fields are separately enabled.
    need(request(LIST_URL)[0] == 401, "LIST_MISSING_KEY_DENIAL_FAILED")
    need(request(LIST_URL, {LIST_HEADER: "invalid-reception-key"})[0] == 401, "LIST_WRONG_KEY_DENIAL_FAILED")
    need(request(PUBLIC_LIST_URL)[0] == 404, "LIST_PUBLIC_ROUTE_EXPOSED")
    for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
        need(request(LIST_URL, {LIST_HEADER: key, header: "127.0.0.1"})[0] == 404, "LIST_FORWARDED_ROUTE_EXPOSED")
    status, result, cc = request(LIST_URL, {LIST_HEADER: key}, json_body=True, limit=131072)
    need(status == 200 and isinstance(result, dict) and "no-store" in cc.lower(), "LIST_AUTHORIZED_READ_FAILED")
    day = datetime.now(ZoneInfo("Asia/Manila")).date().isoformat()
    need(result.get("property_id") == PROPERTY and result.get("business_date") == day and
         result.get("coverage") == "partial_booking_mirror" and result.get("complete_manifest_verified") is False,
         "LIST_PROPERTY_DATE_OR_COVERAGE_MISMATCH")
    rows = result.get("rows")
    need(isinstance(rows, list) and 0 < len(rows) <= 100, "LIST_NO_LIVE_BOOKING_EVIDENCE")
    allowed = {"guest_name", "guest_count", "room_name", "unit_name", "arrival", "departure",
               "schedule", "mirrored_at", "mirrored_balance_php"}
    if active:
        allowed |= {"accounting_booking_ref","accounting_status","accounting_folio_balance_php"}
    counts = {"arrival": 0, "checkout": 0, "overnight": 0}
    stamps = []
    for row in rows:
        need(isinstance(row, dict) and set(row) == allowed, "LIST_UNEXPECTED_FIELDS")
        need(row["schedule"] in counts and row["arrival"] <= day <= row["departure"], "LIST_SCHEDULE_INVALID")
        need(isinstance(row["mirrored_at"], str) and len(row["mirrored_at"]) <= 40, "LIST_SYNC_EVIDENCE_MISSING")
        try:
            stamp = datetime.fromisoformat(row["mirrored_at"])
            need(stamp.tzinfo is not None and stamp <= datetime.now(timezone.utc), "LIST_SYNC_EVIDENCE_INVALID")
            stamps.append(stamp)
        except ValueError as exc:
            raise Guard("LIST_SYNC_EVIDENCE_INVALID") from exc
        if active:
            need(isinstance(row["accounting_booking_ref"],str) and re.fullmatch(r"BOOK-[1-9][0-9]{0,15}", row["accounting_booking_ref"]), "FOLIO_BOOKING_REFERENCE_INVALID")
            need(row["accounting_status"] in (None,"confirmed","checked_in","checked_out"), "FOLIO_ACCOUNTING_STATUS_INVALID")
            bal=row["accounting_folio_balance_php"]
            need(bal is None or isinstance(bal,str) and re.fullmatch(r"-?[0-9]{1,7}\.[0-9]{2}",bal), "FOLIO_ACCOUNTING_BALANCE_INVALID")
        counts[row["schedule"]] += 1
    need(any(row["guest_name"] and row["guest_count"] is not None and row["room_name"] for row in rows),
         "LIST_NAMED_MAPPED_CANARY_MISSING")
    if active:
        need(any(row["accounting_folio_balance_php"] is not None for row in rows),"FOLIO_NO_VERIFIED_LIVE_BALANCE")
    return {"day": day, "property": PROPERTY, "rows": len(rows), **counts,
            "guest_names_available": sum(bool(row["guest_name"]) for row in rows),
            "guest_counts_available": sum(row["guest_count"] is not None for row in rows),
            "mapped_room_labels_available": sum(bool(row["room_name"]) for row in rows),
            "physical_units_verified": sum(row["unit_name"] is not None for row in rows),
            "beds24_php_balances_verified": sum(row["mirrored_balance_php"] is not None for row in rows),
            "accounting_php_folio_balances_verified": sum(row.get("accounting_folio_balance_php") is not None for row in rows),
            "accounting_recorded_checkins": sum(row.get("accounting_status")=="checked_in" for row in rows),
            "accounting_recorded_checkouts": sum(row.get("accounting_status")=="checked_out" for row in rows),
            "latest_successful_mirror_at": max(stamps).astimezone(timezone.utc).isoformat()}

def proposed_body(body, settings, runtime):
    text = body.decode("utf-8")
    for key, value in settings.items():
        need(re.fullmatch(r"[A-Z][A-Z0-9_]*", key) and re.fullmatch(r"[A-Za-z0-9_:/.-]+", value),
             "INVALID_ACTIVATION_SETTING")
        pattern = rf"(?m)^[ \t]*(?:export[ \t]+)?{key}[ \t]*=[ \t]*([^\r\n]*)$"
        matches = list(re.finditer(pattern, text))
        if matches:
            match = matches[0]
            old = match.group(1).strip()
            need(len(matches) == 1 and key.endswith("_ENABLED") and old.strip("'\"").lower() in OFF
                 and runtime.get(key, "").strip().lower() in OFF and "\\" not in old and "#" not in old,
                 "ACTIVATION_TARGET_ALREADY_CONFIGURED")
            text = text[:match.start()] + f"{key}='{value}'" + text[match.end():]
        else:
            need(key not in runtime, "ACTIVATION_SETTING_FROM_DIFFERENT_FILE")
            text += f"\n{key}='{value}'\n"
    return text.encode("utf-8")


def install(app, originals, proposals):
    path = UNITS[app][1]
    body, meta = originals[app]
    current, current_meta = private_file(path)
    need(current == body and (meta.st_dev, meta.st_ino) == (current_meta.st_dev, current_meta.st_ino),
         "ENV_CHANGED_BEFORE_INSTALL")
    atomic(path, proposals[app], stat.S_IMODE(meta.st_mode), meta.st_uid, meta.st_gid)
    need(private_file(path)[0] == proposals[app], "ENV_INSTALL_VERIFICATION_FAILED")


def rollback(touched, originals, proposals, backup, journal, links, opsdb, keys):
    ok = True
    for app in reversed(touched):
        try:
            path = UNITS[app][1]
            original, meta = originals[app]
            saved = (backup / (app + ".original")).read_bytes()
            need(saved == original, "ROLLBACK_BACKUP_MISMATCH")
            current, _ = private_file(path)
            need(current in (original, proposals[app]), "ROLLBACK_CONCURRENT_FILE_EDIT")
            if current != original:
                atomic(path, original, stat.S_IMODE(meta.st_mode), meta.st_uid, meta.st_gid)
            restart(app)
        except Exception:
            ok = False
    try:
        restored,_=runtime_guard(links, set(), opsdb, {})
        verify_list(keys["mirror"], False)
        validate_ops(restored["operations"],0)
    except Exception:
        ok = False
    write_state(backup, journal, "rolled_back" if ok else "rollback_requires_manual_recovery")
    print("RECEPTION_FOLIO_DETAILS_ROLLBACK=" + ("VERIFIED" if ok else "NEEDS_MANUAL_RECOVERY"), flush=True)

OPS_VALIDATE = r"""
import hashlib,json,os
from sqlalchemy import select,text
from app.database import SessionLocal
from app import models
from app.routers.reception import reception
from app.services.reception_source_identity import canonical_staff_id,verified_employee_scope
from app.services.reception_booking_mirror_list import booking_mirror_list
from app.user_dto import current_user
links=verified_employee_scope(os.environ.get("RECEPTION_STAFF_EMPLOYEE_LINKS_JSON",""))
if not (len(links)==3):
    raise RuntimeError("PROJECTION_CROSSWALK_FAILED")
with SessionLocal() as db:
    db.execute(text("SET TRANSACTION READ ONLY"))
    try:
        owner_id=int(os.environ.get("RECEPTION_ACCOUNTING_BOOKING_MIRROR_OWNER_USER_ID", "0"))
        expected=int(os.environ["RECEPTION_VALIDATION_EXPECTED_ROWS"])
        named=set(map(int,links))
        pending_password_changes=0
        def known(bookings):
            if not (isinstance(bookings,dict) and bookings.get("coverage")=="partial_booking_mirror"
                    and bookings.get("complete_manifest_verified") is False
                    and isinstance(bookings.get("rows"),list) and 0<len(bookings["rows"])<=100):
                return False
            details={"accounting_booking_ref","accounting_status","accounting_folio_balance_php"}
            base={"guest_name","guest_count","room_name","unit_name","arrival","departure","schedule","mirrored_at","mirrored_balance_php"}
            rows=bookings["rows"]
            if expected:
                return all(set(row)==base|details for row in rows) and any(row.get("accounting_folio_balance_php") is not None for row in rows)
            return all(set(row)==base for row in rows)
        for uid,eid in links.items():
            u=db.get(models.User,int(uid))
            if not (u is not None and canonical_staff_id(db,int(uid))==eid):
                raise RuntimeError("PROJECTION_CANONICAL_ID_FAILED")
            p=reception(user=u,db=db)
            account=current_user(db,u)
            primary=next((dep.name for dep in account.departments if dep.id==account.primary_department_id),None)
            if primary != "Front Desk" or str(u.role).lower() in {"owner","admin","manager"}:
                raise RuntimeError("NAMED_RECEPTION_LANDING_FAILED")
            # This check evaluates authorization after sign-in. The separate HTTP
            # session boundary still blocks dashboard reads until the password changes.
            pending_password_changes += int(account.must_change_password)
            if not known(p.get("booking_mirror_list")):
                raise RuntimeError("NAMED_RECEPTION_LIST_PROJECTION_FAILED")
            d=p.get("accounting_drawer_summary"); m=p.get("booking_source_evidence")
            k=p.get("pos_summary"); s=p.get("staffing")
            if not (isinstance(d,dict) and d.get("currency")=="PHP" and d.get("reconciliation_status") in {"missing","open","counted","reviewed","discrepancy_flagged","reversed","closed","ambiguous","unavailable"}):
                raise RuntimeError("PROJECTION_DRAWER_FAILED")
            if not (isinstance(m,dict) and m.get("coverage")=="partial_mirror_evidence" and m.get("complete_manifest_verified") is False and m.get("latest_linked_successful_mirror_at")):
                raise RuntimeError("PROJECTION_BOOKING_EVIDENCE_FAILED")
            if not (isinstance(k,dict) and set(k.get("stations",{}))=={"kitchen","cafe","bar","unclassified"} and k.get("breakfast_drinks",{}).get("state")=="disabled"):
                raise RuntimeError("PROJECTION_POS_FAILED")
            if not (isinstance(s,dict) and s.get("schedule",{}).get("state") in {"published","partial","unavailable"} and s.get("attendance",{}).get("physical_presence_verified") is False):
                raise RuntimeError("PROJECTION_STAFFING_FAILED")
            b=p.get("bookings",{})
            if not (b.get("property_scope_only") is True and b.get("arrivals") is None and b.get("checkouts") is None):
                raise RuntimeError("PROJECTION_LEGACY_COUNTS_FAILED")
            if not (p.get("booking_schedule") is None and p.get("pending_breakfast") is None and p.get("work_session") is None and p.get("physical_cash") is None):
                raise RuntimeError("PROJECTION_HELD_FEATURE_FAILED")
        owner=db.get(models.User,owner_id)
        if not (owner and owner.is_active and owner.role=="owner" and
                             hashlib.sha256((owner.email or "").strip().lower().encode()).hexdigest()==os.environ["RECEPTION_VALIDATION_OWNER_FINGERPRINT"] and
                             known(reception(user=owner,db=db).get("booking_mirror_list"))):
            raise RuntimeError("EXACT_OWNER_PROJECTION_FAILED")
        others=db.scalars(select(models.User.id).where(~models.User.id.in_(named | {owner_id}))).all()
        if not others or any(booking_mirror_list(db,uid) is not None for uid in others):
            raise RuntimeError("UNAPPROVED_ACCOUNT_PROJECTION_PRESENT")
    finally:
        db.rollback()
print("EXACT_PROJECTION_VALIDATION_PASS:" + str(pending_password_changes))
"""

def validate_ops(env, expected):
    # Child env values never emitted and never supplied in command-line arguments.
    need((OPS_BACKEND/".venv/bin/python").is_file(),"OPS_VENV_MISSING")
    result = subprocess.run(
        [str(OPS_BACKEND/".venv/bin/python"), "-B", "-E", "-c", OPS_VALIDATE],
        env={**env, "RECEPTION_VALIDATION_EXPECTED_ROWS": str(expected),
             "RECEPTION_VALIDATION_OWNER_FINGERPRINT": OWNER_EMAIL_SHA256},
        cwd=OPS_BACKEND, text=True, capture_output=True, timeout=90,
    )
    if result.returncode:
        last = result.stderr.strip().splitlines()[-1:] or [""]
        # Accept only labels literally present in the reviewed child program.
        labels = set(re.findall(r'raise RuntimeError\("([A-Z_]+)"\)', OPS_VALIDATE))
        prefix = "RuntimeError: "
        if last[0].startswith(prefix) and last[0][len(prefix):] in labels:
            raise Guard(last[0][len(prefix):])
        error_types = {"AttributeError", "HTTPException", "ImportError", "ModuleNotFoundError", "NameError",
                       "OperationalError", "ProgrammingError", "TypeError", "ValidationError", "ValueError"}
        kind = last[0].split(":", 1)[0].split(".")[-1]
        raise Guard("OPS_PROJECTION_ERROR_" + (kind.upper() if kind in error_types else "UNCLASSIFIED"))
    status = re.fullmatch(r"EXACT_PROJECTION_VALIDATION_PASS:([0-3])", result.stdout.strip())
    need(status is not None, "PROJECTION_VALIDATION_FAILED")
    print("RECEPTION_NAMED_PASSWORD_CHANGES_PENDING=" + status.group(1), flush=True)


ACCOUNTING_PARITY = "import json,os,re\nfrom sqlalchemy import text\nfrom app.db.database import SessionLocal\nfrom app.models.entities import Booking\nfrom app.api.reception_booking_source import booking_mirror_list\nfrom app.api.dashboard import _booking_work_item\nwith SessionLocal() as db:\n    db.execute(text(\"SET TRANSACTION READ ONLY\"))\n    try:\n        response=booking_mirror_list(x_reception_booking_key=os.environ[\"ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY\"],db=db)\n        if response.status_code!=200: raise RuntimeError(\"SOURCE_PARITY_READ_FAILED\")\n        rows=json.loads(response.body)[\"rows\"]\n        verified=0\n        for row in rows:\n            balance=row.get(\"accounting_folio_balance_php\")\n            if balance is None: continue\n            ref=row[\"accounting_booking_ref\"]\n            if not re.fullmatch(r\"BOOK-[1-9][0-9]{0,15}\",ref): raise RuntimeError(\"SOURCE_PARITY_REFERENCE_INVALID\")\n            booking=db.get(Booking,int(ref.split(\"-\")[1]))\n            if booking is None or len(booking.folios)!=1 or not booking.folios[0].lines: raise RuntimeError(\"SOURCE_PARITY_FOLIO_AMBIGUOUS\")\n            dashboard=_booking_work_item(booking)\n            if f\"{dashboard['folio_balance']:.2f}\"!=balance: raise RuntimeError(\"SOURCE_PARITY_BALANCE_MISMATCH\")\n            verified+=1\n        if verified==0: raise RuntimeError(\"SOURCE_PARITY_NO_VERIFIED_BALANCE\")\n    finally:\n        db.rollback()\nprint(\"ACCOUNTING_FOLIO_DASHBOARD_PARITY:\"+str(verified))\n"

def validate_accounting_parity(env):
    backend=Path("/opt/accounting-current/backend")
    result=subprocess.run([str(backend/".venv/bin/python"),"-B","-E","-c",ACCOUNTING_PARITY],
                          env=env,cwd=backend,text=True,capture_output=True,timeout=90)
    status=re.fullmatch(r"ACCOUNTING_FOLIO_DASHBOARD_PARITY:([1-9][0-9]{0,2})",result.stdout.strip())
    need(result.returncode==0 and status is not None,"ACCOUNTING_FOLIO_DASHBOARD_PARITY_FAILED")
    print("ACCOUNTING_FOLIO_DASHBOARD_PARITY_VERIFIED_ROWS="+status.group(1),flush=True)


def main(preflight=False):
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    need(os.geteuid() == 0, "SERVER_ROOT_REQUIRED")
    print("RECEPTION_FOLIO_DETAILS_CHECK=PRODUCTION_DATABASE_SCOPE", flush=True)
    ops_env, staff_env = (actual_env(UNITS[app][0]) for app in ("operations", "staff"))
    need(ops_env.get("ENVIRONMENT", "").lower() == "production" and
         staff_env.get("STAFF_PAYROLL_ENV", "").lower() == "production", "PRODUCTION_SCOPE_UNVERIFIED")
    opsdb, staffdb = db_scope(ops_env, staff_env)
    print("RECEPTION_FOLIO_DETAILS_CHECK=NAMED_ACCOUNTS_AND_EXACT_OWNER", flush=True)
    links = approved_scope(opsdb, staffdb)
    owner = owner_account(opsdb)
    need(str(owner) not in links, "OWNER_AND_NAMED_SCOPE_OVERLAP")
    config = {
        "accounting": {ACCOUNTING_FLAG: "true"},
        "operations": {OPS_FLAG: "true"},
    }
    print("RECEPTION_FOLIO_DETAILS_CHECK=LIVE_PINS_AND_FOUR_SOURCE_GUARDS", flush=True)
    baseline, keys = runtime_guard(links, set(), opsdb, config)
    verify_list(keys["mirror"], False)
    print("RECEPTION_FOLIO_DETAILS_CHECK=DEFAULT_OFF_PRODUCTION_PROJECTIONS", flush=True)
    validate_ops(baseline["operations"], 0)
    if preflight:
        # Read-only subprocess-local candidate: no service env file or
        # running process is changed. Prove current ledger parity before
        # asking the owner to authorize the real feature flags.
        validate_accounting_parity({**baseline["accounting"], ACCOUNTING_FLAG:"true"})
        print("RECEPTION_FOLIO_DETAILS_READ_ONLY_PREFLIGHT_VERIFIED=true", flush=True)
        return
    originals = {}
    proposals = {}
    for app in config:
        unit, path = UNITS[app]
        paths = command("systemctl", "show", unit, "--property=EnvironmentFiles", "--value")
        need(re.search(r"(?<!\S)" + re.escape(str(path)) + r"(?=\s|$)", paths) is not None, "SERVICE_ENVFILE_MISMATCH")
        originals[app] = private_file(path)
        proposals[app] = proposed_body(originals[app][0], config[app], baseline[app])
    backup, journal = store_backups(originals)
    print("RECEPTION_FOLIO_DETAILS_CONFIG_BACKUP_VERIFIED=true", flush=True)

    def verify_runtime(enabled):
        active_env, active_keys = runtime_guard(links, enabled, opsdb, config)
        need(active_keys == keys, "EXISTING_SOURCE_KEYS_CHANGED")
        need(approved_scope(opsdb, staffdb) == links and owner_account(opsdb) == owner, "APPROVED_AUDIENCE_CHANGED")
        for app, before in baseline.items():
            old = {k: v for k, v in before.items() if k not in config.get(app, {}) and
                   (k.startswith(FOUR_FLAGS[app][0]) or k == "DATABASE_URL")}
            after = {k: v for k, v in active_env[app].items() if k not in config.get(app, {}) and
                     (k.startswith(FOUR_FLAGS[app][0]) or k == "DATABASE_URL")}
            need(old == after, "EXISTING_CONFIG_CHANGED")
        return active_env

    touched = []
    try:
        for app in ("accounting", "operations"):
            write_state(backup, journal, "activating_" + app)
            touched.append(app)
            install(app, originals, proposals)
            restart(app)
            active_env = verify_runtime(set(touched))
            aggregate = verify_list(keys["mirror"], True)
            validate_accounting_parity(active_env["accounting"])
            validate_ops(active_env["operations"], 1 if app == "operations" else 0)
            if app == "accounting":
                print("RECEPTION_ACCOUNTING_PRIVATE_ROOM_LIST_VERIFIED=true", flush=True)
        write_state(backup, journal, "activated_and_verified")
        print("RECEPTION_FOLIO_DETAILS_LIVE=" + json.dumps(aggregate, sort_keys=True), flush=True)
        print("RECEPTION_FOLIO_DETAILS_SCOPE=named_front_desk:3,exact_owner:1,others_denied", flush=True)
        print("RECEPTION_FOLIO_DETAILS_EXISTING_FIVE_PANELS_VERIFIED=true", flush=True)
        print("RECEPTION_FOLIO_DETAILS_HELD_FEATURES_DISABLED=true", flush=True)
        for app, sha in PINS.items():
            print("RECEPTION_FOLIO_DETAILS_VERSION=" + app + ":" + sha, flush=True)
    except BaseException:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        rollback(touched, originals, proposals, backup, journal, links, opsdb, keys)
        raise


def interrupt(signum, frame):
    raise Guard("ACTIVATION_INTERRUPTED")

if __name__=="__main__":
    try:
        # Wrapper also holds the shared cross-app lock. Respect service locks
        # from previous exact Accounting and POS/Operations release wrappers.
        with contextlib.ExitStack() as stack:
            for name in ("/run/operations-command-center.deploy.lock",
                         "/run/lock/hiddenoasis-scoped-integrations.lock",
                         "/run/hiddenoasis-accounting-release/deployment.lock"):
                parent=Path(name).parent
                need(parent.is_dir() and parent.stat().st_uid==0,"LOCK_PARENT_INVALID")
                fd=os.open(name,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
                stack.callback(os.close,fd)
                try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: raise Guard("ANOTHER_RELEASE_LOCK_ACTIVE") from None
            need(sys.argv[1:] in ([], ["--preflight"]), "INVALID_ACTIVATION_COMMAND")
            main(preflight=sys.argv[1:] == ["--preflight"])
    except Guard as e:
        # Only fixed labels, never arbitrary errors or underlying exception details.
        known=re.fullmatch(r"[A-Z0-9_]+",str(e))
        print("RECEPTION_FOLIO_DETAILS_ACTIVATION_BLOCKED="+(str(e) if known else "GUARD_FAILED"),flush=True)
        sys.exit(1)
    except BaseException:
        print("RECEPTION_FOLIO_DETAILS_ACTIVATION_BLOCKED=UNEXPECTED_FAILURE",flush=True)
        sys.exit(1)
