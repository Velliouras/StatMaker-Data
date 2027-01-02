import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from scripts.compact_generated_history import project_main, project_budget, compact, BUDGET_PATH

class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'work';self.root.mkdir()
        self.g('init','-b','main');self.g('config','user.name','Test');self.g('config','user.email','test@example.invalid')
    def g(self,*args):
        return subprocess.check_output(['git',*args],cwd=self.root,stderr=subprocess.PIPE,text=True).strip()
    def save(self,path,text,message):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
        self.g('add','.');self.g('commit','-m',message);return self.g('rev-parse','HEAD')
    def test_exact_current_tree_and_source_changes_survive_old_snapshot_removal(self):
        self.save('scripts/example.py','print(1)','Initial source')
        self.save('data/results.json','old-version','Old generated data')
        old_blob=self.g('rev-parse','HEAD:data/results.json')
        self.save('scripts/example.py','print(2)','Source fix')
        final=self.save('data/results.json',json.dumps({'yesterday':[2,1],'today':[0,0]}),'New generated data including history')
        report=project_main(self.root,final); after=report['after']
        self.assertEqual(self.g('rev-parse',final+'^{tree}'),self.g('rev-parse',after+'^{tree}'))
        self.assertNotIn(old_blob,self.g('rev-list','--objects',after))
        self.assertEqual(2,report['preservedSourceCommits'])
        self.assertIn('Source fix',self.g('log','--format=%s',after))
        self.assertEqual(final,self.g('rev-parse','HEAD'))
        self.assertEqual(after,project_main(self.root,after)['after'])
    def test_quota_state_and_outstanding_reservations_are_byte_identical(self):
        self.save('data/unrelated.json','old application snapshot','Old copied snapshot')
        state={'dayUtc':'2027-01-02','committed':123,'leases':{'worker':{'reserved':8}}}
        head=self.save(BUDGET_PATH,json.dumps(state),'Allocate quota')
        report=project_budget(self.root,head);after=report['after']
        self.assertEqual(self.g('show',head+':'+BUDGET_PATH),self.g('show',after+':'+BUDGET_PATH))
        self.assertEqual(BUDGET_PATH,self.g('ls-tree','-r','--name-only',after))
        self.assertEqual('',self.g('show','-s','--format=%P',after))
        self.assertEqual(after,project_budget(self.root,after)['after'])
    def test_missing_ledger_is_not_deleted(self):
        head=self.save('data/other.json','{}','Not a ledger')
        with self.assertRaises(ValueError):project_budget(self.root,head)
    def test_compare_and_swap_retries_without_losing_concurrent_data(self):
        self.save('scripts/example.py','print(1)','Source')
        self.save('data/results.json','one','Data')
        remote=Path(self.tmp.name)/'remote.git';subprocess.run(['git','init','--bare',str(remote)],check=True,capture_output=True)
        self.g('remote','add','origin',str(remote));self.g('push','origin','main')
        calls=[]
        def racing(root,head):
            report=project_main(root,head)
            if not calls:
                self.save('data/results.json','two','Concurrent producer')
                self.g('push','origin','main')
            calls.append(head);return report
        result=compact(self.root,'main',racing,pause=lambda _:None)
        self.assertEqual(2,len(calls));self.assertTrue(result['published'])
        self.g('fetch','origin','main')
        self.assertEqual('two',self.g('show','origin/main:data/results.json'))


class MetadataPublicationTest(unittest.TestCase):
    setUp=CleanupTest.setUp
    g=CleanupTest.g
    save=CleanupTest.save
    def api(self,head,race=False,denied=False):
        from urllib.error import HTTPError
        root=self.root
        class Api:
            def __init__(self):self.current=head;self.tag=head;self.calls=[];self.updates=[]
            def json(api,method,path,body=None):
                api.calls.append((method,path,body))
                if method=='GET' and path.endswith('/git/ref/heads/main'):return {'object':{'sha':api.current}}
                if method=='GET' and path.endswith('/git/ref/tags/statmaker-data'):return {'object':{'sha':api.tag}}
                if method=='GET' and '/git/commits/' in path:raise HTTPError(path,404,'missing',{},None)
                if method=='GET':return {'node_id':'test-repository'}
                if path.endswith('/git/trees'):
                    records=b''.join((f"{e['mode']} {e['type']} {e['sha']}\t{e['path']}\0").encode() for e in body['tree'])
                    oid=subprocess.check_output(['git','mktree','--missing','-z'],input=records,cwd=root).decode().strip()
                    return {'sha':oid}
                if path.endswith('/git/commits'):
                    env=dict(os.environ)
                    for who,prefix in [('author','GIT_AUTHOR'),('committer','GIT_COMMITTER')]:
                        for k in ['name','email','date']:env[prefix+'_'+k.upper()]=body[who][k]
                    args=['git','commit-tree',body['tree']]
                    for p in body['parents']:args+=['-p',p]
                    oid=subprocess.check_output(args,cwd=root,env=env,input=body['message'].encode()).decode().strip()
                    return {'sha':oid,'tree':{'sha':body['tree']}}
                if path=='/graphql':
                    if race:
                        api.current='newer-provider-head'
                        return {'errors':[{'message':'beforeOid does not match'}]}
                    if denied:return {'errors':[{'message':'Ref protected'}]}
                    updates=body['variables']['input']['refUpdates']
                    assert updates[0]['beforeOid']==api.current and updates[1]['beforeOid']==api.tag
                    api.updates=updates;api.current=updates[0]['afterOid'];api.tag=updates[1]['afterOid']
                    return {'data':{'updateRefs':{'clientMutationId':None}}}
                raise AssertionError(path)
        return Api()
    def snapshot(self):
        self.save('scripts/example.py','print(1)','Code')
        self.save('data/results.json','old','Old results')
        return self.save('data/results.json','current including yesterday','Current results')
    def test_metadata_only_publication_uses_atomic_leases_and_preserves_tree(self):
        from scripts.compact_generated_history import MetadataPublisher
        head=self.snapshot();report=project_main(self.root,head);api=self.api(head)
        self.assertTrue(MetadataPublisher(api).publish(self.root,report))
        self.assertEqual(api.current,api.tag)
        self.assertEqual(self.g('rev-parse',head+'^{tree}'),self.g('rev-parse',api.current+'^{tree}'))
        self.assertFalse(any('/git/blobs' in path for _,path,_ in api.calls))
        self.assertEqual(['refs/heads/main','refs/tags/statmaker-data'],[r['name'] for r in api.updates])
    def test_ref_race_keeps_tag_and_retries_instead_of_overwriting_newer_data(self):
        from scripts.compact_generated_history import MetadataPublisher
        head=self.snapshot();api=self.api(head,race=True);report=project_main(self.root,head)
        self.assertFalse(MetadataPublisher(api).publish(self.root,report))
        self.assertEqual(head,api.tag);self.assertEqual('newer-provider-head',api.current)
        self.assertEqual([],api.updates)
    def test_actual_permission_rejection_stops_instead_of_weakening_cas(self):
        from scripts.compact_generated_history import MetadataPublisher
        head=self.snapshot();api=self.api(head,denied=True)
        with self.assertRaisesRegex(RuntimeError,'Atomic cleanup rejected'):
            MetadataPublisher(api).publish(self.root,project_main(self.root,head))
        self.assertEqual(head,api.current)

if __name__=='__main__':unittest.main()
