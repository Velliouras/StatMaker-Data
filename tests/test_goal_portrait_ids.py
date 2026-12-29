from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from scripts.build_league_tables_program import goal_events
from scripts.schedule_match_details import refresh, FOLDER
import json
class GoalPortraitIdsTest(unittest.TestCase):
    def fixture(self):return dict(fixture_id=1,home_team='Home',away_team='Away',home_team_id=100,away_team_id=200,home_goals=1,away_goals=0,status='FT',date_utc='2026-12-19T18:00:00+00:00')
    def event(self,pid):return dict(type='Goal',detail='Normal Goal',team=dict(id=100),player=dict(id=pid,name='Scorer'),time=dict(elapsed=38))
    def test_verified_provider_player_id_survives_goal_normalization(self):
        self.assertEqual(goal_events([self.event(123)],self.fixture())[0]['playerId'],123)
        for invalid in [None,True,0,-1,'123']:
            self.assertNotIn('playerId',goal_events([self.event(invalid)],self.fixture())[0])
    def test_existing_batched_details_store_goal_portrait_identity_without_extra_requests(self):
        event=self.event(123)
        class Provider:
            calls=0
            def get(self,*args):
                self.calls+=1
                return [dict(fixture=dict(id=1,status=dict(short='FT',elapsed=90)),league=dict(id=197,season=2026),teams=dict(home=dict(id=100),away=dict(id=200)),goals=dict(home=1,away=0),events=[event],statistics=[])]
        p=Provider();docs={'G1':dict(leagueCode='G1',apiFootballLeagueId=197,season=2026,fixtures=[self.fixture()])}
        with tempfile.TemporaryDirectory()as tmp:
            refresh(Path(tmp),docs,p,datetime(2026,12,19,21,tzinfo=timezone.utc))
            record=json.loads((Path(tmp)/FOLDER/'2026-12-19.json').read_text())['fixtures'][0]
            self.assertEqual(record['goal_events'][0]['playerId'],123)
            self.assertEqual(docs['G1']['fixtures'][0]['goal_events'][0]['playerId'],123)
            self.assertEqual(p.calls,1)
