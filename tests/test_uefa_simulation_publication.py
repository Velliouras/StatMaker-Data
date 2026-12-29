"""Exercise the actual publish shell against shallow Git clones; no provider work."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT/'.github/workflows/uefa-simulation-refresh.yml'
MANIFEST = 'data/statmaker/app_ready/manifest.json'
LIVE = 'data/statmaker/live_scores.json'
INPUT = 'data/statmaker/uefa_current_stats.json'
REPORT = 'reports/uefa_simulation_refresh.json'


def publication_shell():
    text = WORKFLOW.read_text()
    block = text.split('      - name: Publish verified UEFA simulation data\n', 1)[1]
    return textwrap.dedent(block.split('        run: |\n', 1)[1])


GENERATOR = '''import json, os
from pathlib import Path
p=Path(os.environ['UEFA_TEST_GENERATIONS'])
n=int(p.read_text())+1 if p.exists() else 1
p.write_text(str(n))
source=Path('data/statmaker/uefa_current_stats.json').read_text()
for name in ['data/statmaker/app_ready/manifest.json','reports/uefa_simulation_refresh.json']:
    Path(name).write_text(json.dumps({'source':source,'generation':n}))
Path('data/statmaker/app_ready/bundle-'+str(n)+'.zip').write_bytes(b'verified fixture bundle')
'''


class UefaSimulationPublicationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.remote, self.seed = self.root/'remote.git', self.root/'seed'
        self.real_git = shutil.which('git')
        self.command(self.root, self.real_git, 'init', '--bare', '--initial-branch=main', str(self.remote))
        self.seed.mkdir()
        self.git(self.seed, 'init', '-b', 'main')
        self.configure(self.seed)
        for path, content in {
                MANIFEST:'baseline', LIVE:'original live score', INPUT:'cached A', REPORT:'baseline',
                'data/statmaker/uefa_clubelo_strengths.json':'verified ratings',
                'scripts/refresh_uefa_simulations.py':GENERATOR,
                # Storage policy has its own real-Git regression suite. This
                # fixture isolates publication races from binary/API checks.
                '.github/scripts/check_repository_storage.py':'print("STORAGE_GUARD_FIXTURE_OK")',
                'scripts/app_ready_release_storage.py':'print("LEGACY_STORAGE_ADAPTER_FIXTURE_OK")',
                '.github/scripts/publish_generated_paths.py':(ROOT/'.github/scripts/publish_generated_paths.py').read_text()}.items():
            self.write(self.seed/path, content)
        self.git(self.seed, 'add', '.')
        self.git(self.seed, 'commit', '-m', 'Initial verified source')
        self.git(self.seed, 'remote', 'add', 'origin', str(self.remote))
        self.git(self.seed, 'push', '-u', 'origin', 'main')
        self.producer, self.writer = self.root/'producer', self.root/'writer'
        for repo in [self.producer, self.writer]:
            self.command(self.root, self.real_git, 'clone', '--depth=1', self.remote.as_uri(), str(repo))
            self.configure(repo)
        self.count = self.root/'generation-count'
        self.env = {**os.environ, 'UEFA_TEST_GENERATIONS':str(self.count)}
        # Skip retry delays only in this offline subprocess test environment.
        site = self.root/'test-site';site.mkdir()
        (site/'sitecustomize.py').write_text('import time\ntime.sleep=lambda seconds: None\n')
        self.env['PYTHONPATH'] = str(site)

    def command(self, cwd, *args, **kwargs):
        return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, **kwargs)

    def git(self, repo, *args):
        return self.command(repo, self.real_git, *args)

    def configure(self, repo):
        self.git(repo, 'config', 'user.name', 'publication-test')
        self.git(repo, 'config', 'user.email', 'publication@example.invalid')

    @staticmethod
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def generate(self):
        self.command(self.producer, 'python', '-m', 'scripts.refresh_uefa_simulations', env=self.env)

    def upstream(self, changes):
        for name, value in changes.items():
            self.write(self.writer/name, value)
        self.git(self.writer, 'add', '.')
        self.git(self.writer, 'commit', '-m', 'Concurrent verified update')
        self.git(self.writer, 'push', 'origin', 'HEAD:main')

    def publish(self):
        return subprocess.run(['bash','-c','sleep() { :; }\n'+publication_shell()],
            cwd=self.producer, env=self.env, capture_output=True, text=True)

    def remote_text(self, name):
        return self.git(self.remote, 'show', 'refs/heads/main:'+name).stdout

    def git_hook(self, mode):
        folder = self.root/'bin';folder.mkdir()
        executable = folder/'git'
        # Intercept only producer pushes. The concurrent writer uses real Git.
        executable.write_text('#!/usr/bin/env python3\n'+textwrap.dedent('''
            import os, pathlib, subprocess, sys
            args=sys.argv[1:]; real=os.environ['UEFA_TEST_REAL_GIT']
            if args[:1]==['push']:
                if os.environ['UEFA_TEST_MODE']=='deny':
                    print('remote: permission denied', file=sys.stderr);sys.exit(1)
                marker=pathlib.Path(os.environ['UEFA_TEST_RACE_MARKER'])
                if not marker.exists():
                    marker.write_text('one concurrent minute update')
                    writer=pathlib.Path(os.environ['UEFA_TEST_WRITER'])
                    (writer/'data/statmaker/live_scores.json').write_text('latest minute score')
                    for command in [['add','.'],['commit','-m','Live update during push'],['push','origin','HEAD:main']]:
                        subprocess.run([real,*command],cwd=writer,check=True,capture_output=True)
            sys.exit(subprocess.run([real,*args]).returncode)
        '''))
        executable.chmod(0o755)
        self.env.update(PATH=str(folder)+os.pathsep+self.env['PATH'], UEFA_TEST_REAL_GIT=self.real_git,
            UEFA_TEST_WRITER=str(self.writer),UEFA_TEST_RACE_MARKER=str(self.root/'raced'),UEFA_TEST_MODE=mode)

    def test_unrelated_live_commits_publish_without_recomputing_simulations(self):
        self.generate()
        self.upstream({LIVE:'new live score'})
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual(self.count.read_text(), '1')
        self.assertEqual(self.remote_text(LIVE), 'new live score')
        self.assertEqual(json.loads(self.remote_text(REPORT))['source'], 'cached A')
        self.assertEqual(self.git(self.producer,'rev-parse','--is-shallow-repository').stdout.strip(),'true')
        self.assertIn('UEFA_SIMULATION_PUBLISH_OK attempt=1', result.stdout)

    def test_live_update_between_fetch_and_push_retries_only_publication(self):
        self.generate();self.git_hook('race')
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual(self.count.read_text(), '1')
        self.assertEqual(self.remote_text(LIVE), 'latest minute score')
        self.assertIn('GENERATED_PUBLISH_RETRY attempt=1', result.stdout)
        self.assertIn('UEFA_SIMULATION_PUBLISH_OK attempt=1', result.stdout)

    def test_actual_bundle_conflict_rebuilds_from_the_new_source_once(self):
        self.generate()
        self.upstream({INPUT:'cached B',MANIFEST:'newer verified bundle',LIVE:'new live score'})
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual(self.count.read_text(), '2')
        self.assertEqual(json.loads(self.remote_text(REPORT))['source'], 'cached B')
        self.assertEqual(self.remote_text(LIVE), 'new live score')
        self.assertIn('UEFA_SIMULATION_PUBLISH_OK attempt=2', result.stdout)

    def test_permission_failure_is_not_hidden_or_recomputed(self):
        self.generate();self.git_hook('deny')
        result = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('permission denied', result.stderr)
        self.assertEqual(self.count.read_text(), '1')
        self.assertEqual(self.remote_text(REPORT), 'baseline')

    def test_unchanged_data_needs_no_push_or_simulation(self):
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertIn('UEFA simulations already current', result.stdout)
        self.assertFalse(self.count.exists())


if __name__ == '__main__':
    unittest.main()
