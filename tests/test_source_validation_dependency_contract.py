import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SourceValidationDependencyContract(unittest.TestCase):
    def test_ci_and_source_validation_share_test_dependencies(self):
        req = (ROOT / "requirements-test.txt").read_text()
        pins = [line for line in req.splitlines() if line.startswith("httpx2==")]
        self.assertEqual(len(pins), 1)
        self.assertIn("-r requirements-api.txt", req)
        self.assertNotIn("httpx2", (ROOT / "requirements-api.txt").read_text())
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        deploy = (ROOT / "scripts/deploy_production.sh").read_text()
        self.assertIn("pip install --disable-pip-version-check -r requirements-test.txt", ci)
        self.assertIn('"$SOURCE_PIP" install -r requirements-test.txt', deploy)
        self.assertIn('"$RELEASE_DIR/.venv-api/bin/pip" install -r "$RELEASE_DIR/requirements-api.txt"', deploy)
        self.assertIn("-W error::UserWarning -m unittest discover -v", ci)
        self.assertIn("-W error::UserWarning -m unittest discover -v", deploy)
