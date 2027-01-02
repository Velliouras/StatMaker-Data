"""Exercise real Git repositories, shallow fetches and concurrent main writers."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("generated_publication", ROOT / ".github/scripts/publish_generated_paths.py")
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class GeneratedPublicationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / "remote.git"
        self.author = self.root / "author"
        self.worker = self.root / "worker"
        self.command(self.root, "init", "--bare", "-q", "--initial-branch=main", str(self.remote))
        self.command(self.root, "clone", "-q", str(self.remote), str(self.author))
        self.identity(self.author)
        self.commit(self.author, "foreign.json", "initial", "Initial input")
        self.command(self.author, "push", "-q", "origin", "main")
        # This upstream commit must never be replayed as a local publisher commit.
        self.commit(self.author, "foreign.json", "priority-results", "Priority result publication")
        self.command(self.author, "push", "-q", "origin", "main")
        self.command(self.root, "clone", "-q", "--depth=1", self.remote.as_uri(), str(self.worker))
        self.identity(self.worker)
        self.commit(self.worker, "owned.json", "new-scorers", "Own generated publication")
        self.previous = Path.cwd()
        os.chdir(self.worker)
        self.addCleanup(os.chdir, self.previous)

    def command(self, cwd, *args, check=True):
        return subprocess.run(["git", *args], cwd=cwd, check=check, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def identity(self, repo):
        self.command(repo, "config", "user.name", "Regression Test")
        self.command(repo, "config", "user.email", "regression@example.invalid")

    def commit(self, repo, path, value, message):
        (repo / path).write_text(value)
        self.command(repo, "add", path)
        self.command(repo, "commit", "-qm", message)

    def advance(self, count=1):
        for n in range(count):
            self.commit(self.author, "foreign.json", f"newer-result-{n}", f"Other writer {n}")
        self.command(self.author, "push", "-q", "origin", "main")

    def remote_file(self, path):
        return self.command(self.remote, "show", f"main:{path}").stdout

    def test_shallow_checkout_replays_only_own_commit_and_preserves_newer_results(self):
        self.advance(5)
        publisher.publish(prefixes=("owned.json",), pause=lambda _: None)
        self.assertEqual("new-scorers", self.remote_file("owned.json"))
        self.assertEqual("newer-result-4", self.remote_file("foreign.json"))
        messages = self.command(self.remote, "log", "--format=%s", "main").stdout.splitlines()
        self.assertEqual(1, messages.count("Priority result publication"))
        self.assertEqual(1, messages.count("Own generated publication"))

    def test_previous_depth_two_fetch_does_not_replay_unrelated_old_commit(self):
        self.advance(6)
        self.command(self.worker, "fetch", "--depth=2", "origin", "main")
        publisher.publish(prefixes=("owned.json",), pause=lambda _: None)
        self.assertEqual("newer-result-5", self.remote_file("foreign.json"))
        self.assertEqual("new-scorers", self.remote_file("owned.json"))

    def test_running_shallow_publisher_survives_generated_history_cleanup(self):
        from scripts.compact_generated_history import project_main
        (self.author/'data').mkdir()
        self.commit(self.author, 'data/results.json', 'old snapshot', 'Old data snapshot')
        self.command(self.author, 'push', '-q', 'origin', 'main')
        self.command(self.worker, 'fetch', '--depth=1', 'origin', 'main')
        self.command(self.worker, 'reset', '--hard', 'origin/main')
        self.commit(self.worker, 'owned.json', 'new-scorers', 'Own generated publication')
        self.commit(self.author, 'data/results.json', 'current snapshot', 'Current data snapshot')
        before=self.command(self.author, 'rev-parse', 'HEAD').stdout.strip()
        projected=project_main(self.author,before)
        self.command(self.author, 'push', '--force', 'origin', projected['after']+':main')
        publisher.publish(prefixes=('owned.json',), pause=lambda _:None)
        self.assertEqual('new-scorers',self.remote_file('owned.json'))
        self.assertEqual('current snapshot',self.remote_file('data/results.json'))

    def test_transient_push_rejection_is_retried_without_regenerating_outputs(self):
        hook = self.remote / "hooks/pre-receive"
        hook.write_text('#!/bin/sh\nif [ ! -e "retry-marker" ]; then touch "retry-marker"; exit 1; fi\nexit 0\n')
        hook.chmod(0o755)
        publisher.publish(prefixes=("owned.json",), pause=lambda _: None)
        self.assertEqual("new-scorers", self.remote_file("owned.json"))

    def test_same_path_conflict_never_overwrites_newer_canonical_data(self):
        self.commit(self.author, "owned.json", "newer-canonical", "Another canonical owner")
        self.command(self.author, "push", "-q", "origin", "main")
        with self.assertRaisesRegex(RuntimeError, "conflicts with newer canonical") as error:
            publisher.publish(prefixes=("owned.json",), pause=lambda _: None)
        self.assertIn('owned.json', str(error.exception))
        self.assertEqual("newer-canonical", self.remote_file("owned.json"))

    def test_queued_writer_uses_current_main_instead_of_the_old_trigger_commit(self):
        event_sha = self.command(self.worker, 'rev-parse', 'HEAD^').stdout.strip()
        self.command(self.worker, 'reset', '--hard', event_sha)
        self.advance()  # Previous serialized producer finishes after this event was queued.
        stale = (self.worker / 'foreign.json').read_text()
        self.commit(self.worker, 'foreign.json', stale + '\nconfirmed-lineup', 'Stale event checkout')
        with self.assertRaisesRegex(RuntimeError, 'conflicts with newer canonical'):
            publisher.publish(prefixes=('foreign.json',), pause=lambda _: None)
        self.assertEqual('newer-result-0', self.remote_file('foreign.json'))
        # actions/checkout with ref: main resolves after the writer acquires its
        # lock, so generation starts from the previous producer's current data.
        self.command(self.worker, 'checkout', '-B', 'main', 'origin/main')
        current = (self.worker / 'foreign.json').read_text()
        self.commit(self.worker, 'foreign.json', current + '\nconfirmed-lineup', 'Fresh serialized checkout')
        publisher.publish(prefixes=('foreign.json',), pause=lambda _: None)
        self.assertEqual('newer-result-0\nconfirmed-lineup', self.remote_file('foreign.json'))

    def test_ownership_check_rejects_unrelated_files_before_publication(self):
        with self.assertRaisesRegex(RuntimeError, "outside the publisher"):
            publisher.publish(prefixes=("other-output/",), pause=lambda _: None)
        self.assertNotEqual(self.command(self.remote, "cat-file", "-e", "main:owned.json", check=False).returncode, 0)

    def prepare_manifest_race(self, fail_builder=False):
        # Use a real offline builder in the worker; no provider work is repeated.
        (self.worker / 'scripts').mkdir()
        builder = self.worker / 'scripts/build_statmaker_update_manifest.py'
        builder.write_text('raise RuntimeError("invalid source data")\n' if fail_builder else '''import json
from pathlib import Path
p=Path("data/statmaker/update_manifest.json")
old=json.loads(p.read_text()) if p.exists() else {}
p.write_text(json.dumps({"owned":Path("owned.json").read_text(),
 "foreign":Path("foreign.json").read_text(),
 "transitions":old.get("normalizedStatsDelta",{}).get("transitions",[])}))
''')
        manifest = self.worker / publisher.MANIFEST
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({'normalizedStatsDelta': {'transitions': [{'from':'own-before','to':'own-after'}]}}))
        self.command(self.worker, 'add', 'scripts/', publisher.MANIFEST)
        self.command(self.worker, 'commit', '--amend', '--no-edit', '-q')
        self.advance_manifest('newer-result')

    def advance_manifest(self, value):
        self.commit(self.author, 'foreign.json', value, 'New canonical result')
        manifest = self.author / publisher.MANIFEST
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({'normalizedStatsDelta': {'transitions': [{'from':'remote-before','to':'remote-after'}]}}))
        self.command(self.author, 'add', publisher.MANIFEST)
        self.command(self.author, 'commit', '--amend', '--no-edit', '-q')
        self.command(self.author, 'push', '-q', 'origin', 'main')

    def test_shared_manifest_is_rebuilt_from_both_canonical_sources_and_keeps_delta_receipts(self):
        self.prepare_manifest_race()
        publisher.publish(refresh_manifest=True, pause=lambda _: None)
        result = json.loads(self.remote_file(publisher.MANIFEST))
        self.assertEqual('new-scorers', result['owned'])
        self.assertEqual('newer-result', result['foreign'])
        self.assertEqual([{'from':'remote-before','to':'remote-after'}, {'from':'own-before','to':'own-after'}], result['transitions'])

    def test_rejected_push_rebuilds_manifest_again_after_the_remote_advances(self):
        self.prepare_manifest_race()
        hook = self.remote / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nif [ ! -e "retry-marker" ]; then touch "retry-marker"; exit 1; fi\nexit 0\n')
        hook.chmod(0o755)
        publisher.publish(refresh_manifest=True, pause=lambda _: self.advance_manifest('latest-result'))
        result = json.loads(self.remote_file(publisher.MANIFEST))
        self.assertEqual('latest-result', result['foreign'])
        self.assertEqual('new-scorers', result['owned'])
        self.assertEqual('latest-result', self.remote_file('foreign.json'))

    def test_manifest_mode_still_refuses_to_overwrite_conflicting_source_data(self):
        self.prepare_manifest_race()
        self.commit(self.author, 'owned.json', 'newer-canonical', 'Canonical source update')
        self.command(self.author, 'push', '-q', 'origin', 'main')
        with self.assertRaisesRegex(RuntimeError, 'conflicts with newer canonical'):
            publisher.publish(refresh_manifest=True, pause=lambda _: None)
        self.assertEqual('newer-canonical', self.remote_file('owned.json'))

    def test_shared_uefa_support_is_rebuilt_after_source_replay(self):
        (self.worker / 'scripts').mkdir(exist_ok=True)
        builder = self.worker / 'scripts/build_uefa_support_history.py'
        builder.write_text('from pathlib import Path\np=Path("data/statmaker/uefa_support_history.json")\np.parent.mkdir(parents=True,exist_ok=True)\np.write_text(Path("owned.json").read_text()+":"+Path("foreign.json").read_text())\n')
        support = self.worker / publisher.UEFA_SUPPORT
        support.parent.mkdir(parents=True, exist_ok=True)
        support.write_text('stale derived support')
        self.command(self.worker, 'add', 'scripts/', publisher.UEFA_SUPPORT)
        self.command(self.worker, 'commit', '--amend', '--no-edit', '-q')
        current = self.author / publisher.UEFA_SUPPORT
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_text('newer derived support')
        self.command(self.author, 'add', publisher.UEFA_SUPPORT)
        self.command(self.author, 'commit', '-m', 'New support from current Domestic data', '-q')
        self.command(self.author, 'push', '-q', 'origin', 'main')
        self.advance()
        publisher.publish(refresh_uefa_support=True, pause=lambda _: None)
        self.assertEqual('new-scorers:newer-result-0', self.remote_file(publisher.UEFA_SUPPORT))

    def test_failed_manifest_builder_cannot_publish_source_data_with_stale_hashes(self):
        self.prepare_manifest_race(fail_builder=True)
        with self.assertRaises(subprocess.CalledProcessError):
            publisher.publish(refresh_manifest=True, pause=lambda _: None)
        self.assertNotEqual(self.command(self.remote, 'cat-file', '-e', 'main:owned.json', check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
