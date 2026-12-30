"""Materialize and verify an approved Staff source tree. Never activate or clean up."""
import argparse
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile

GENERATED = ('.venv-api/', 'apps/web/node_modules/', 'apps/web/.next/', '.pytest_cache/')
EMPTY = ('data', 'uploads', 'backups', 'storage', 'db', 'backend/data', 'backend/uploads')
REQUIRED = {'requirements-api.txt', 'apps/web/package.json', 'apps/web/package-lock.json',
            'api/main.py', 'scripts/schema_release_gate.py', 'scripts/activate_staged_release.sh'}


def need(ok, label):
    if not ok:
        raise ValueError(label)


def git(*args):
    return subprocess.check_output(['git', '--no-replace-objects', *args])


def manifest(commit, tree):
    need(re.fullmatch('[0-9a-f]{40}', commit) and re.fullmatch('[0-9a-f]{40}', tree),
         'Full approved commit and tree required')
    need(git('rev-parse', 'HEAD', 'HEAD^{tree}').decode().splitlines() == [commit, tree],
         'Approved source mismatch')
    git('diff', '--quiet', '--no-ext-diff', commit, '--')
    files = {}
    for entry in git('ls-tree', '-rz', tree).split(b'\0')[:-1]:
        meta, name = entry.decode().split('\t', 1)
        mode, kind, oid = meta.split()
        path = Path(name)
        need((mode, kind) == ('100644', 'blob') and not path.is_absolute()
             and '..' not in path.parts and '.git' not in path.parts and str(path) == name,
             'Unsupported source entry')
        if name == 'data/.gitkeep':
            need(git('cat-file', '-s', oid) == b'0\n', 'Nonempty data placeholder')
            continue
        need(not name.startswith(GENERATED) and not any(d in path.parents or path == d
             for d in map(Path, EMPTY)), 'Tracked runtime artifact')
        files[name] = oid
    need(REQUIRED <= files.keys(), 'Required release inputs missing')
    return files


def entries(stage):
    def fail(error):
        raise error

    yield stage
    for folder, dirs, names in os.walk(stage, followlinks=False, onerror=fail):
        for name in dirs + names:
            yield Path(folder) / name


def verify(stage, files, built):
    seen = set()
    device = stage.parent.stat().st_dev
    need(stage.is_dir() and not stage.is_symlink(), 'Invalid release directory')
    for path in entries(stage):
        info = path.lstat()
        rel = path.relative_to(stage).as_posix()
        need(info.st_uid == os.geteuid() and info.st_dev == device, 'Stage owner/device mismatch')
        if stat.S_ISLNK(info.st_mode):
            target = path.resolve(strict=True)
            python = rel.startswith('.venv-api/bin/python') and re.fullmatch(
                r'/usr/(?:local/)?bin/python3(?:\.[0-9]+)?', str(target))
            need(target.is_relative_to(stage) or python, 'External stage symlink')
        else:
            need(not info.st_mode & 0o002, 'World-writable stage entry')
            if stat.S_ISDIR(info.st_mode):
                continue
            need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'Invalid stage file')
        if rel in files:
            need(stat.S_ISREG(info.st_mode), 'Tracked file replaced')
            blob = b'blob %d\0' % info.st_size + path.read_bytes()
            need(hashlib.sha1(blob, usedforsecurity=False).hexdigest() == files[rel],
                 'Tracked source changed')
            seen.add(rel)
            continue
        # Same generated-file boundary as the protected v4 classifier.
        need(built and (rel.startswith(GENERATED)
             or rel in ('apps/web/next-env.d.ts', 'apps/web/tsconfig.tsbuildinfo')
             or ('__pycache__' in path.relative_to(stage).parts and rel.endswith(('.pyc', '.pyo')))),
             'STAGE_UNKNOWN_EXTRA_FILE')
        if not rel.startswith(('.venv-api/', 'apps/web/node_modules/')):
            low = path.name.lower()
            need(not (low == '.env' or low.startswith('.env.') or low.endswith(
                ('.sqlite', '.sqlite3', '.db', '.dump', '.fernet', '.pem', '.key', '.p12', '.pfx'))),
                'STAGE_POSSIBLE_DATA_OR_SECRET')
    need(seen == files.keys(), 'Tracked source missing')
    for name in EMPTY:
        path = stage / name
        need(not path.is_symlink() and (not path.exists() or
             (path.is_dir() and next(path.iterdir(), None) is None)), 'Runtime data in stage')
    if built:
        need((stage / 'data').is_dir(), 'Missing empty data directory')
        for name in ('apps/web/.next/cache', 'apps/web/.next/standalone',
                     'apps/web/.next/standalone/.next/static', '.venv-api/bin'):
            directory = stage / name
            need(directory.is_dir() and directory.resolve() == directory, 'Invalid runtime directory')
        need((stage / 'apps/web/.next/standalone/server.js').is_file(), 'Missing web server')
        need(os.access(stage / '.venv-api/bin/python', os.X_OK), 'Missing runtime interpreter')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare', 'verify'])
    parser.add_argument('runtime', type=Path)
    parser.add_argument('commit')
    parser.add_argument('tree')
    args = parser.parse_args()
    files = manifest(args.commit, args.tree)
    runtime = args.runtime
    releases = runtime / 'releases'
    for directory in (runtime, releases):
        info = directory.lstat()
        need(directory.resolve(strict=True) == directory and stat.S_ISDIR(info.st_mode)
             and info.st_uid == os.geteuid() and not info.st_mode & 0o022
             and info.st_dev == runtime.stat().st_dev, 'Unsafe release parent')
    stage = releases / args.commit
    if args.action == 'prepare':
        stage.mkdir(mode=0o750)  # Exclusive, including dangling links. Never reuse a failed stage.
        with tarfile.open(fileobj=io.BytesIO(git('archive', '--format=tar', args.commit))) as archive:
            for item in archive:
                if item.isdir():
                    continue
                if item.name == 'data/.gitkeep' and item.isfile() and item.size == 0:
                    continue
                need(item.isfile() and item.name in files, 'Unexpected archive entry')
                target = stage / item.name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as stream:
                    stream.write(archive.extractfile(item).read())
    verify(stage, files, args.action == 'verify')
    print(f'Verified {len(files)} tracked Staff files ({args.action})')


if __name__ == '__main__':
    main()
