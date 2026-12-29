from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from scripts.schedule_match_details import refresh, FOLDER, cards, statistics

class MatchDetailsTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.now=datetime(2026,12,19,21,0,tzinfo=timezone.utc)
    def docs(self,n=1,status='2H',start=None):
        return {'G1':dict(leagueCode='G1',apiFootballLeagueId=197,season=2026,resultsCheckedAtUTC=self.now.isoformat(),
            fixtures=[dict(fixture_id=i+1,date_utc=(start or self.now-timedelta(hours=1)).isoformat(),
                home_team='Home',away_team='Away',home_team_id=100,away_team_id=200,status=status,
                home_goals=1,away_goals=0,normalized_stats={})for i in range(n)])}
    def raw(self,fid,status='2H',events=None,stats=True):
        return dict(fixture=dict(id=fid,status=dict(short=status,elapsed=62,extra=2)),league=dict(id=197,season=2026),
            teams=dict(home=dict(id=100),away=dict(id=200)),goals=dict(home=1,away=0),
            events=events if events is not None else [dict(type='Goal',detail='Normal Goal',time=dict(elapsed=22),team=dict(id=100),player=dict(id=7,name='Scorer'))],
            statistics=[dict(team=dict(id=t),statistics=[dict(type='Total Shots',value=5),dict(type='Ball Possession',value='50%'),dict(type='Corner Kicks',value=0)]) for t in (100,200)] if stats else [])
    def provider(self,status='2H',events=None,stats=True,fail=False):
        outer=self
        class Fake:
            def __init__(self):self.calls=[]
            def get(self,endpoint,params,tier):
                self.calls.append((endpoint,params,tier))
                if fail:raise ValueError('bad response')
                return [outer.raw(int(fid),status,events,stats)for fid in params['ids'].split('-')]
        return Fake()
    def rows(self,date='2026-12-19'):
        return json.loads((self.root/FOLDER/(date+'.json')).read_text())['fixtures']
    def test_batch_twenty_shared_calls_and_five_minute_dedup(self):
        docs=self.docs(21);p=self.provider();refresh(self.root,docs,p,self.now)
        self.assertEqual(len(p.calls),2)
        self.assertTrue(all(c[0]=='fixtures' and len(c[1]['ids'].split('-'))<=20 for c in p.calls))
        refresh(self.root,docs,p,self.now+timedelta(seconds=30));self.assertEqual(len(p.calls),2)
        self.assertEqual(len(self.rows()),21)
        self.assertTrue(all('goal_events' in f for f in docs['G1']['fixtures']))
    def test_live_stats_zero_is_recorded_but_missing_is_not_zero(self):
        docs=self.docs();p=self.provider();refresh(self.root,docs,p,self.now)
        row=self.rows()[0];self.assertEqual(row['normalized_stats']['HC'],0)
        self.assertEqual(row['normalized_stats']['HPossession'],50)
        self.assertNotIn('HSaves',row['normalized_stats'])
        self.assertEqual(row['elapsed'],62);self.assertEqual(row['extra_time'],2)
    def test_yellow_red_second_yellow_and_player_names_are_retained(self):
        events=[dict(type='Card',detail=kind,time=dict(elapsed=minute),team=dict(id=100),player=dict(id=pid,name=name))
            for kind,minute,pid,name in [('Yellow Card',10,1,'One'),('Red Card',40,2,'Two'),('Second Yellow card',62,1,'One')]]
        events.append(events[0].copy())
        refresh(self.root,self.docs(),self.provider(events=events),self.now)
        result=self.rows()[0]['card_events']
        self.assertEqual([x['kind']for x in result],['yellow','red','second_yellow'])
        self.assertEqual(result[1]['player'],'Two')
    def test_final_snapshot_is_kept_without_another_provider_call(self):
        docs=self.docs(status='FT');p=self.provider(status='FT');refresh(self.root,docs,p,self.now)
        self.assertEqual(len(p.calls),1);self.assertTrue(self.rows()[0]['detailsFinalized'])
        refresh(self.root,docs,p,self.now+timedelta(minutes=5));self.assertEqual(len(p.calls),1)
        refresh(self.root,{},p,self.now+timedelta(days=2));self.assertEqual(len(self.rows()),1)
    def test_existing_historical_cache_archives_without_api_backfill(self):
        p=self.provider();refresh(self.root,self.docs(status='FT',start=self.now-timedelta(days=4)),p,self.now)
        self.assertEqual(len(p.calls),0)
        self.assertEqual(self.rows('2026-12-15')[0]['status'],'FT')
        self.assertNotIn('card_events',self.rows('2026-12-15')[0])
    def test_api_failure_preserves_previous_verified_details(self):
        docs=self.docs();refresh(self.root,docs,self.provider(),self.now)
        before=self.rows()[0].copy()
        refresh(self.root,docs,self.provider(fail=True),self.now+timedelta(minutes=5))
        self.assertEqual(self.rows()[0],before)
    def test_call_limit_is_bounded_even_for_large_live_days(self):
        p=self.provider();refresh(self.root,self.docs(81),p,self.now,max_calls=2)
        self.assertEqual(len(p.calls),2)
        self.assertEqual(sum('detailsCheckedAtUTC'in row for row in self.rows()),40)
    def test_wrong_team_or_league_cannot_supply_details(self):
        for field in ('team','league'):
            outer=self
            class Wrong:
                def get(self,endpoint,params,tier):
                    row=outer.raw(1)
                    if field=='team': row['teams']['home']['id']=999
                    else: row['league']['id']=999
                    return [row]
            refresh(self.root,self.docs(),Wrong(),self.now+timedelta(minutes=5 if field=='league' else 0))
            self.assertNotIn('detailsCheckedAtUTC',self.rows()[0])
    def test_null_score_does_not_replace_verified_live_score(self):
        outer=self
        class Missing:
            def get(self,endpoint,params,tier):
                row=outer.raw(1);row['goals']['home']=None
                return [row]
        docs=self.docs();refresh(self.root,docs,Missing(),self.now)
        self.assertEqual(self.rows()[0]['home_goals'],1)
        self.assertNotIn('detailsCheckedAtUTC',self.rows()[0])
    def test_archive_uses_athens_date_when_utc_is_previous_day(self):
        docs=self.docs(status='FT',start=datetime(2026,12,16,23,30,tzinfo=timezone.utc))
        p=self.provider();refresh(self.root,docs,p,self.now)
        self.assertEqual(self.rows('2026-12-17')[0]['fixture_id'],1)
        self.assertEqual(p.calls,[])
    def test_coach_and_unknown_team_cards_are_not_assigned_to_players(self):
        fixture=self.docs()['G1']['fixtures'][0]
        events=[dict(type='Card',detail='Red Card',comments='Coach',time=dict(elapsed=10),team=dict(id=100),player=dict(name='Coach')),
                dict(type='Card',detail='Yellow Card',time=dict(elapsed=11),team=dict(id=999),player=dict(name='Unknown'))]
        self.assertEqual(cards(events,fixture),[])

if __name__=='__main__':unittest.main()
