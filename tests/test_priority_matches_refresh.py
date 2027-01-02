import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts/api_budget_runtime'))
from scripts.refresh_priority_matches import refresh, merge_matches, standings, due, current_policy, refresh_live_goals, FOLDER
from api_football_budget import BudgetStop

NOW = datetime(2026,10,25,19,0,tzinfo=timezone.utc)


def fixture(fid=1, league=39, season=2026, status='FT', goals=(2,1)):
    return {'fixture':{'id':fid,'date':NOW.isoformat(),'status':{'short':status}},
            'league':{'id':league,'season':season,'round':'Regular Season - 10'},
            'teams':{'home':{'id':10,'name':'Provider Home'},'away':{'id':11,'name':'Away'}},
            'goals':{'home':goals[0],'away':goals[1]}}


class FakeProvider:
    def __init__(self, stop=None):self.calls=0;self.requests=[];self.stop=stop
    def get(self, endpoint, params, tier):
        if tier==self.stop:raise BudgetStop('test exhausted')
        self.calls+=1;self.requests.append((endpoint,params,tier))
        return [fixture(league=params.get('league',39))] if endpoint=='fixtures' else []


class PriorityRefreshTest(unittest.TestCase):
    def test_verified_clock_and_added_time_survive_the_priority_merge(self):
        raw = fixture(status='2H')
        raw['fixture']['status'].update(elapsed=90, extra=3)
        match = merge_matches([], [raw], 39, 2026, 'E0', {})[0]
        self.assertEqual((90,3), (match['elapsed'],match['extra_time']))

    def test_live_scorers_are_fetched_once_and_finalized_without_repeated_history_calls(self):
        match = merge_matches([], [fixture(status='2H',goals=(1,0))],39,2026,'E0',{})[0]
        doc = {'fixtures':[match]}
        class Events:
            calls = 0
            def get(self, endpoint, params, tier):
                self.calls += 1
                return [{'type':'Goal','detail':'Normal Goal','team':{'id':10},
                         'player':{'name':'Verified Player'},'time':{'elapsed':38,'extra':0}}]
        provider = Events()
        refresh_live_goals(doc,provider,'primary',NOW)
        self.assertEqual('Verified Player',match['goal_events'][0]['player'])
        refresh_live_goals(doc,provider,'primary',NOW+timedelta(minutes=5))
        self.assertEqual(1,provider.calls)
        match['status']='FT'
        refresh_live_goals(doc,provider,'primary',NOW+timedelta(minutes=10))
        refresh_live_goals(doc,provider,'primary',NOW+timedelta(days=1))
        self.assertEqual(2,provider.calls)

    def test_verified_zero_goals_do_not_rewrite_final_receipts(self):
        match = merge_matches([], [fixture(goals=(0,0))],39,2026,'E0',{})[0]
        match['live_goal_tracking'] = True
        provider = FakeProvider()
        refresh_live_goals({'fixtures':[match]},provider,'primary',NOW)
        before = json.loads(json.dumps(match))
        refresh_live_goals({'fixtures':[match]},provider,'primary',NOW+timedelta(days=1))
        self.assertEqual(before, match)
        self.assertEqual(0, provider.calls)
        match['status'] = 'AET'
        refresh_live_goals({'fixtures':[match]},provider,'primary',NOW+timedelta(days=1))
        self.assertEqual('AET', match['goal_events_status'])

    def test_one_leagues_refresh_keeps_untouched_leagues_byte_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.setup_root(root)
            self.run_refresh(root, FakeProvider())
            path = root/FOLDER/'P1.json'
            before = path.read_bytes()
            provider = FakeProvider()
            self.run_refresh(root, provider, NOW+timedelta(minutes=15))
            self.assertGreater(provider.calls, 0)
            self.assertEqual(before, path.read_bytes())
            updated = json.loads((root/FOLDER/'E0.json').read_text())
            self.assertEqual((NOW+timedelta(minutes=15)).isoformat(), updated['resultsCheckedAtUTC'])

    def test_var_correction_clears_scorers_without_spending_a_request(self):
        match = merge_matches([], [fixture(status='2H',goals=(0,0))],39,2026,'E0',{})[0]
        match.update(goal_events=[{'player':'Removed goal'}],goal_events_score=[1,0])
        provider = FakeProvider()
        refresh_live_goals({'fixtures':[match]},provider,'primary',NOW)
        self.assertEqual([],match['goal_events'])
        self.assertEqual(0,provider.calls)

    def test_incomplete_goal_response_never_publishes_partial_player_names(self):
        match = merge_matches([], [fixture(status='1H',goals=(1,0))],39,2026,'E0',{})[0]
        provider = FakeProvider()
        refresh_live_goals({'fixtures':[match]},provider,'primary',NOW)
        self.assertNotIn('goal_events',match)

    def test_event_allowance_preserves_the_existing_provider_budget(self):
        matches = merge_matches([], [fixture(i,status='1H',goals=(1,0)) for i in (1,2)],39,2026,'E0',{})
        provider = FakeProvider()
        refresh_live_goals({'fixtures':matches},provider,'primary',NOW,allowance=1)
        self.assertEqual(1,provider.calls)

    def setup_root(self, root):
        tiers={'primary':{'resultsMinutes':15,'standingsMinutes':30},'europe':{'resultsMinutes':30,'standingsMinutes':60},'background':{'resultsMinutes':60,'standingsMinutes':120}}
        rows={
              str(i):dict(code=c,season=2026,country=c,competition=c,displaySeason='2026-2027',tier=t)
              for i,c,t in ((39,'E0','primary'),(94,'P1','europe'),(71,'B1','background'))}
        (root/'config').mkdir()
        (root/'config/api_football_refresh_policy.json').write_text(json.dumps({'tiers':tiers,'leagueIds':rows}))

    def run_refresh(self, root, provider, now=NOW):
        with contextlib.redirect_stdout(io.StringIO()):return refresh(root,provider,now)

    def test_all_three_tiers_and_no_early_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.setup_root(root);first=FakeProvider();self.run_refresh(root,first)
            self.assertEqual([t for e,p,t in first.requests if 'season' in p and e=='fixtures'],['primary','europe','background'])
            second=FakeProvider();self.run_refresh(root,second,NOW+timedelta(minutes=8))
            self.assertEqual(second.calls,0)
            third=FakeProvider();self.run_refresh(root,third,NOW+timedelta(minutes=15))
            self.assertEqual(third.calls,3)
            e=json.loads((root/FOLDER/'E0.json').read_text());p=json.loads((root/FOLDER/'P1.json').read_text())
            self.assertNotEqual(e['resultsCheckedAtUTC'],p['resultsCheckedAtUTC'])

    def test_five_minute_and_event_wakeups_do_not_multiply_provider_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.setup_root(root);self.run_refresh(root,FakeProvider())
            calls=[]
            for minute in (5,8,10,15,16,20,25,30):
                provider=FakeProvider();self.run_refresh(root,provider,NOW+timedelta(minutes=minute))
                calls.append(provider.calls)
            # Only the 15-minute results bucket and 30-minute table bucket spend quota.
            self.assertEqual(calls,[0,0,0,3,0,0,0,4])

    def test_primary_five_minute_final_detection_uses_only_one_date_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            path = root / 'config/api_football_refresh_policy.json'
            policy = json.loads(path.read_text())
            policy['tiers']['primary']['resultsMinutes'] = 5
            path.write_text(json.dumps(policy))
            self.run_refresh(root, FakeProvider(), NOW)
            provider = FakeProvider()
            self.run_refresh(root, provider, NOW + timedelta(minutes=5))
            self.assertEqual(provider.calls, 1)
            self.assertEqual(provider.requests[0][1]['date'], NOW.date().isoformat())
            self.assertEqual(provider.requests[0][2], 'primary')

    def test_live_europe_results_reuse_the_same_global_date_query_at_five_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.setup_root(root);self.run_refresh(root,FakeProvider())
            path=root/FOLDER/'P1.json';doc=json.loads(path.read_text())
            doc['fixtures'][0].update(status='1H',home_goals=0,away_goals=0)
            path.write_text(json.dumps(doc))
            class LiveProvider(FakeProvider):
                def get(self, endpoint, params, tier):
                    result=super().get(endpoint,params,tier)
                    if endpoint=='fixtures' and 'date' in params:
                        return result+[fixture(league=94,status='1H',goals=(0,0))]
                    return result
            provider=LiveProvider();now=NOW+timedelta(minutes=5)
            self.run_refresh(root,provider,now)
            self.assertEqual(1,provider.calls)
            self.assertEqual(now.isoformat(),json.loads(path.read_text())['resultsCheckedAtUTC'])

    def test_completion_fallback_has_no_self_or_watchdog_loop(self):
        doc=yaml.safe_load((ROOT/'.github/workflows/priority-results-standings.yml').read_text())
        triggers=doc.get('on',doc.get(True))
        self.assertEqual(triggers['schedule'],[{'cron':'2-59/5 * * * *'}])
        fallback=triggers['workflow_run']
        self.assertEqual(fallback['types'],['completed']);self.assertEqual(fallback['branches'],['main'])
        self.assertEqual(fallback['workflows'], ['Domestic Lineup Watch'])
        self.assertNotIn('UEFA Current Stats Refresh', fallback['workflows'])
        self.assertNotIn(doc['name'],fallback['workflows'])
        self.assertNotIn('Live Settlement Watchdog',fallback['workflows'])
        self.assertIn('workflow_run.head_repository.full_name == github.repository',doc['jobs']['refresh']['if'])
        self.assertEqual(doc['jobs']['refresh']['concurrency']['group'],'statmaker-priority-results-standings')
        self.assertFalse(doc['jobs']['refresh']['concurrency']['cancel-in-progress'])

    def test_background_quota_stop_keeps_verified_priority_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.setup_root(root);index=self.run_refresh(root,FakeProvider(stop='background'))
            self.assertTrue(index['providerStops'])
            self.assertEqual(json.loads((root/FOLDER/'E0.json').read_text())['fixtures'][0]['home_goals'],2)

    def test_full_season_preserved_across_partial_date_response(self):
        old=merge_matches([], [fixture(i) for i in range(1,81)],39,2026,'E0',{10:'Canonical Home'})
        old[0]['normalized_stats']={'HS':15}
        merged=merge_matches(old,[fixture(1,goals=(3,1)),fixture(500,season=2025)],39,2026,'E0',{10:'Canonical Home'})
        self.assertEqual(len(merged),80);self.assertEqual(merged[0]['home_team'],'Canonical Home')
        self.assertEqual(merged[0]['normalized_stats'],{'HS':15});self.assertEqual(merged[0]['home_goals'],3)

    def test_unverified_scores_do_not_erase_finals(self):
        old=merge_matches([], [fixture()],39,2026,'E0',{})
        for bad in (fixture(status='NS',goals=(None,None)),fixture(goals=(None,None))):
            self.assertEqual(merge_matches(old,[bad],39,2026,'E0',{}),old)

    def test_correct_season_and_multi_group_standings(self):
        item={'rank':1,'team':{'id':10,'name':'Provider Home'},'all':{'played':4,'win':3,'draw':1,'lose':0,'goals':{'for':8,'against':2}},'points':10}
        raw=[{'league':{'id':39,'season':2026,'standings':[[item],[{**item,'team':{'id':11,'name':'Away'}}]]}}]
        table,single=standings(raw,39,2026,{10:'Canonical Home'})
        self.assertEqual(table[0]['team'],'Canonical Home');self.assertFalse(single)
        self.assertEqual(standings(raw,39,2025,{}),([],False))

    def test_utc_and_cadence_boundaries(self):
        self.assertFalse(due(NOW.isoformat(),15,NOW+timedelta(minutes=14,seconds=59)))
        self.assertTrue(due(NOW.isoformat(),15,NOW+timedelta(minutes=15)))
        self.assertTrue(due((NOW+timedelta(seconds=90)).isoformat(),15,NOW+timedelta(minutes=15,seconds=30)))
        self.assertFalse(due((NOW+timedelta(minutes=1)).isoformat(),15,NOW+timedelta(minutes=8)))

    def test_season_rollover_uses_the_catalogue_including_single_year_leagues(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);self.setup_root(root)
            folder=root/'data/statmaker/domestic_enriched';folder.mkdir(parents=True)
            rows=[dict(league_code=c,lifecycle='active',stats_role='current_target',api_football_league_id=i,
                       api_football_season=y,app_season=label,country=country,league=c)
                  for c,i,y,label,country in [('E0',39,2027,'2027-2028','England'),('SWE',113,2027,'2027','Sweden')]]
            (folder/'index.json').write_text(json.dumps({'leagues':rows}))
            policy=current_policy(root,json.loads((root/'config/api_football_refresh_policy.json').read_text()))
            self.assertEqual(policy['leagueIds']['39']['season'],2027)
            self.assertEqual(policy['leagueIds']['113']['displaySeason'],'2027')

    def test_every_provider_workflow_has_startup_guard_and_write_permission(self):
        found=[]
        for p in (ROOT/'.github/workflows').glob('*.yml'):
            text=p.read_text()
            if 'API_FOOTBALL_KEY' not in text:continue
            found.append(p.name);doc=yaml.safe_load(text)
            self.assertEqual(str(doc['env']['STATMAKER_API_BUDGET_ENFORCE']).lower(),'true',p.name)
            self.assertIn('scripts/api_budget_runtime',doc['env']['PYTHONPATH'],p.name)
            self.assertEqual(doc['permissions']['contents'],'write',p.name)
            for job in doc['jobs'].values():
                for step in job.get('steps',[]):
                    sparse=step.get('with',{}).get('sparse-checkout')
                    if sparse:self.assertTrue('/scripts/' in sparse or 'scripts/api_budget_runtime/' in sparse,p.name)
                    for line in step.get('run','').splitlines():
                        if 'PYTHONPATH=' in line:self.assertIn('api_budget_runtime',line,p.name)
        self.assertGreaterEqual(len(found),30)


if __name__=='__main__':unittest.main()

