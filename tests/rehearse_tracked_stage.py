"""Offline, disposable Staff #402 source-copy rehearsal. Run directly from repo root."""
import hashlib
import inspect
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import textwrap
import unittest

PIN = '8641084af8eb662aba3eb4259e31833e39686ba0'
GUARD = '.github/workflows/deploy-staff-privacy-protected-20261228-v4.yml'
ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = ('.git', '.venv-api', 'data', 'apps/web/node_modules', 'apps/web/.next')
IGNORED = ('.env.local', 'apps/web/.env.local', 'exports/fictional.txt',
           'payloads/fictional.txt', 'uploads/fictional.txt', 'scratch.bak')


def generated(rel):
    return (rel.startswith(('.venv-api/','apps/web/node_modules/','apps/web/.next/','.pytest_cache/')) or
            rel in ('apps/web/next-env.d.ts','apps/web/tsconfig.tsbuildinfo') or
            ('__pycache__' in Path(rel).parts and rel.endswith(('.pyc','.pyo'))))


def git(*args, cwd=ROOT, env=None):
    return subprocess.check_output(['git', '--no-replace-objects', *args], cwd=cwd, env=env)


def verify_source(stage, manifest):
    # Source phase is stricter than post-build: no generated exceptions yet.
    for path in stage.rglob('*'):
        rel = path.relative_to(stage).as_posix()
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError('NON_REGULAR_ENTRY')
        if path.is_file() and rel not in manifest:
            raise ValueError('STAGE_UNKNOWN_EXTRA_FILE')
    if any((stage / 'data').iterdir()):
        raise ValueError('STAGE_POSSIBLE_REAL_DATA_DIRECTORY')
    for rel, oid in manifest.items():
        path = stage / rel
        if not path.is_file():
            raise ValueError('MISSING_TRACKED_FILE')
        content = path.read_bytes()
        blob = b'blob %d\0' % len(content) + content
        if hashlib.sha1(blob, usedforsecurity=False).hexdigest() != oid:
            raise ValueError('STAGED_TRACKED_SOURCE_CHANGED')


def fresh_source(stage, manifest):
    stage.mkdir()  # Never reuse or clean an existing destination.
    (stage / 'data').mkdir()
    with tarfile.open(fileobj=io.BytesIO(git('archive', '--format=tar', PIN))) as archive:
        for item in archive:
            if item.isdir():
                continue
            if item.name == 'data/.gitkeep' and item.isfile() and item.size == 0:
                continue
            if (not item.isfile() or item.name not in manifest or
                    Path(item.name).is_absolute() or '..' in Path(item.name).parts):
                raise ValueError('UNEXPECTED_ARCHIVE_ENTRY')
            target = stage / item.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as out:
                out.write(archive.extractfile(item).read())
    verify_source(stage, manifest)


class TrackedStage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stage = self.root / 'fresh'
        self.manifest = {}
        for entry in git('ls-tree', '-rz', PIN).split(b'\0')[:-1]:
            info, name = entry.decode().split('\t', 1)
            mode, kind, oid = info.split()
            self.assertEqual((mode, kind), ('100644', 'blob'))
            if name.startswith('data/'):
                self.assertEqual(name, 'data/.gitkeep')
                self.assertEqual(git('cat-file', '-s', oid), b'0\n')
            else:
                self.manifest[name] = oid
        self.assertEqual(len(self.manifest), 850)
        self.assertTrue({'requirements-api.txt', 'apps/web/package-lock.json',
                         'apps/web/package.json', 'api/main.py', 'core/integration_outbox.py',
                         'scripts/activate_staged_release.sh'} <= self.manifest.keys())

    def test_checkout_tar_admits_ignored_files(self):
        source = self.root / 'checkout'
        env = dict(PATH=os.environ['PATH'], HOME=str(self.root), GIT_CONFIG_NOSYSTEM='1',
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=git('rev-parse', '--path-format=absolute',
                                                      '--git-path', 'objects').decode().strip())
        git('init', '-q', str(source), env=env)
        git('checkout', '--detach', '-q', PIN, cwd=source, env=env)
        script = (source / 'scripts/deploy_production.sh').read_text()
        guard = textwrap.dedent((source / GUARD).read_text().split("<<'PYSTAGE'\n", 1)[1].split('\n            PYSTAGE', 1)[0])
        self.assertIn('git status --porcelain', script)
        self.assertIn(inspect.getsource(generated).strip(), guard)
        self.assertIn("need(rel in tracked or generated(rel),'STAGE_UNKNOWN_EXTRA_FILE')", guard)
        options = [f'--exclude=./{name}' for name in EXCLUDED]
        command = ' '.join(script.replace('\\\n', ' ').replace("'", '').split())
        self.assertIn('tar ' + ' '.join(options) + ' -cf - . | tar -xf - -C "$RELEASE_DIR"', command)
        for name in IGNORED + ('data/fictional.db', 'apps/web/.next/fictional.js'):
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fictional fixture only')
        self.assertEqual(git('status', '--porcelain', cwd=source, env=env), b'')
        raw = subprocess.check_output(['tar', *options, '-cf', '-', '.'], cwd=source, env=env)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            files = {item.name.removeprefix('./') for item in archive if item.isfile()}
        self.assertTrue(self.manifest.keys() <= files)
        unknown = {rel for rel in files - self.manifest.keys() if not generated(rel)}
        self.assertEqual(unknown, set(IGNORED))
        fresh_source(self.stage, self.manifest)
        self.assertTrue(all(not (self.stage / name).exists() for name in IGNORED))

    def test_generated_name_cannot_override_tracked_bytes(self):
        fresh_source(self.stage, self.manifest)
        name = 'apps/web/next-env.d.ts'
        self.assertTrue(generated(name))
        self.assertIn(name, self.manifest)
        (self.stage / name).write_text('fictional build change')
        with self.assertRaisesRegex(ValueError, 'STAGED_TRACKED_SOURCE_CHANGED'):
            verify_source(self.stage, self.manifest)

    def test_reject_existing_destination(self):
        self.stage.mkdir()
        with self.assertRaises(FileExistsError):
            fresh_source(self.stage, self.manifest)

    def test_reject_mutation_missing_dependency_and_extra(self):
        fresh_source(self.stage, self.manifest)
        lock = self.stage / 'apps/web/package-lock.json'
        lock.write_text('fictional change')
        with self.assertRaisesRegex(ValueError, 'STAGED_TRACKED_SOURCE_CHANGED'):
            verify_source(self.stage, self.manifest)
        lock.unlink()
        with self.assertRaisesRegex(ValueError, 'MISSING_TRACKED_FILE'):
            verify_source(self.stage, self.manifest)
        (self.stage / 'unexpected.bak').touch()
        with self.assertRaisesRegex(ValueError, 'STAGE_UNKNOWN_EXTRA_FILE'):
            verify_source(self.stage, self.manifest)


if __name__ == '__main__':
    unittest.main(verbosity=2)
