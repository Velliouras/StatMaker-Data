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

if __name__=='__main__':unittest.main()
