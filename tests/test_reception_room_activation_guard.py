"""Targeted tests for production activation ordering and failure handling."""

import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/activate_reception_room_list_20261227.py"


class RoomActivationTests(unittest.TestCase):
    def setUp(self):
        self.scope = runpy.run_path(str(SCRIPT))
        self.main = self.scope["main"]

    def simulate(self, fail=False):
        events = []
        links = {"1": "11", "2": "12", "3": "13"}
        envs = {app: {} for app in ("accounting", "operations", "staff", "pos")}
        keys = {"mirror": "existing-key"}

        def verify_runtime(_, active, __, settings):
            events.append(("flags", tuple(sorted(active))))
            self.assertEqual(set(settings), {"accounting", "operations"})
            self.assertFalse(any(name.endswith("_KEY") for entries in settings.values() for name in entries))
            return envs, keys

        def validate_ops(_, count):
            events.append(("projection", count))
            if count and fail:
                raise self.scope["Guard"]("SIMULATED_FINAL_PROJECTION_FAILURE")

        with patch.dict(self.main.__globals__, {
            "signal": type("Signals", (), {"signal": staticmethod(lambda *_: None), "SIGTERM": 1, "SIGINT": 2, "SIG_IGN": None}),
            "os": type("OS", (), {"geteuid": staticmethod(lambda: 0)}),
            "actual_env": lambda _: {"ENVIRONMENT": "production", "STAFF_PAYROLL_ENV": "production"},
            "db_scope": lambda *_: ("ops", "staff"),
            "approved_scope": lambda *_: links,
            "owner_account": lambda _: 4,
            "runtime_guard": verify_runtime,
            "verify_list": lambda key, active: events.append(("list", key, active)) or ({"rows": 11} if active else None),
            "validate_ops": validate_ops,
            "command": lambda *args: "/etc/hiddenoasis/operations.env /etc/hiddenoasis/accounting-backend.env",
            "private_file": lambda _: (b"", None),
            "proposed_body": lambda *args: b"new",
            "store_backups": lambda _: ("backup", {}),
            "write_state": lambda *args: None,
            "install": lambda app, *_: events.append(("install", app)),
            "restart": lambda app: events.append(("restart", app)),
            "rollback": lambda touched, *_: events.append(("rollback", tuple(touched))),
        }):
            if fail:
                with self.assertRaisesRegex(self.scope["Guard"], "SIMULATED_FINAL_PROJECTION_FAILURE"):
                    self.main()
            else:
                self.main()
        return events

    def test_accounting_is_verified_before_operations_is_enabled(self):
        events = self.simulate()
        self.assertLess(events.index(("restart", "accounting")), events.index(("list", "existing-key", True)))
        self.assertLess(events.index(("list", "existing-key", True)), events.index(("install", "operations")))
        self.assertEqual(events[-1], ("projection", 11))

    def test_final_projection_failure_requests_rollback_of_both_files(self):
        events = self.simulate(fail=True)
        self.assertEqual(events[-1], ("rollback", ("accounting", "operations")))
