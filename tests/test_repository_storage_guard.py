import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('storage_guard', ROOT/'.github/scripts/check_repository_storage.py')
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
POLICY = json.loads((ROOT/'config/app_ready_storage_policy.json').read_text())
POLICY['mode'] = 'legacy'  # Legacy and Release scenarios remain valid after production cutover.


class StorageGuardTest(unittest.TestCase):
    def test_small_canonical_updates_continue_at_critical_repository_size(self):
        self.assertEqual(([], 0), guard.inspect_blobs([('x', 100, 'data/table.json', None)], POLICY, 999999999))

    def test_legacy_bundle_is_hash_verified_and_allowed_only_below_ceiling(self):
        sha = 'a'*64
        blob = ('x', 100, 'data/statmaker/app_ready/app_ready_stats_bundle-'+sha+'.zip', sha)
        self.assertEqual([], guard.inspect_blobs([blob], POLICY, 100)[0])
        self.assertTrue(guard.inspect_blobs([blob], POLICY, POLICY['monitor']['criticalKiB'])[0])

    def test_projected_growth_blocks_before_crossing_ceiling(self):
        sha = 'b'*64
        blob = ('x', 2048, 'data/statmaker/app_ready/app_ready_betting_bundle-'+sha+'.zip', sha)
        self.assertTrue(guard.inspect_blobs([blob], POLICY, POLICY['monitor']['criticalKiB']-1)[0])

    def test_missing_size_check_never_permits_binary_publication(self):
        self.assertTrue(guard.inspect_blobs([('x', 2**21, 'data/stats.bin', None)], POLICY)[0])

    def test_releases_mode_rejects_all_new_bundle_blobs(self):
        policy = {**POLICY, 'mode': 'releases'}
        sha = 'a'*64
        blob = ('x', 1, 'data/statmaker/app_ready/app_ready_stats_bundle-'+sha+'.zip', sha)
        self.assertTrue(guard.inspect_blobs([blob], policy, 1)[0])

    def test_export_archives_and_databases_cannot_be_committed_elsewhere(self):
        for path in ['app-ready-export/out.zip', 'backups/data.tar.gz', 'databases/a.db', 'recovery.bundle', 'app.apk']:
            with self.subTest(path=path):
                self.assertTrue(guard.inspect_blobs([('x', 1, path, None)], POLICY, 1)[0])

    def test_wrong_hash_and_large_unknown_blob_are_rejected(self):
        path = 'data/statmaker/app_ready/app_ready_stats_bundle-'+'a'*64+'.zip'
        self.assertTrue(guard.inspect_blobs([('x', 1, path, 'b'*64)], POLICY, 1)[0])
        self.assertTrue(guard.inspect_blobs([('x', 2**28, 'data/big.bin', None)], POLICY, 1)[0])

    def test_git_guard_sees_archive_added_then_deleted_in_intermediate_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            old = Path.cwd()
            os.chdir(directory)
            try:
                for args in [('init','-q'),('config','user.name','test'),('config','user.email','test@example.invalid')]:
                    guard.git(*args)
                Path('seed').write_text('seed')
                guard.git('add','seed'); guard.git('commit','-qm','seed')
                base = guard.git('rev-parse','HEAD').strip()
                Path('bad.zip').write_bytes(b'PK bad archive')
                guard.git('add','bad.zip'); guard.git('commit','-qm','add binary')
                guard.git('rm','bad.zip'); guard.git('commit','-qm','remove binary')
                self.assertTrue(guard.inspect_blobs(guard.collect_blobs(base, False), POLICY, 1)[0])
            finally:
                os.chdir(old)

    def test_staged_paths_with_spaces_and_renamed_archives_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            old = Path.cwd(); os.chdir(directory)
            try:
                for args in [('init','-q'),('config','user.name','test'),('config','user.email','test@example.invalid')]:
                    guard.git(*args)
                Path('old file.txt').write_text('same bytes')
                guard.git('add','.'); guard.git('commit','-qm','seed')
                guard.git('mv','old file.txt','new file.zip')
                blobs = guard.collect_blobs('HEAD', True)
                self.assertEqual('new file.zip', blobs[0][2])
                self.assertTrue(guard.inspect_blobs(blobs, POLICY, 1)[0])
            finally:
                os.chdir(old)


if __name__ == '__main__':
    unittest.main()
