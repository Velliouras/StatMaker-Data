"""Stop generated binary/history growth before a Data publisher pushes it.

Small canonical JSON updates remain available when the binary budget is exhausted.
Only the old App-Ready transport may temporarily add verified ZIPs, below the
configured repository ceiling. Release mode never adds generated archives to Git.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.request import Request, urlopen

POLICY = 'config/app_ready_storage_policy.json'
REPO = 'Velliouras/StatMaker-Data'
BUNDLE = re.compile(r'data/statmaker/app_ready/app_ready_(?:stats|betting)_bundle-([a-f0-9]{64})\.zip\Z')
ARCHIVES = ('.zip', '.apk', '.aab', '.db', '.sqlite', '.sqlite3', '.bundle', '.tar', '.tar.gz', '.tgz', '.7z')


def git(*args, binary=False):
    result = subprocess.run(['git', *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout if binary else result.stdout.decode()


def policy_from_git():
    return json.loads(git('show', 'HEAD:' + POLICY))


def inspect_blobs(blobs, policy, repository_kib=None):
    """blobs: unique new (oid, bytes, path, verified SHA256 or None) tuples."""
    errors = []
    risky_bytes = 0
    for oid, size, path, sha256 in blobs:
        legacy = BUNDLE.fullmatch(path)
        allowed_legacy = policy['mode'] == 'legacy' and legacy is not None
        if allowed_legacy:
            if size > policy['maxBundleBytes'] or sha256 != legacy[1]:
                errors.append('Invalid legacy bundle hash/size: ' + path)
            risky_bytes += size
        elif path.lower().endswith(ARCHIVES):
            errors.append('Generated archives/databases belong outside Git: ' + path)
        elif size > policy['maxGitBlobBytes']:
            errors.append('New Git blob exceeds the per-file budget: ' + path)
        elif size >= 1024 * 1024:
            risky_bytes += size
    if risky_bytes:
        if repository_kib is None:
            errors.append('Repository size must be checked before publishing binary data')
        elif repository_kib * 1024 + risky_bytes >= policy['monitor']['criticalKiB'] * 1024:
            errors.append('Binary publication would exhaust the configured 2 GiB safety ceiling; small canonical updates can continue')
    return errors, risky_bytes


def collect_blobs(base, staged):
    # Include every new reachable object, not just the final tree. Otherwise an
    # added-then-deleted archive still gets transferred in intermediate commits.
    if staged:
        objects = []
        for record in git('diff', '--cached', '--raw', '--no-abbrev', '--no-renames', '-z', '--diff-filter=AMT').split('\0'):
            if not record:
                continue
            if record.startswith(':'):
                header = record.split()
                oid = header[3]
            else:
                objects.append((oid, record))
    else:
        objects = [(line.split(' ', 1) + [''])[:2] for line in git('rev-list', '--objects', 'HEAD', '^' + base).splitlines()]
    seen = set()
    result = []
    for oid, path in objects:
        if oid in seen:
            continue
        seen.add(oid)
        info = git('cat-file', '-t', oid).strip()
        if info != 'blob':
            continue
        size = int(git('cat-file', '-s', oid))
        digest = hashlib.sha256(git('cat-file', 'blob', oid, binary=True)).hexdigest() if BUNDLE.fullmatch(path) else None
        result.append((oid, size, path, digest))
    return result


def repository_size(policy):
    if policy.get('repository') != REPO or os.getenv('GITHUB_REPOSITORY', REPO) != REPO:
        raise ValueError('Unapproved storage repository')
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'StatMaker-Storage-Guard'}
    token = os.getenv('GH_TOKEN') or os.getenv('GITHUB_TOKEN')
    if token:
        headers['Authorization'] = 'Bearer ' + token
    with urlopen(Request('https://api.github.com/repos/' + REPO, headers=headers), timeout=30) as response:
        return int(json.load(response)['size'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default='HEAD^')
    parser.add_argument('--staged', action='store_true')
    args = parser.parse_args()
    policy = policy_from_git()
    blobs = collect_blobs(args.base, args.staged)
    _, risky = inspect_blobs(blobs, policy)
    errors, _ = inspect_blobs(blobs, policy, repository_size(policy) if risky else None)
    if errors:
        for error in errors:
            print('::error::' + error)
        raise SystemExit(1)
    print(f'REPOSITORY_STORAGE_GUARD_OK blobs={len(blobs)} binaryBytes={risky} mode={policy["mode"]}')


if __name__ == '__main__':
    main()
