import copy
import base64
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request
from scripts import app_ready_release_storage as storage

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT/'config/app_ready_storage_policy.json').read_text())
POLICY['mode'] = 'legacy'  # Each scenario chooses its transport independently of the deployed mode.
RAW = 'https://raw.githubusercontent.com/Velliouras/StatMaker-Data/main/'
DOWNLOAD = 'https://github.com/Velliouras/StatMaker-Data/releases/download/'


def manifest(payload=b'first', release=False):
    items = []
    for kind in ['stats', 'betting']:
        content = payload + kind.encode()
        sha = hashlib.sha256(content).hexdigest()
        name = f'app_ready_{kind}_bundle-{sha}.zip'
        path = 'data/statmaker/app_ready/' + name
        items.append({'id': 'app_ready_'+kind+'_bundle', 'path': path, 'sha256': sha, 'bytes': len(content),
                      'url': DOWNLOAD+'statmaker-data/'+name if release else RAW+path})
    return {'schemaVersion':1, 'profile':'app_ready', 'contentVersion':payload.hex(), 'generatedAt':'today',
            'artifacts':items, 'metadata':{'domesticHistoryFingerprint':'history1', 'mainManifestRaw':'{"schemaVersion":2,"artifacts":[]}'}}


class Api:
    token = 'test-secret-never-log'
    def __init__(self):
        self.release = {'id':11,'tag_name':'statmaker-data','draft':False}
        self.assets = []
        self.writes = []
    def pages(self, path):
        if path.endswith('/releases'): return [self.release]
        return [] if '/releases/12/assets' in path else self.assets
    def json(self, method, path, body=None):
        if method == 'GET' and '/releases/tags/' in path:
            if path.endswith('statmaker-data-uat'): return {**self.release,'id':12}
            return self.release
        self.writes.append((method,path,body))
        return self.release


class ReleaseStorageTest(unittest.TestCase):
    def activate_fixture(self, race=False, corrupt=False, missing_legacy=False, expected=None, already_active=False):
        class CutoverApi:
            token='test-only'
            def __init__(self):
                self.document=manifest(b'production')
                self.policy=copy.deepcopy(POLICY)
                if already_active:
                    self.document.update(releaseStorage={'mode':'active'},releaseManifest=manifest(b'production',True))
                    self.policy['mode']='releases'
                self.release={'id':6,'tag_name':'statmaker-data','draft':True,'prerelease':True,'body':'old',
                              'html_url':'https://github.com/Velliouras/StatMaker-Data/releases/tag/statmaker-data'}
                self.writes=[];self.events=[];self.head='head0';self.pending={};self.raced=False
                self.files=[{'type':'file','path':a['path'],'name':Path(a['path']).name} for a in self.document['artifacts']]
                self.files += [{'type':'file','path':a['path'],'name':Path(a['path']).name} for a in manifest(b'previous')['artifacts']]
                if missing_legacy:self.files=[]
            def pages(self,path):
                return [{'name':Path(a['path']).name,'url':'https://api.github.com/repos/Velliouras/StatMaker-Data/releases/assets/'+str(i)} for i,a in enumerate(self.document['artifacts'])]
            def json(self,method,path,body=None):
                if method=='GET':
                    if '/git/ref/heads/' in path:return {'object':{'sha':self.head}}
                    if '/git/commits/' in path:return {'tree':{'sha':'base-tree-'+self.head}}
                    if '/contents/data/statmaker/app_ready?' in path:return self.files
                    value=self.policy if '/contents/config/' in path else self.document
                    return {'content':base64.b64encode(json.dumps(value).encode()).decode(),'sha':'file-sha'}
                self.writes.append((method,path,copy.deepcopy(body)));self.events.append(method+' '+path)
                if method=='PATCH' and '/releases/' in path:
                    self.release.update(body);return self.release
                if method=='POST' and path.endswith('/git/trees'):
                    self.pending=body;return {'sha':'new-tree'}
                if method=='POST' and path.endswith('/git/commits'):return {'sha':'new-commit'}
                if method=='PATCH' and '/git/refs/' in path:
                    if race and not self.raced:
                        self.raced=True;self.head='head1'
                        raise HTTPError(path,422,'concurrent push',{},None)
                    for entry in self.pending['tree']:
                        if entry['path'].endswith('update_manifest.json'):self.document=json.loads(entry['content'])
                        else:self.policy=json.loads(entry['content'])
                    self.head=body['sha'];return {'object':{'sha':self.head}}
                raise AssertionError((method,path))
        api=CutoverApi();self.last_cutover_api=api
        def candidate(api,release,policy,document,root):
            return {**manifest(b'production',True),'storageTransport':'github-releases-v1'}
        def download(*args):
            api.events.append('download')
            if corrupt:raise ValueError('SHA mismatch')
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'config').mkdir();(root/'docs').mkdir()
            (root/'config/app_ready_storage_policy.json').write_text(json.dumps(POLICY))
            (root/'docs/storage-production-validation.md').write_text('Internal storage validation record.')
            with patch.object(storage,'release_for_tag',return_value=api.release),patch.object(storage,'to_release_manifest',side_effect=candidate),patch.object(storage,'download_verified',side_effect=download),redirect_stdout(io.StringIO()):
                storage.activate_production(root,api,expected or manifest(b'production')['contentVersion'])
        return api

    def test_cutover_commits_policy_and_manifest_together_after_verified_public_downloads(self):
        api=self.activate_fixture()
        tree=[w[2] for w in api.writes if w[1].endswith('/git/trees')][0]
        self.assertEqual({'config/app_ready_storage_policy.json',str(storage.MANIFEST)}, {r['path'] for r in tree['tree']})
        self.assertEqual('base-tree-head0',tree['base_tree'])
        self.assertEqual('releases',api.policy['mode'])
        self.assertEqual('active',api.document['releaseStorage']['mode'])
        self.assertEqual(4,len(api.document['releaseStorage']['legacyPaths']))
        self.assertEqual(manifest(b'production')['artifacts'],api.document['artifacts'])
        git_index=next(i for i,v in enumerate(api.events) if '/git/trees' in v)
        self.assertEqual(4,api.events[:git_index].count('download'))
        self.assertTrue(all(not r['path'].endswith('.zip') for r in tree['tree']))

    def test_cutover_retries_a_canonical_push_without_overwriting_its_tree(self):
        api=self.activate_fixture(race=True)
        trees=[w[2] for w in api.writes if w[1].endswith('/git/trees')]
        self.assertEqual(['base-tree-head0','base-tree-head1'],[t['base_tree'] for t in trees])
        self.assertEqual('active',api.document['releaseStorage']['mode'])

    def test_corrupt_release_download_cannot_switch_any_production_pointer(self):
        with self.assertRaisesRegex(ValueError,'SHA mismatch'):self.activate_fixture(corrupt=True)
        self.assertFalse(any('/git/' in w[1] for w in self.last_cutover_api.writes))
        self.assertEqual('legacy',self.last_cutover_api.policy['mode'])

    def test_missing_legacy_urls_prevent_cutover(self):
        with self.assertRaisesRegex(ValueError,'Frozen legacy bundles'):self.activate_fixture(missing_legacy=True)
        self.assertFalse(any('/git/' in w[1] for w in self.last_cutover_api.writes))

    def test_outdated_cutover_request_cannot_publish_or_replace_a_release(self):
        with self.assertRaisesRegex(ValueError,'changed before cutover'):self.activate_fixture(expected='old')
        self.assertEqual([],self.last_cutover_api.writes)

    def test_repeated_cutover_verifies_active_data_without_creating_new_commits(self):
        api=self.activate_fixture(already_active=True)
        self.assertEqual([],api.writes)
        self.assertEqual(2,api.events.count('download'))

    def test_readonly_consumers_select_and_hydrate_only_current_requested_bundle(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'config').mkdir();(root/storage.MANIFEST).parent.mkdir(parents=True)
            (root/'config/app_ready_storage_policy.json').write_text(json.dumps(POLICY))
            current=manifest(b'current',True);doc=manifest();doc.update(releaseStorage={'mode':'active'},releaseManifest=current)
            original=json.dumps(doc);(root/storage.MANIFEST).write_text(original)
            with patch.object(storage,'download_verified') as download:
                result=storage.read_effective_manifest(root,{'app_ready_stats_bundle'})
            self.assertEqual(current,result)
            self.assertEqual(1,download.call_count)
            self.assertEqual(current['artifacts'][0]['url'],download.call_args.args[0])
            self.assertEqual(original,(root/storage.MANIFEST).read_text())

    def run_preview(self, current, local=None, newer_during_publish=None):
        class PreviewApi:
            token='test-only'
            def __init__(self):
                self.writes=[]; self.reads=0
                self.release={'id':5,'draft':True,'tag_name':'statmaker-data-uat','html_url':'https://github.com/Velliouras/StatMaker-Data/releases/tag/statmaker-data-uat','body':'old description'}
            def json(self, method, path, body=None):
                if method=='GET':
                    self.reads+=1
                    doc=newer_during_publish if self.reads > 1 and newer_during_publish is not None else current
                    return {'sha':'current-file-sha','content':base64.b64encode(json.dumps(doc).encode()).decode()}
                self.writes.append((method,path,body))
                if method=='PATCH':
                    self.release.update(body)
                    return self.release
                return {'commit':{'sha':'published-preview'}}
            def pages(self,path):
                return [{'name':Path(a['path']).name,'url':'https://api.github.com/repos/Velliouras/StatMaker-Data/releases/assets/'+str(i)} for i,a in enumerate(current['artifacts'])]
        api=PreviewApi()
        def candidate(api,release,policy,document,root):
            result=copy.deepcopy(document)
            for item in result['artifacts']:
                item['url']=DOWNLOAD+'statmaker-data-uat/'+Path(item['path']).name
            return result
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'config').mkdir(); (root/'config/app_ready_storage_policy.json').write_text(json.dumps(POLICY))
            (root/'docs').mkdir(); (root/'docs/storage-uat-validation.md').write_text('Internal validation; no user-facing release notes.')
            (root/storage.MANIFEST).parent.mkdir(parents=True)
            (root/storage.MANIFEST).write_text(json.dumps(local or current))
            with patch.object(storage,'release_for_tag',return_value=api.release), patch.object(storage,'to_release_manifest',side_effect=candidate), patch.object(storage,'download_verified') as download, redirect_stdout(io.StringIO()):
                storage.preview(root,api,publish=True)
                return api, download.call_args_list

    def test_public_preview_uses_current_main_and_preserves_every_legacy_field(self):
        current=manifest(b'current')
        api, downloads=self.run_preview(current,local=manifest(b'old-branch'))
        writes=[w for w in api.writes if w[0]=='PUT']
        self.assertEqual(1,len(writes))
        published=json.loads(base64.b64decode(writes[0][2]['content']))
        for key,value in current.items(): self.assertEqual(value,published[key])
        self.assertEqual(current['contentVersion'],published['releaseManifest']['sourceLegacyContentVersion'])
        self.assertEqual('preview',published['releaseStorage']['mode'])
        self.assertEqual(4,len(downloads)) # both authenticated draft and anonymous public downloads
        self.assertEqual(2,sum(len(c.args)==4 for c in downloads))
        self.assertFalse(api.release['draft'])
        self.assertIn('no user-facing',api.release['body'])
        for method,path,body in api.writes:
            if method=='PATCH':
                self.assertEqual('statmaker-data-uat',body['tag_name'])
                self.assertEqual('main',body['target_commitish'])
                self.assertIn('draft',body)

    def test_preview_cannot_downgrade_active_production_release_storage(self):
        doc=manifest(); doc['releaseStorage']={'mode':'active'}
        with self.assertRaisesRegex(ValueError,'cannot be replaced'):
            self.run_preview(doc)

    def test_concurrent_new_generation_is_never_overwritten_by_preview(self):
        with self.assertRaisesRegex(ValueError,'Newer production generation'):
            self.run_preview(manifest(b'current'),newer_during_publish=manifest(b'newer'))

    def test_exact_two_bundle_contract_rejects_bad_hash_size_and_path(self):
        doc=manifest()
        self.assertIs(doc, storage.validate_manifest(doc, POLICY))
        for field, value in [('sha256','f'*64),('bytes',0),('bytes',2**30),('path','../escape.zip')]:
            bad=copy.deepcopy(doc); bad['artifacts'][0][field]=value
            with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                storage.validate_manifest(bad,POLICY)
        doc['artifacts'].pop()
        with self.assertRaises(ValueError): storage.validate_manifest(doc,POLICY)

    def test_only_exact_repository_transport_urls_are_accepted(self):
        name=Path(manifest()['artifacts'][0]['path']).name
        valid=[RAW+'data/statmaker/app_ready/'+name, DOWNLOAD+'statmaker-data/'+name, DOWNLOAD+'statmaker-data-uat/'+name]
        for url in valid: self.assertTrue(storage.trusted_asset_url(url,POLICY),url)
        invalid=['http://github.com/'+name, DOWNLOAD+'evil/'+name, DOWNLOAD+'statmaker-data/../'+name,
                 valid[0]+'?token=x',valid[1]+'#fragment',valid[1].replace('github.com','github.com.evil'),
                 valid[1].replace('github.com','user:password@github.com'), valid[1].replace('github.com','github.com:bad'),
                 valid[0].replace('/app_ready/','/app_ready/nested/'), valid[1].replace('StatMaker-Data','Other')]
        for url in invalid: self.assertFalse(storage.trusted_asset_url(url,POLICY),url)

    def test_signed_github_cdn_is_allowed_only_after_approved_initial_url(self):
        url='https://release-assets.githubusercontent.com/asset?signature=temporary'
        self.assertFalse(storage.trusted_asset_url(url,POLICY))
        self.assertTrue(storage.trusted_asset_url(url,POLICY,True))
        self.assertFalse(storage.trusted_asset_url(url.replace('https:','http:'),POLICY,True))

    def test_authentication_is_removed_before_asset_cdn_redirect(self):
        request=Request('https://api.github.com/repos/Velliouras/StatMaker-Data/releases/assets/1',headers={'Authorization':'Bearer secret'})
        redirected=storage.AssetRedirects(POLICY).redirect_request(request,None,302,'found',{},'https://objects.githubusercontent.com/asset?x=y')
        self.assertIsNone(redirected.get_header('Authorization'))
        with self.assertRaises(ValueError):
            storage.AssetRedirects(POLICY).redirect_request(request,None,302,'found',{},'https://evil.invalid/asset')

    def test_preview_used_only_if_corresponding_legacy_generation_still_matches(self):
        outer=manifest(); candidate=manifest(release=True)
        outer.update(releaseStorage={'mode':'preview'},releaseManifest=candidate)
        self.assertIs(outer,storage.effective_manifest(outer,True))
        candidate['sourceLegacyContentVersion']=outer['contentVersion']
        self.assertIs(candidate,storage.effective_manifest(outer,True))
        self.assertIs(outer,storage.effective_manifest(outer))
        outer['contentVersion']='newer'
        self.assertIs(outer,storage.effective_manifest(outer,True))

    def test_active_storage_never_silently_falls_back_to_frozen_legacy(self):
        doc=manifest(); doc['releaseStorage']={'mode':'active'}
        with self.assertRaises(ValueError): storage.effective_manifest(doc)

    def test_draft_release_is_reused_when_tag_lookup_returns_404(self):
        api=Api(); api.release={'id':5,'draft':True,'tag_name':'statmaker-data-uat'}
        original=api.json
        def lookup(method,path,body=None):
            if method=='GET': raise HTTPError(path,404,'missing',{},None)
            return original(method,path,body)
        api.json=lookup
        self.assertEqual(5,storage.release_for_tag(api,POLICY,'statmaker-data-uat',True)['id'])
        self.assertEqual([],api.writes)

    def test_identified_untagged_uat_draft_is_recovered_without_creating_duplicates(self):
        api=Api()
        api.release={'id':5,'draft':True,'tag_name':'untagged-temporary',
                     'name':'StatMaker data assets - UAT','body':'Internal storage validation record.'}
        def lookup(method,path,body=None):
            raise HTTPError(path,404,'missing',{},None)
        api.json=lookup
        self.assertEqual(5,storage.release_for_tag(api,POLICY,'statmaker-data-uat',True)['id'])
        self.assertEqual([],api.writes)

    def test_immutable_release_is_rejected(self):
        api=Api(); api.release['immutable']=True
        with self.assertRaises(ValueError): storage.release_for_tag(api,POLICY,'statmaker-data')

    def test_same_content_asset_is_reused_without_upload(self):
        api=Api(); item=manifest()['artifacts'][0]
        api.assets=[{'name':Path(item['path']).name,'state':'uploaded','size':item['bytes'],'digest':'sha256:'+item['sha256']}]
        self.assertIs(api.assets[0],storage.ensure_asset(api,api.release,POLICY,item,Path('/does-not-exist')))
        self.assertEqual([],api.writes)
        api.assets[0]['size']=1
        with self.assertRaises(ValueError): storage.ensure_asset(api,api.release,POLICY,item,Path('/does-not-exist'))

    def test_draft_candidate_uses_final_tag_url_instead_of_temporary_untagged_url(self):
        doc=manifest(); release={'id':11,'tag_name':'statmaker-data-uat','draft':True}
        with patch.object(storage,'verify_file',return_value=True), patch.object(storage,'ensure_asset',return_value={'browser_download_url':'https://github.com/Velliouras/StatMaker-Data/releases/download/untagged-temporary/stats.zip'}):
            result=storage.to_release_manifest(Api(),release,POLICY,doc,ROOT)
        for item in result['artifacts']:
            self.assertTrue(item['url'].startswith(DOWNLOAD+'statmaker-data-uat/'))

    def test_download_size_and_hash_are_verified_before_replacing_valid_file(self):
        item=manifest()['artifacts'][0]
        class Opener:
            def open(self,*args,**kwargs): return io.BytesIO(b'corrupted')
        with tempfile.TemporaryDirectory() as folder, patch.object(storage,'build_opener',return_value=Opener()):
            target=Path(folder)/'valid.zip'; target.write_bytes(b'old-valid')
            with self.assertRaises(ValueError): storage.download_verified(item['url'],target,item,POLICY)
            self.assertEqual(b'old-valid',target.read_bytes())
            self.assertFalse(target.with_suffix('.zip.download').exists())

    def test_credentials_cannot_be_sent_to_browser_or_foreign_api_url(self):
        item=manifest()['artifacts'][0]
        for url in [item['url'],'https://api.github.com/repos/other/repo/releases/assets/1']:
            with self.assertRaises(ValueError): storage.download_verified(url,'unused',item,POLICY,'secret')

    def test_unchanged_content_ignores_only_transport_and_check_timestamps(self):
        a=manifest(); b=manifest(release=True)
        b['generatedAt']='later'; b['contentVersion']='later'; b['metadata']['generatedAtUTC']='later'
        self.assertEqual(storage.semantic_manifest(a),storage.semantic_manifest(b))
        b['metadata']['domesticHistoryFingerprint']='new-history'
        self.assertNotEqual(storage.semantic_manifest(a),storage.semantic_manifest(b))

    def test_retention_preserves_current_previous_grace_and_unrelated_assets(self):
        api=Api(); current=manifest(b'new',True); previous=manifest(b'old',True)
        doc=manifest(); doc.update(releaseStorage={'mode':'active'},releaseManifest=current,releasePreviousManifest=previous)
        for i,item in enumerate(current['artifacts']+previous['artifacts']+manifest(b'orphan',True)['artifacts']):
            api.assets.append({'id':i,'name':Path(item['path']).name,'browser_download_url':item['url'],'created_at':'2026-12-29T08:00:00Z'})
        api.assets[-1]['created_at']='2026-12-29T11:59:00Z'
        api.assets.append({'id':99,'name':'user-important.txt','browser_download_url':'other','created_at':'2026-12-29T08:00:00Z'})
        removed=storage.prune_assets(api,POLICY,doc,datetime(2026,12,29,12,tzinfo=timezone.utc))
        self.assertEqual([api.assets[4]['name']],removed)
        self.assertTrue(all(w[1].endswith('/4') for w in api.writes))

    def test_draft_assets_are_never_pruned(self):
        api=Api(); api.release['draft']=True
        self.assertEqual([],storage.prune_assets(api,POLICY,manifest()))

    def test_workspace_preserves_frozen_legacy_and_removes_new_zip_from_git_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); (root/'config').mkdir(); (root/'config/app_ready_storage_policy.json').write_text(json.dumps({**POLICY,'mode':'releases'}))
            doc=manifest()
            (root/storage.MANIFEST).parent.mkdir(parents=True)
            for kind,item in zip(['stats','betting'],doc['artifacts']): (root/item['path']).write_bytes(b'first'+kind.encode())
            (root/storage.MANIFEST).write_text(json.dumps(doc))
            for args in [('init','-q'),('config','user.name','test'),('config','user.email','test@example.invalid'),('add','.'),('commit','-qm','seed')]:
                subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)
            try:
                storage.prepare_workspace(root)
                for item in doc['artifacts']: (root/item['path']).unlink() # simulate old pruning
                changed=manifest(b'new')
                for kind,item in zip(['stats','betting'],changed['artifacts']): (root/item['path']).write_bytes(b'new'+kind.encode())
                (root/storage.MANIFEST).write_text(json.dumps(changed))
                with patch.object(storage,'to_release_manifest',side_effect=lambda a,b,c,m,r: manifest(b'new',True)) as upload:
                    storage.finalize_workspace(root,Api())
                    storage.finalize_workspace(root,Api())
                    self.assertEqual(1,upload.call_count)
                published=json.loads((root/storage.MANIFEST).read_text())
                self.assertEqual(doc['artifacts'],published['artifacts'])
                self.assertEqual(manifest(b'new',True)['artifacts'],published['releaseManifest']['artifacts'])
                for item in doc['artifacts']: self.assertTrue((root/item['path']).is_file())
                for item in changed['artifacts']: self.assertFalse((root/item['path']).exists())
                # Retry from a clean Git reset must replace the saved context.
                subprocess.run(['git','reset','--hard','HEAD'],cwd=root,check=True,capture_output=True)
                storage.prepare_workspace(root)
                self.assertEqual(doc,json.loads((root/storage.MANIFEST).read_text()))
            finally: storage.context_path(root).unlink(missing_ok=True)

    def test_metadata_only_active_generation_is_byte_for_byte_noop(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); (root/'config').mkdir(); (root/'config/app_ready_storage_policy.json').write_text(json.dumps({**POLICY,'mode':'releases'}))
            active=manifest(release=True); doc=manifest(); doc.update(releaseStorage={'mode':'active','legacyPaths':[]},releaseManifest=active)
            (root/storage.MANIFEST).parent.mkdir(parents=True)
            raw=json.dumps(doc,indent=3)+'\n'; (root/storage.MANIFEST).write_text(raw)
            for kind,item in zip(['stats','betting'],active['artifacts']): (root/item['path']).write_bytes(b'first'+kind.encode())
            try:
                storage.prepare_workspace(root)
                work=json.loads((root/storage.MANIFEST).read_text()); work['generatedAt']='later';work['contentVersion']='later'
                (root/storage.MANIFEST).write_text(json.dumps(work))
                with patch.object(storage,'to_release_manifest',side_effect=AssertionError('must not upload')):
                    storage.finalize_workspace(root,Api())
                self.assertEqual(raw,(root/storage.MANIFEST).read_text())
            finally: storage.context_path(root).unlink(missing_ok=True)


if __name__ == '__main__': unittest.main()
