import copy,json,sys,tempfile,unittest
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import refresh_national_cups as c

class NationalCupTests(unittest.TestCase):
    now=datetime(2026,12,15,17,tzinfo=timezone.utc)
    def raw(self,cup,number=1,status='FT',season=2026):
        return {'league':{'id':cup['id'],'season':season,'round':'Round of 16'},
            'fixture':{'id':number,'date':'2026-12-01T18:00:00Z' if status=='FT' else '2026-12-16T18:00:00Z','status':{'short':status}},
            'teams':{'home':{'id':1,'name':'A','logo':'a.png','winner':True},'away':{'id':2,'name':'B','logo':'b.png','winner':False}},
            'goals':{'home':1,'away':0},'score':{'halftime':{'home':0,'away':0},'fulltime':{'home':1,'away':0}}}
    def metadata(self,cup):
        return {'league':{'id':cup['id'],'type':'Cup','name':cup['names'][0]},'country':{'name':cup['country']},
            'seasons':[{'year':2026,'coverage':{'fixtures':{'events':True,'statistics_fixtures':True},'players':True,'odds':True}}]}
    def provider(self,cup,calls):
        def get(endpoint,**params):
            calls.append((endpoint,params))
            if endpoint=='leagues':return [self.metadata(cup)]
            if endpoint=='fixtures':
                if params['league']==cup['id'] and params['season']==2026:return [self.raw(cup),self.raw(cup,2,'NS')]
                return []
            if endpoint=='fixtures/statistics':return [{'team':{'id':1},'statistics':[{'type':'Total Shots','value':12}]}]
            return []
        return get
    def test_zero_metric_mean_produces_zero_instead_of_negative_counts(self):
        self.assertEqual(c.greek.poisson(c.greek.random.Random(1),0),0)
        with self.assertRaises(ValueError):c.greek.poisson(c.greek.random.Random(1),-1)
    def test_requested_countries_have_unique_verified_identities(self):
        self.assertEqual(len(c.CUPS),9)
        self.assertEqual(len({x['code']for x in c.CUPS}),9)
        for cup in c.CUPS:self.assertEqual(c.verified_metadata([self.metadata(cup)],cup)['league']['id'],cup['id'])
    def test_wrong_provider_country_name_or_season_cannot_be_published(self):
        cup=c.CUPS[0]
        for field,value in [('id',999),('name','Premier League'),('type','League')]:
            raw=self.metadata(cup);raw['league'][field]=value
            with self.assertRaises(ValueError):c.verified_metadata([raw],cup)
        raw=self.metadata(cup);raw['country']['name']='Spain'
        with self.assertRaises(ValueError):c.verified_metadata([raw],cup)
    def test_snapshots_are_scoped_and_do_not_invent_probabilities_for_unknown_teams(self):
        with tempfile.TemporaryDirectory()as directory:
            root=Path(directory)
            for cup in c.CUPS[:2]:
                calls=[];doc=c.refresh_one(root,cup,self.provider(cup,calls),10,self.now)
                self.assertLessEqual(len(calls),10)
                self.assertTrue(all(f['competitionCode']==cup['code']for f in doc['fixtures']))
                self.assertEqual(len(doc['fixtures']),2)
                self.assertNotIn('simulation',doc['fixtures'][1])
                self.assertEqual(doc['tournament']['status'],'unavailable')
                self.assertEqual(doc['playerDataset']['code'],cup['code'])
            self.assertEqual(len(list((root/'data/statmaker/cups_uat').glob('*-2026.json'))),2)
    def test_player_paging_stops_at_the_declared_last_page(self):
        cup=c.CUPS[0];calls=[];base=self.provider(cup,calls)
        def get(endpoint,**params):
            if endpoint=='players':
                calls.append((endpoint,params));get.pages_total=2
                return [{}]*20
            get.pages_total=1
            return base(endpoint,**params)
        with tempfile.TemporaryDirectory()as directory,patch.object(c,'season_players',return_value=[]):
            doc=c.refresh_one(Path(directory),cup,get,10,self.now)
            self.assertEqual([p['page']for e,p in calls if e=='players'],[1,2])
            self.assertTrue(doc['playerDataset']['seasonComplete'])
            self.assertLessEqual(len(calls),10)
    def test_request_cap_and_failure_preserve_previous_snapshot(self):
        cup=c.CUPS[0]
        with tempfile.TemporaryDirectory()as directory:
            root=Path(directory);target=root/'data/statmaker/cups_uat'/f"{cup['code']}-2026.json"
            target.parent.mkdir(parents=True);target.write_text('{"previous":true}')
            calls=[]
            with self.assertRaises(RuntimeError):c.refresh_one(root,cup,self.provider(cup,calls),1,self.now)
            self.assertEqual(len(calls),1);self.assertEqual(json.loads(target.read_text()),{'previous':True})
    def test_quotes_require_exact_market_id_name_fixture_and_cup(self):
        f={'id':1,'apiLeagueId':45,'home':'A','away':'B'}
        block={'fixture':{'id':1},'league':{'id':45,'season':2026},'update':'2026-12-15T16:00:00Z',
            'bookmakers':[{'id':8,'name':'Bet365','bets':[{'id':45,'name':'Corners Over Under','values':[{'value':'Over 7.5','odd':'1.47'}]}]}]}
        quote=c.normalized_quotes([block],[f],self.now)[1][0]
        self.assertEqual(quote['odd'],1.47);self.assertEqual(quote['line'],7.5);self.assertEqual(quote['market'],'MATCH_CORNERS')
        wrong=copy.deepcopy(block);wrong['league']['id']=143
        self.assertFalse(c.normalized_quotes([wrong],[f],self.now))
        wrong=copy.deepcopy(block);wrong['bookmakers'][0]['bets'][0]['name']='Cards Over/Under'
        self.assertFalse(c.normalized_quotes([wrong],[f],self.now))
        wrong=copy.deepcopy(block);wrong['fixture']['id']=2
        self.assertFalse(c.normalized_quotes([wrong],[f],self.now))

if __name__=='__main__':unittest.main()
