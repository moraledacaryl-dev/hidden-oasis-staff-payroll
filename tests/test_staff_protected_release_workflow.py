"""Actual local Git/request and one-use marker rehearsal; no SSH, prod data or deployment."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from scripts.certify_staff_release import certify
from scripts.verify_predeploy_backup import verify_predeploy_backup
from core.backups import create_backup, create_backup_package, BackupVerificationError
from core.db import get_conn, init_db

ROOT=Path(__file__).resolve().parents[1]
WORKFLOW=(ROOT/'.github/workflows/deploy-staff-production.yml').read_text()
DEPLOY=(ROOT/'scripts/deploy_production.sh').read_text()


class RequestGateTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup)
        self.repo=Path(self.t.name);self.prev=Path.cwd();os.chdir(self.repo);self.addCleanup(os.chdir,self.prev)
        self.git('init','-q');self.write('fictional.txt','before');self.commit()
        self.sha=self.git('rev-parse','HEAD');self.tree=self.git('rev-parse','HEAD^{tree}')
        self.git('update-ref','refs/remotes/origin/main',self.sha)
        self.env={'GITHUB_REF':'refs/heads/main','RUN_SHA':self.sha,'EVENT_NAME':'workflow_dispatch','RELEASE_INPUT':self.sha,'TREE_INPUT':self.tree}
        self.runs=[dict(head_sha=self.sha,head_branch='main',event='push',status='completed',conclusion='success')]

    def git(self,*args): return subprocess.check_output(['git',*args],text=True).strip()
    def write(self,path,value):
        dest=Path(path);dest.parent.mkdir(parents=True,exist_ok=True);dest.write_text(value)
    def commit(self):
        self.git('add','-A');self.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')
    def result(self,env=None,runs=None): return certify(env or self.env,refresh=False,runs=self.runs if runs is None else runs)

    def test_manual_exact_main_and_tree_pass(self):
        self.assertEqual(self.result(),{'release_sha':self.sha,'release_tree':self.tree,'request_sha':self.sha,'request_file':''})

    def test_wrong_tree_or_nonmain_or_uncertified_holds(self):
        for env in ({**self.env,'TREE_INPUT':'f'*40},{**self.env,'GITHUB_REF':'refs/heads/other'},{**self.env,'RELEASE_INPUT':'1'*40}):
            with self.assertRaises(ValueError):self.result(env)
        with self.assertRaises(ValueError):self.result(runs=[{**self.runs[0],'head_branch':'other'}])
        with self.assertRaises(ValueError):self.result(runs=[])

    def make_request(self,*,extra=False,wrong=False):
        path='.github/deploy-requests/staff-production-fictional.json'
        self.write(path,json.dumps({'release_sha':self.sha,'release_tree':'f'*40 if wrong else self.tree,'target_environment':'production'}))
        if extra:self.write('fictional.txt','changed')
        self.commit();run=self.git('rev-parse','HEAD');self.git('update-ref','refs/remotes/origin/main',run)
        return {**self.env,'EVENT_NAME':'push','RUN_SHA':run,'BEFORE_SHA':self.sha},path

    def test_only_request_commit_passes(self):
        env,path=self.make_request();self.assertEqual(self.result(env),dict(release_sha=self.sha,release_tree=self.tree,request_sha=env['RUN_SHA'],request_file=path))

    def test_request_that_also_changes_source_holds(self):
        env,_=self.make_request(extra=True)
        with self.assertRaises(ValueError):self.result(env)

    def test_request_wrong_tree_holds(self):
        env,_=self.make_request(wrong=True)
        with self.assertRaises(ValueError):self.result(env)

    def test_main_advanced_while_waiting_holds(self):
        self.write('extra','new');self.commit();self.git('update-ref','refs/remotes/origin/main',self.git('rev-parse','HEAD'))
        with self.assertRaises(ValueError):self.result()


class ApprovalMarkerTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup);self.root=Path(self.t.name);self.root.chmod(0o700)
        self.sha='a'*40;self.tree='b'*40;self.run='c'*40;self.approved=self.root/(self.sha+'.approved');self.used=self.root/(self.sha+'.used')
        self.code=textwrap.dedent(WORKFLOW.split("<<'APPROVAL_PY'\n",1)[1].split('\n            APPROVAL_PY',1)[0])
        self.approved.write_text(json.dumps({'release_sha':self.sha,'release_tree':self.tree,'request_sha':self.run}));self.approved.chmod(0o600)
    def invoke(self,mode,tree=None):return subprocess.run([sys.executable,'-I','-',str(self.root),self.sha,tree or self.tree,self.run,mode],input=self.code,text=True,capture_output=True)
    def test_check_then_consume_exact_once(self):
        self.assertEqual(self.invoke('check').returncode,0);self.assertTrue(self.approved.exists());self.assertFalse(self.used.exists())
        self.assertEqual(self.invoke('consume').returncode,0);self.assertFalse(self.approved.exists());self.assertTrue(self.used.exists())
        self.assertNotEqual(self.invoke('consume').returncode,0)
    def test_wrong_tree_or_insecure_file_or_symlink_fails_without_consume(self):
        self.assertNotEqual(self.invoke('consume','f'*40).returncode,0);self.assertTrue(self.approved.exists())
        self.approved.chmod(0o644);self.assertNotEqual(self.invoke('consume').returncode,0)
        other=self.root/'other';self.approved.rename(other);other.chmod(0o600);self.approved.symlink_to(other)
        self.assertNotEqual(self.invoke('consume').returncode,0);self.assertFalse(self.used.exists())
    def test_existing_marker_not_overwritten(self):
        self.used.write_text('prior marker');self.used.chmod(0o600)
        self.assertNotEqual(self.invoke('consume').returncode,0);self.assertEqual(self.used.read_text(),'prior marker')
        self.assertTrue(self.approved.exists())


class BackupAndIsolationTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup);self.root=Path(self.t.name);self.db=self.root/'fixture.sqlite';self.backups=self.root/'backups';self.backups.mkdir()
        env={'STAFF_PAYROLL_BACKUP_DIR':str(self.backups),'STAFF_PAYROLL_BACKUP_KEY':'fictional-secret-only','STAFF_PAYROLL_OFFSITE_BACKUP_DIR':'','STAFF_PAYROLL_BACKUP_RETENTION':'3'}
        for name in ('ENDPOINT','BUCKET','ACCESS_KEY_ID','SECRET_ACCESS_KEY'):env['STAFF_PAYROLL_OFFSITE_S3_'+name]=''
        ctx=patch.dict(os.environ,env);ctx.start();self.addCleanup(ctx.stop)
        with get_conn(self.db) as conn:init_db(conn)
    def test_verified_entire_package_and_no_old_backup_prune(self):
        old=[]
        for i in range(5):
            path=self.backups/f'staff-payroll-existing-{i}.sqlite.fernet';path.write_bytes(b'fictional old retained');old.append(path)
        result=create_backup(self.db,preserve_existing=True);verify_predeploy_backup(result,expected_package=False)
        package=create_backup_package(self.db,preserve_existing=True);verify_predeploy_backup(package,expected_package=True)
        self.assertTrue(all(p.exists() for p in old))
        Path(package['path']).write_bytes(b'corrupt');self.assertRaises(BackupVerificationError,verify_predeploy_backup,package,expected_package=True)
    def test_fictional_validation_cannot_inherit_live_secrets(self):
        # Actual env invocation block extracted rather than running a deployment.
        start=DEPLOY.index('env -i PATH="$PATH" HOME="$VALIDATION_ROOT"');end=DEPLOY.index('\n# Only remove',start)
        block=DEPLOY[start:end]
        probe=self.root/'probe';probe.write_text('#!'+sys.executable+'\nimport os\nfrom pathlib import Path\nassert os.environ["STAFF_PAYROLL_ENV"]=="test"\nassert os.environ["STAFF_PAYROLL_DB_PATH"].endswith("fixture.sqlite")\nfor k in ("STAFF_PAYROLL_BACKUP_KEY","STAFF_PAYROLL_API_KEY","STAFF_PAYROLL_SESSION_SECRET","STAFF_PAYROLL_MFA_KEY","STAFF_APPROVED_COMMIT","STAFF_PAYROLL_OFFSITE_S3_SECRET_ACCESS_KEY"): assert k not in os.environ, k\nassert Path(os.environ["STAFF_UPLOAD_DIR"]).parent==Path(os.environ["HOME"])\n');probe.chmod(0o700)
        for d in ('tmp','uploads','backups'):(self.root/d).mkdir(exist_ok=True)
        hostile=dict(os.environ,VALIDATION_ROOT=str(self.root),APP_ROOT=str(self.root),SOURCE_PYTHON=str(probe),STAFF_PAYROLL_DB_PATH='/production/do-not-touch',STAFF_PAYROLL_API_KEY='fictional-hostile',STAFF_APPROVED_COMMIT='fictional',STAFF_PAYROLL_SESSION_SECRET='fictional',STAFF_PAYROLL_MFA_KEY='fictional',STAFF_PAYROLL_OFFSITE_S3_SECRET_ACCESS_KEY='fictional')
        run=subprocess.run(['bash','-euo','pipefail','-c',block],env=hostile,capture_output=True,text=True)
        self.assertEqual(run.returncode,0,run.stderr)
    def test_canonical_caller_no_retained_pruner_or_mutable_helper(self):
        self.assertNotIn('deploy_production_retained.sh',WORKFLOW)
        self.assertNotIn('prune_runtime_releases.sh',WORKFLOW)
        self.assertIn('environment: production',WORKFLOW)
        self.assertIn('fingerprint: ${{ secrets.SERVER_HOST_FINGERPRINT }}',WORKFLOW)
        self.assertIn('check_approval consume',WORKFLOW)
        self.assertIn('STAFF_APPROVED_COMMIT="$RELEASE_SHA" STAFF_APPROVED_TREE="$RELEASE_TREE"',WORKFLOW)
        self.assertIn('flock -n 9',WORKFLOW)
        self.assertIn('git clone --quiet --no-hardlinks --no-checkout',WORKFLOW)
        self.assertIn('scripts/backup_database.py --deploy-verified',DEPLOY)
        self.assertIn('scripts/backup_package.py --deploy-verified',DEPLOY)
