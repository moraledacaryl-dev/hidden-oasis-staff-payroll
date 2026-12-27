import re
import unittest
from pathlib import Path


EXPECTED = {
    "owner": [
        "/",
        "/schedule",
        "/schedule/import",
        "/schedule/requests",
        "/attendance",
        "/attendance/review",
        "/staff",
        "/performance-reviews",
        "/hr",
        "/cash-advances",
        "/cutoff",
        "/payroll",
        "/payroll/benefits",
        "/payroll/holidays",
        "/payroll/runs",
        "/payslips",
        "/reports",
        "/controls",
        "/backup",
        "/settings",
        "/settings/security",
        "/settings/password"
    ],
    "supervisor": [
        "/",
        "/schedule",
        "/schedule/import",
        "/schedule/requests",
        "/attendance",
        "/attendance/review",
        "/staff",
        "/performance-reviews",
        "/hr",
        "/cash-advances",
        "/cutoff",
        "/payroll/benefits",
        "/payslips",
        "/reports/operations",
        "/settings/security",
        "/settings/password"
    ],
    "payroll": [
        "/",
        "/schedule",
        "/schedule/import",
        "/schedule/requests",
        "/staff",
        "/hr",
        "/cash-advances",
        "/cutoff",
        "/payroll",
        "/payroll/benefits",
        "/payroll/holidays",
        "/payroll/runs",
        "/payslips",
        "/reports",
        "/controls",
        "/settings/security",
        "/settings/password"
    ],
    "staff": [
        "/me",
        "/settings/security",
        "/settings/password"
    ]
}


class SidebarRoleRouteParityTests(unittest.TestCase):
    def test_all_four_role_route_sets_remain_exact(self):
        path = Path(__file__).resolve().parents[1] / "apps/web/lib/navigation.ts"
        text = path.read_text()
        route_roles = re.findall(r'href:\s*"([^"]+)",\s*label:\s*"[^"]+",\s*roles:\s*\[([^\]]*)\]', text)
        self.assertTrue(route_roles)
        for role, expected in EXPECTED.items():
            roles = [route for route, listed in route_roles if role in re.findall(r'"([^"]+)"', listed)]
            self.assertEqual(sorted(roles), sorted(expected), role)
