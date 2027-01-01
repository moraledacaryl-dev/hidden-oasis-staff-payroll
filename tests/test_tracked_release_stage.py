"""Exercise the canonical copy/build block offline. Never run deployment or activation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / 'scripts/deploy_production.sh').read_text()
HELPER = 'scripts/stage_tracked_release.py'


class StageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo = root / 'repo'
        self.repo.mkdir()
        self.runtime = root / 'runtime'
        (self.runtime / 'releases').mkdir(parents=True)
        self.env = dict(PATH=os.environ['PATH'], HOME=str(root), GIT_CONFIG_NOSYSTEM='1',
                        PIP_NO_INDEX='1', PIP_DISABLE_PIP_VERSION_CHECK='1',
                        npm_config_offline='true', npm_config_audit='false')
        self.run_ok('git', 'init', '-q')
        self.write(HELPER, (ROOT / HELPER).read_text())
        self.write('.gitignore', '.env.local\n*.bak\nnode_modules/\n.next/\n.venv-api/\ndata/*.db\n')
        for name in ('api/main.py', 'scripts/schema_release_gate.py', 'scripts/activate_staged_release.sh', 'data/.gitkeep',
                     'requirements-api.txt', 'apps/web/next-env.d.ts'):
            self.write(name, '')
        package = {'name': 'fictional', 'version': '1.0.0',
                   'dependencies': {'fixture': 'file:fixture'}}
        self.write('apps/web/package.json', json.dumps({
            **package, 'scripts': {'build': 'node build.js'}}))
        self.write('apps/web/fixture/package.json', '{"name":"fixture","version":"1.0.0"}')
        self.write('apps/web/package-lock.json', json.dumps({
            'lockfileVersion': 3, 'packages': {
                '': package, 'fixture': {'version': '1.0.0'},
                'node_modules/fixture': {'resolved': 'fixture', 'link': True}}}))
        self.write('apps/web/build.js', """
            const fs = require('fs');
            require('fixture/package.json');
            fs.mkdirSync('.next/standalone', {recursive:true});
            fs.mkdirSync('.next/static');
            fs.writeFileSync('.next/standalone/server.js', 'fixture');
        """)
        self.pin()
        for name in ('.env.local', 'old.bak', 'apps/web/node_modules/old.bak',
                     'apps/web/.next/old.bak', '.venv-api/old.bak', 'data/fictional.db'):
            self.write(name, 'fixture')
        self.assertEqual(self.run_ok('git', 'status', '--porcelain'), '')

    def write(self, name, value):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def pin(self):
        self.run_ok('git', 'add', '-A')
        self.run_ok('git', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                    'commit', '-qm', 'fixture')
        self.commit, self.tree = self.run_ok('git', 'rev-parse', 'HEAD', 'HEAD^{tree}').split()
        self.stage = self.runtime / 'releases' / self.commit

    def run_ok(self, *args, error=None):
        result = subprocess.run(args, cwd=self.repo, env=self.env, text=True, capture_output=True)
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        return result.stdout

    def helper(self, action='prepare', **kwargs):
        self.run_ok(sys.executable, '-I', HELPER, action, self.runtime, self.commit, self.tree, **kwargs)

    def build(self, **kwargs):
        # Only the subshell function. Never source the installer, APP_ENV or backup code.
        start = SCRIPT.index('build_tracked_release() (')
        end = SCRIPT.index('\nbuild_tracked_release\n', start)
        block = SCRIPT[start:end]
        self.assertNotIn('activate_staged_release', block)
        self.env.update(APP_ROOT=str(self.repo), CURRENT_COMMIT=self.commit, RELEASE_DIR=str(self.stage),
                        RUNTIME_BASE=str(self.runtime), STAFF_APPROVED_TREE=self.tree)
        self.run_ok('bash', '-euo', 'pipefail', '-c', block + '\nbuild_tracked_release', **kwargs)

    def test_disposable_build_and_classification(self):
        self.build()
        self.assertFalse(list(self.stage.rglob('*.bak')))
        self.assertFalse((self.stage / '.env.local').exists())
        self.assertEqual(list((self.stage / 'data').iterdir()), [])
        self.assertTrue((self.stage / '.venv-api/bin/pip').is_file())
        for name, error in (('unexpected.bak', 'STAGE_UNKNOWN_EXTRA_FILE'),
                            ('apps/web/.next/fixture.db', 'STAGE_POSSIBLE_DATA_OR_SECRET')):
            path = self.stage / name
            path.touch()
            self.helper('verify', error=error)
            path.unlink()
        template = self.stage / '.venv-api/bin/activate'
        template.chmod(0o666)
        self.helper('verify', error='World-writable stage entry')
        template.chmod(0o640)
        link = self.stage / 'apps/web/.next/external'
        link.symlink_to(self.repo)
        self.helper('verify', error='External stage symlink')
        link.unlink()
        lock = self.stage / 'apps/web/package-lock.json'
        lock.write_text('changed')
        self.helper('verify', error='Tracked source changed')
        lock.unlink()
        self.helper('verify', error='Tracked source missing')

    def test_existing_and_dangling_stage_rejected(self):
        self.stage.symlink_to(self.runtime / 'absent')
        self.helper(error='FileExistsError')
        self.stage.unlink()
        self.stage.mkdir()
        (self.stage / 'keep').touch()
        self.helper(error='FileExistsError')
        self.assertTrue((self.stage / 'keep').exists())

    def test_wrong_pins_and_dirty_checkout(self):
        for commit, tree in [('1' * 40, self.tree), (self.commit, '2' * 40)]:
            self.run_ok(sys.executable, '-I', HELPER, 'prepare', self.runtime, commit, tree,
                        error='Approved source mismatch')
        self.write('requirements-api.txt', 'changed')
        self.helper(error='CalledProcessError')
        self.assertFalse(self.stage.exists())

    def test_source_symlink_rejected(self):
        (self.repo / 'link').symlink_to('api/main.py')
        self.pin()
        self.helper(error='Unsupported source entry')

    def test_missing_lockfile_rejected(self):
        (self.repo / 'apps/web/package-lock.json').unlink()
        self.pin()
        self.helper(error='Required release inputs missing')

    def test_build_failure_cannot_reuse_stage(self):
        self.write('apps/web/build.js', "throw Error('fictional failure')")
        self.pin()
        self.build(error='fictional failure')
        self.helper(error='FileExistsError')
        self.assertFalse((self.runtime / 'current').exists())

    def test_incomplete_upload_package_stops_before_staging(self):
        start = SCRIPT.index('echo "Creating pre-deploy database backup..."')
        end = SCRIPT.index('echo "Running source validation..."', start)
        self.env['SOURCE_PYTHON'] = sys.executable
        self.write('scripts/backup_database.py', 'print("fictional database backup")')
        report = dict(encrypted=True, bytes=42, missing_attachment_paths=['fixture'])
        self.write('scripts/backup_package.py', f'print({json.dumps(report)!r})')
        self.env['STAFF_PAYROLL_BACKUP_KEY'] = 'fictional-only'
        self.run_ok('bash', '-euo', 'pipefail', '-c', 'load_production_environment() { :; }\n' + SCRIPT[start:end],
                    error='Encrypted database and upload package incomplete')

    def test_nonempty_data_and_symlink_parent_rejected(self):
        self.write('data/.gitkeep', 'fixture')
        self.pin()
        self.helper(error='Nonempty data placeholder')
        self.write('data/.gitkeep', '')
        self.pin()
        alias = self.runtime.parent / 'alias'
        alias.symlink_to(self.runtime, target_is_directory=True)
        self.runtime = alias
        self.helper(error='Unsafe release parent')
