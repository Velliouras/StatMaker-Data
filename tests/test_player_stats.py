import json,tempfile,unittest,os,sys
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import refresh_player_stats as m

class Response:
 def __init__(self,value):self.data=json.dumps(value).encode()
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def read(self):return self.data

def player(pid=1):return {'id':pid,'name':'Player '+str(pid),'firstname':'Full','lastname':'Name'}
def block(team=10,league=197,season=2026):return {'team':{'id':team,'name':'Team '+str(team)},'league':{'id':league,'season':season},'games':{'minutes':90,'appearences':1,'lineups':1,'position':'Midfielder','rating':'7.5'},'goals':{'total':0},'passes':{'total':107,'accuracy':98}}
def raw_fixture(fid=100):return {'fixture':{'id':fid,'date':'2026-12-10T20:00:00+00:00','status':{'short':'FT'}},'league':{'id':197,'season':2026,'round':'League Stage - 1'},'teams':{'home':{'id':10,'name':'Home'},'away':{'id':20,'name':'Away'}}}
def fixture_sides():return [{'team':{'id':tid},'players':[{'player':player(tid),'statistics':[dict(block(tid),games={'minutes':90,'substitute':False,'position':'Midfielder','rating':'7.5'})]}]}for tid in (10,20)]

class PlayerStatsTest(unittest.TestCase):
 def root(self,tmp):
  p=Path(tmp);(p/'config').mkdir();m.write(p/'config/api_football_refresh_policy.json',{'leagueIds':{'197':{'code':'G1','country':'Greece','competition':'Super League','season':2026,'displaySeason':'2026-2027'}}});return p
 def test_null_is_not_zero_and_accuracy_is_interpreted_by_endpoint(self):
  b=block();v=m.values(b)
  self.assertEqual(0,v[m.FIELD_KEYS.index('goals')]);self.assertIsNone(v[m.FIELD_KEYS.index('assists')])
  fv=m.values(b,True);self.assertEqual(98,fv[-1]);self.assertAlmostEqual(100*98/107,fv[m.FIELD_KEYS.index('pass_accuracy')])
  self.assertEqual(98,v[m.FIELD_KEYS.index('pass_accuracy')]);self.assertIsNone(v[-1])
 def test_transfer_blocks_keep_exact_competition_and_team(self):
  out=m.season_players([{'player':player(),'statistics':[block(),block(20),block(30,2)]}],197,2026)
  self.assertEqual([10,20],[s['teamId']for s in out[0]['statistics']])
 def test_fixture_identity_and_duplicate_players_fail_closed(self):
  f=m.pending_fixture(raw_fixture(),197,2026)
  self.assertEqual(2,len(m.fixture_players(fixture_sides(),f)))
  bad=fixture_sides();bad[1]['team']['id']=99
  with self.assertRaises(ValueError):m.fixture_players(bad,f)
  bad=fixture_sides();bad[0]['players']*=2
  with self.assertRaises(ValueError):m.fixture_players(bad,f)
 def test_day_cap_and_shared_stop_preserve_resumable_state(self):
  class BudgetStop(SystemExit):pass
  state={'day':'2026-12-15','used':3};c=m.Client(state,8,4,'key',datetime(2026,12,15,tzinfo=timezone.utc),lambda *a,**k:Response({'response':[]}))
  self.assertIsNotNone(c.get('players'));self.assertIsNone(c.get('players'));self.assertEqual(4,state['used'])
  c=m.Client({},8,100,'key',datetime(2026,12,15,tzinfo=timezone.utc),lambda *a,**k:(_ for _ in ()).throw(BudgetStop()))
  self.assertIsNone(c.get('players'));self.assertEqual(0,c.calls);self.assertEqual('shared-budget',c.stopped)
 def test_time_budget_leaves_room_to_publish_instead_of_losing_progress_to_runner_timeout(self):
  c=m.Client({},1200,1800,'key',datetime(2026,12,15,tzinfo=timezone.utc),lambda *a,**k:Response({'response':[]}))
  with patch.object(m.time,'monotonic',return_value=c.started+24*60+1):
   self.assertIsNone(c.get('players'));self.assertEqual(0,c.calls);self.assertEqual('player-time-budget',c.stopped)
 def test_unsupported_bulk_endpoint_falls_back_to_fixture_players(self):
  from urllib.parse import urlparse,parse_qs
  paths=[]
  def api(req,**kw):
   path=urlparse(req.full_url).path;q=parse_qs(urlparse(req.full_url).query);paths.append(path)
   if path=='/leagues':return Response({'response':[{'league':{'id':197},'seasons':[{'year':2026,'coverage':{'players':True,'fixtures':{'statistics_players':True}}}]}]})
   if path=='/players':return Response({'response':[{'player':player(),'statistics':[block()]}],'paging':{'current':1,'total':1}})
   if path=='/fixtures':return Response({'response':[raw_fixture()]})
   if path=='/fixtures/players':return Response({'response':fixture_sides()})
   raise AssertionError(path)
  with tempfile.TemporaryDirectory()as tmp,patch.dict(os.environ,{'API_FOOTBALL_KEY':'test'}):
   report=m.refresh(self.root(tmp),20,datetime(2026,12,15,tzinfo=timezone.utc),api)
   self.assertFalse(report['batchSupported']);self.assertEqual(1,report['matches']);self.assertIn('/fixtures/players',paths)
 def test_pagination_completes_and_published_asset_hashes_match(self):
  from urllib.parse import urlparse,parse_qs
  requests=[]
  def api(req,**kw):
   path=urlparse(req.full_url).path;q=parse_qs(urlparse(req.full_url).query);requests.append((path,q))
   if path=='/leagues':return Response({'response':[{'league':{'id':197},'seasons':[{'year':2026,'coverage':{'players':True,'fixtures':{'statistics_players':True}}}]}]})
   if path=='/players':
    page=int(q['page'][0]);return Response({'response':[{'player':player(page),'statistics':[block()]}],'paging':{'current':page,'total':2}})
   if path=='/fixtures'and'ids'in q:return Response({'response':[dict(raw_fixture(),players=fixture_sides())]})
   if path=='/fixtures':return Response({'response':[raw_fixture()]})
   raise AssertionError(path)
  with tempfile.TemporaryDirectory()as tmp,patch.dict(os.environ,{'API_FOOTBALL_KEY':'test'}):
   root=self.root(tmp);report=m.refresh(root,20,datetime(2026,12,15,tzinfo=timezone.utc),api)
   self.assertEqual(1,report['ready']);self.assertEqual(1,report['matches']);self.assertTrue(report['batchSupported'])
   index=m.load(root/'data/statmaker/players/index.json',{});entry=index['competitions'][0]
   import hashlib
   raw=(root/entry['path']).read_bytes();self.assertEqual(entry['sha256'],hashlib.sha256(raw).hexdigest())
   import gzip
   doc=json.loads(gzip.decompress(raw));self.assertEqual(2,len(doc['players']));self.assertEqual(1,len(doc['fixtures']))
   before=len(requests);m.refresh(root,20,datetime(2026,12,15,1,tzinfo=timezone.utc),api);self.assertEqual(before,len(requests))
 def test_partial_pages_resume_without_replacing_a_complete_snapshot(self):
  from urllib.parse import urlparse,parse_qs
  def api(req,**kw):
   path=urlparse(req.full_url).path;q=parse_qs(urlparse(req.full_url).query)
   if path=='/leagues':return Response({'response':[{'league':{'id':197},'seasons':[{'year':2026,'coverage':{'players':True}}]}]})
   page=int(q['page'][0]);return Response({'response':[{'player':player(page),'statistics':[block()]}],'paging':{'current':page,'total':3}})
  with tempfile.TemporaryDirectory()as tmp,patch.dict(os.environ,{'API_FOOTBALL_KEY':'test'}):
   root=self.root(tmp);now=datetime(2026,12,15,tzinfo=timezone.utc);m.refresh(root,4,now,api)
   d=m.load(root/'data/statmaker/players/store/G1-2026.json',{});self.assertFalse(d['seasonComplete']);self.assertEqual(1,len(d['players']))
   m.refresh(root,8,now,api);d=m.load(root/'data/statmaker/players/store/G1-2026.json',{});self.assertTrue(d['seasonComplete']);self.assertEqual(3,len(d['players']))
 def test_out_of_range_provider_page_keeps_partial_data_and_is_not_marked_complete(self):
  from urllib.parse import urlparse,parse_qs
  def api(req,**kw):
   path=urlparse(req.full_url).path;q=parse_qs(urlparse(req.full_url).query)
   if path=='/leagues':return Response({'response':[{'league':{'id':197},'seasons':[{'year':2026,'coverage':{'players':True}}]}]})
   page=int(q['page'][0]);return Response({'response':[{'player':player(page),'statistics':[block()]}],'paging':{'current':page,'total':3 if page==1 else 1}})
  with tempfile.TemporaryDirectory()as tmp,patch.dict(os.environ,{'API_FOOTBALL_KEY':'test'}):
   root=self.root(tmp);report=m.refresh(root,20,datetime(2026,12,15,tzinfo=timezone.utc),api)
   doc=m.load(root/'data/statmaker/players/store/G1-2026.json',{})
   self.assertFalse(doc['seasonComplete']);self.assertEqual(1,len(doc['players']));self.assertEqual(0,report['ready'])
   self.assertEqual('Invalid player pagination',report['errors'][0]['error'])
 def test_bulk_support_is_per_competition(self):
  from urllib.parse import urlparse,parse_qs
  def api(req,**kw):
   path=urlparse(req.full_url).path;q=parse_qs(urlparse(req.full_url).query)
   if path=='/leagues':return Response({'response':[{'league':{'id':lid},'seasons':[{'year':2026,'coverage':{'fixtures':{'statistics_players':True}}}]}for lid in(197,198)]})
   lid=int(q.get('league',['197'])[0]);fid=100 if lid==197 else 200
   if path=='/fixtures'and'ids'in q:
    fid=int(q['ids'][0].split('-')[0]);raw=raw_fixture(fid);raw['league']['id']=197 if fid==100 else 198
    return Response({'response':[dict(raw,players=fixture_sides())if fid==200 else raw]})
   if path=='/fixtures':
    raw=raw_fixture(fid);raw['league']['id']=lid;return Response({'response':[raw]})
   if path=='/fixtures/players':return Response({'response':fixture_sides()})
   raise AssertionError(path)
  with tempfile.TemporaryDirectory()as tmp,patch.dict(os.environ,{'API_FOOTBALL_KEY':'test'}):
   root=self.root(tmp);p=root/'config/api_football_refresh_policy.json';policy=m.load(p,{})
   policy['leagueIds']['198']=dict(policy['leagueIds']['197'],code='TWO');m.write(p,policy)
   report=m.refresh(root,20,datetime(2026,12,15,tzinfo=timezone.utc),api)
   state=m.load(root/'data/statmaker/players/state.json',{})
   self.assertFalse(state['competitions']['G1-2026']['batchSupported']);self.assertTrue(state['competitions']['TWO-2026']['batchSupported'])
   self.assertEqual(2,report['matches']);self.assertTrue(report['batchSupported'])

if __name__=='__main__':unittest.main()
