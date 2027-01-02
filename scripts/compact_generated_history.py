"""Remove superseded generated Git snapshots; retain exact current trees and source changes.

No provider calls, archive repository access, persistent backup refs or artifacts.
Native force-with-lease protects concurrent writers. The latest data tree is
unchanged; historical match records INSIDE those files are never filtered.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

GENERATED_ROOTS = {b'data', b'reports', b'odds'}
BUDGET_PATH = 'data/statmaker/monitoring/api_football_budget_state.json'
CHECKPOINT = 'Compact obsolete generated snapshots; retain all current data'
REPOSITORY = 'Velliouras/StatMaker-Data'


def git(root, *args, data=None, env=None, check=True):
    p = subprocess.run(['git', *args], cwd=root, input=data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=env)
    if check and p.returncode:
        raise RuntimeError('git '+args[0]+' failed: '+p.stderr.decode(errors='replace'))
    return p


def value(root, *args):
    return git(root, *args).stdout.decode().strip()


def tree(root, entries):
    return git(root, 'mktree', '--missing', '-z', data=entries).stdout.decode().strip()


def source_tree(root, commit, cache):
    entries = git(root, 'ls-tree', '-z', commit).stdout.split(b'\0')
    keep = b'\0'.join(e for e in entries if e and e.split(b'\t', 1)[1] not in GENERATED_ROOTS) + b'\0'
    if keep not in cache:
        cache[keep] = tree(root, keep)
    return cache[keep]


def commit(root, tree_id, parent, message, original=None):
    env = dict(os.environ)
    if original:
        fields = git(root, 'show', '-s', '--format=%an%x00%ae%x00%aI%x00%cn%x00%ce%x00%cI', original).stdout.decode().strip().split('\0')
        for name, val in zip(('GIT_AUTHOR_NAME','GIT_AUTHOR_EMAIL','GIT_AUTHOR_DATE',
                              'GIT_COMMITTER_NAME','GIT_COMMITTER_EMAIL','GIT_COMMITTER_DATE'), fields):
            env[name] = val
    args = ['commit-tree', tree_id] + (['-p', parent] if parent else [])
    return git(root, *args, data=(message.rstrip()+'\n').encode(), env=env).stdout.decode().strip()


def project_main(root, head):
    if value(root, 'rev-parse', '--is-shallow-repository') != 'false':
        raise ValueError('Refusing to compact incomplete source history')
    source_head = None
    last_tree = None
    cache = {}
    count = 0
    original_count = int(value(root, 'rev-list', '--first-parent', '--count', head))
    # Let Git select source-changing commits in C. Walking every generated
    # commit with subprocesses is unnecessary on a frequently updated feed.
    history = value(root, 'rev-list', '--first-parent', '--reverse', head, '--', '.',
                    ':(top,exclude)data', ':(top,exclude)reports', ':(top,exclude)odds').splitlines()
    print('HISTORY_PROJECTION sourceCandidates='+str(len(history))+' originalCommits='+str(original_count),flush=True)
    for original in history:
        projected = source_tree(root, original, cache)
        if projected == last_tree:
            continue
        message = git(root, 'show', '-s', '--format=%B', original).stdout.decode()
        source_head = commit(root, projected, source_head, message, original)
        last_tree = projected
        count += 1
    full_tree = value(root, 'rev-parse', head+'^{tree}')
    parents = value(root, 'show', '-s', '--format=%P', head).split()
    old_message = value(root, 'show', '-s', '--format=%s', head)
    if parents == [source_head] and old_message == CHECKPOINT:
        after = head
    else:
        after = commit(root, full_tree, source_head, CHECKPOINT)
    if value(root, 'rev-parse', after+'^{tree}') != full_tree:
        raise ValueError('Current production data/source tree differs; refusing publication')
    # Do not enumerate excluded blobs with `rev-list --objects`: a partial
    # clone may fetch their contents just to count obsolete objects. The tree
    # and commit checks prove preservation without downloading removed data.
    return dict(before=head, after=after, tree=full_tree, originalCommits=original_count,
                preservedSourceCommits=count, compactedCommits=original_count-count,
                currentTreeIdentical=True)


def project_budget(root, head):
    # The API budget branch is only a CAS ledger. Earlier recovery copied the
    # entire application snapshot into it; that unrelated tree is unnecessary.
    leaf = git(root, 'ls-tree', '-z', head, '--', BUDGET_PATH).stdout
    if not leaf or not leaf.startswith(b'100644 blob '):
        raise ValueError('Missing canonical quota ledger; refusing to alter branch')
    header, _ = leaf.rstrip(b'\0').split(b'\t', 1)
    nested = tree(root, header+b'\t'+BUDGET_PATH.split('/')[-1].encode()+b'\0')
    for directory in reversed(BUDGET_PATH.split('/')[:-1]):
        nested = tree(root, b'040000 tree '+nested.encode()+b'\t'+directory.encode()+b'\0')
    if (value(root, 'rev-parse', head+'^{tree}') == nested and
            not value(root, 'show', '-s', '--format=%P', head)):
        after = head
    else:
        after = commit(root, nested, None, 'Retain exact current atomic quota ledger only')
    before_blob = value(root, 'rev-parse', head+':'+BUDGET_PATH)
    if value(root, 'rev-parse', after+':'+BUDGET_PATH) != before_blob:
        raise ValueError('Quota reservations changed; refusing publication')
    return dict(before=head, after=after, ledgerBlob=before_blob, ledgerUnchanged=True)


def compact(root, branch, projector, attempts=8, pause=time.sleep):
    for attempt in range(attempts):
        git(root, 'fetch', '--no-tags', '--filter=blob:none', 'origin',
            '+refs/heads/'+branch+':refs/remotes/origin/'+branch)
        before = value(root, 'rev-parse', 'refs/remotes/origin/'+branch)
        report = projector(root, before)
        if report['after'] == before:
            return report
        leases=['--force-with-lease=refs/heads/'+branch+':'+before]
        refs=[report['after']+':refs/heads/'+branch]
        if branch == 'main':
            tag=value(root,'ls-remote','--refs','origin','refs/tags/statmaker-data')
            if tag:
                old_tag=tag.split()[0]
                leases.append('--force-with-lease=refs/tags/statmaker-data:'+old_tag)
                refs.append(report['after']+':refs/tags/statmaker-data')
                report['releaseTagBefore']=old_tag
        result = git(root, 'push', '--atomic', *leases, 'origin', *refs, check=False)
        if result.returncode == 0:
            report['published'] = True
            return report
        if b'stale info' not in result.stderr and b'fetch first' not in result.stderr:
            raise RuntimeError('History cleanup push was rejected: '+result.stderr.decode(errors='replace'))
        pause(min(2+attempt, 8))
    raise RuntimeError('Concurrent writers moved the branch; no cleanup was forced over their changes')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--branch', choices=['main','api-football-budget'], default='main')
    args=p.parse_args()
    root=Path.cwd()
    if os.getenv('GITHUB_REPOSITORY') != REPOSITORY:
        raise ValueError('Cleanup is restricted to the approved production Data repository')
    projector=project_main if args.branch=='main' else project_budget
    if args.apply:
        report=compact(root,args.branch,projector)
    else:
        report=projector(root,value(root,'rev-parse','refs/remotes/origin/'+args.branch))
    print('GENERATED_HISTORY_CLEANUP '+json.dumps(report,sort_keys=True),flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:
            f.write('\n## Generated history cleanup: '+args.branch+'\n\n```json\n'+json.dumps(report,indent=2)+'\n```\n')

if __name__=='__main__': main()
