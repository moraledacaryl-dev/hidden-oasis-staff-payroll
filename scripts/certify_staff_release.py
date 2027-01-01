"""Exact Staff release request gate; run only in trusted main workflow jobs."""
from __future__ import annotations
import json
import os
import re
import subprocess
from pathlib import Path

SHA = re.compile(r'[a-f0-9]{40}\Z')
REQUEST = re.compile(r'\.github/deploy-requests/staff-production-[A-Za-z0-9_-]+\.json\Z')


def need(condition, message):
    if not condition:
        raise ValueError(message)


def git(*args):
    return subprocess.check_output(['git', '--no-replace-objects', *args], text=True).strip()


def certify(env, *, refresh=True, runs=None):
    event, run = env.get('EVENT_NAME'), env.get('RUN_SHA', '')
    need(env.get('GITHUB_REF') == 'refs/heads/main' and SHA.fullmatch(run), 'Main release run required')
    need(git('rev-parse', 'HEAD') == run, 'Workflow checkout does not match exact run SHA')
    if refresh:
        # Checkout uses fetch-depth 0; do not accept a stale branch tip.
        git('fetch', '--no-tags', 'origin', '+refs/heads/main:refs/remotes/origin/main')
    need(git('rev-parse', 'origin/main') == run, 'Main advanced: recertify the new release')
    request = ''
    if event == 'workflow_dispatch':
        release, tree = env.get('RELEASE_INPUT', ''), env.get('TREE_INPUT', '')
        need(release == run, 'Manual release must be exact current main')
    elif event == 'push':
        release = env.get('BEFORE_SHA', '')
        need(SHA.fullmatch(release) and git('rev-parse', run+'^') == release, 'Release request must be a single direct child of the certified main')
        changes = git('diff', '--name-status', release, run).splitlines()
        need(len(changes) == 1 and changes[0].startswith('A\t'), 'Release request may add only one request file, no app changes')
        request = changes[0][2:]
        need(REQUEST.fullmatch(request), 'Invalid release request file')
        path=Path(request)
        need(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4096, 'Invalid release request file')
        obj=json.loads(path.read_text())
        need(obj.get('release_sha') == release and obj.get('target_environment') == 'production', 'Request subject does not match exact certified main')
        tree=obj.get('release_tree', '')
    else:
        raise ValueError('Unsupported release event')
    need(isinstance(tree, str) and SHA.fullmatch(release) and SHA.fullmatch(tree), 'Explicit full commit and tree required')
    need(git('rev-parse', release+'^{tree}') == tree, 'Approved source tree differs')
    if runs is None:
        repo=env.get('GH_REPO','')
        need(re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo), 'Invalid repository')
        raw=subprocess.check_output(['gh','api',f'repos/{repo}/actions/workflows/ci.yml/runs?head_sha={release}&event=push&per_page=100'],text=True)
        runs=json.loads(raw).get('workflow_runs',[])
    exact=[v for v in runs if v.get('head_sha') == release and v.get('head_branch') == 'main'
           and v.get('event') == 'push' and v.get('status') == 'completed' and v.get('conclusion') == 'success']
    need(exact, 'No successful exact main-push verification')
    return {'release_sha':release,'release_tree':tree,'request_sha':run,'request_file':request}


def main():
    try:
        result=certify(os.environ)
        with open(os.environ['GITHUB_OUTPUT'],'a') as out:
            for name,value in result.items(): out.write(f'{name}={value}\n')
        print('Exact Staff main release commit and independent tree certified')
    except (ValueError, KeyError, subprocess.CalledProcessError, OSError) as exc:
        print('Staff release certification failed:',str(exc))
        raise SystemExit(1)

if __name__ == '__main__':
    main()
