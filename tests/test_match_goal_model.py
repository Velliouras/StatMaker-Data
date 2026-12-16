import json,math,sqlite3,sys,tempfile,unittest
from datetime import date,timedelta
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import match_goal_model as model
import refresh_prepared_match_goals as refresh


def history():
    out=[];teams=['Strong','Average','Weak','Other']
    for i in range(48):
        h,a=teams[i%4],teams[(i//4+i%4+1)%4]
        if h==a:a=teams[(teams.index(h)+1)%4]
        hg=3 if h=='Strong'else 0 if h=='Weak'else 1
        ag=3 if a=='Strong'else 0 if a=='Weak'else 1
        out.append(dict(fixture_id=i+1,date=str(date(2026,8,1)+timedelta(days=i)),status='FT',home_team=h,away_team=a,
            home_goals=hg,away_goals=ag,hthg=hg//2,htag=ag//2,normalized_stats={'HxG':float(hg)+.1,'AxG':float(ag)+.1}))
    return out


class GoalModelTests(unittest.TestCase):
    def test_strong_away_side_is_not_reset_to_the_leagues_away_average(self):
        g=model.training_games(history(),'2026-12-16');f=model.fit(g,'2026-12-16')
        h,a=f.means('Weak','Strong');self.assertGreater(a,h*2)
        self.assertEqual(len(f.games),48)
    def test_future_and_same_day_results_cannot_change_training(self):
        rows=history();before=model.training_games(rows,'2026-10-01')
        for number,day in enumerate(['2026-10-01','2026-11-01']):
            rows.append(dict(rows[0],fixture_id=100+number,date=day,home_goals=100,away_goals=0))
        self.assertEqual(before,model.training_games(rows,'2026-10-01'))
    def test_missing_xg_is_not_a_zero_and_elo_is_an_explicit_fallback(self):
        rows=history()
        for f in rows:f['normalized_stats']={}
        g=model.training_games(rows,'2026-12-16');self.assertTrue(all(f['hx']is None for f in g))
        f=model.fit(g,'2026-12-16');self.assertEqual(f.xg_coverage,0)
        self.assertEqual(model.expected(f,'Weak','Strong',(1400,1600,400,65))[2],.15)
        self.assertIsNone(model.expected(None,'Unknown','Strong'))
        fallback=model.expected(None,'Weak','Strong',(1400,1600,400,65));self.assertGreater(fallback[1],fallback[0])
    def test_unknown_teams_ambiguous_fixtures_and_nonfinite_values_are_not_guessed(self):
        rows=history();rows.append(dict(rows[0],home_goals=9))
        with self.assertRaises(ValueError):model.training_games(rows,'2026-12-16')
        rows=history();rows[0]['normalized_stats']['HxG']=float('nan')
        self.assertIsNone(model.training_games(rows,'2026-12-16')[0]['hx'])
        f=model.fit(model.training_games(history(),'2026-12-16'),'2026-12-16');self.assertIsNone(f.means('Unknown','Strong'))
    def test_newton_solver_retains_xg_and_opponent_effects(self):
        rows=history();g=model.training_games(rows,'2026-12-16');f=model.fit(g,'2026-12-16')
        self.assertGreater(f.xg_coverage,.99)
        self.assertTrue(all(math.isfinite(x)for x in f.parameters))


class SqlRefreshTests(unittest.TestCase):
    def test_immutable_betting_and_non_goal_rows_survive_refresh_and_repeat_is_cached(self):
        with tempfile.TemporaryDirectory()as td:
            root=Path(td);idx=root/'data/statmaker/domestic_enriched/index.json';idx.parent.mkdir(parents=True)
            (root/'cache.json').write_text(json.dumps({'fixtures':history()}))
            idx.write_text(json.dumps({'leagues':[dict(league_code='G1',app_season='2026-2027',cache_path='cache.json',completed_fixtures=48)]}))
            con=sqlite3.connect(root/'prepared.db');self.addCleanup(con.close)
            con.executescript('''
                CREATE TABLE prepared_fixture_matches(competition_id TEXT,snapshot_version TEXT,match_key TEXT,league_code TEXT,season TEXT,home_team TEXT,away_team TEXT,local_date TEXT,kickoff TEXT);
                INSERT INTO prepared_fixture_matches VALUES('domestic','v','m','G1','2026-2027','Weak','Strong','2026-12-16','2026-12-16T17:00:00Z');
                CREATE TABLE prepared_match_simulations(competition_id TEXT,snapshot_version TEXT,match_key TEXT,simulation_runs INT,simulation_model TEXT,elo_model_version TEXT,home_elo_rating REAL,away_elo_rating REAL,elo_weight REAL,home_win_probability REAL,draw_probability REAL,away_win_probability REAL,expected_home_goals REAL,expected_away_goals REAL,score_distribution_json TEXT,history_home_sample INT,history_away_sample INT,history_league_sample INT,generated_at_ms INT);
                INSERT INTO prepared_match_simulations VALUES('domestic','v','m',10000,'match-monte-carlo-v2-elo','team-elo-v1',1400,1600,.35,.45,.25,.30,1.51,1.16,'[]',6,5,96,0);
                CREATE TABLE prepared_selections(competition_id TEXT,snapshot_version TEXT,selection_key TEXT,match_key TEXT,selection_team TEXT,selection_line REAL,identity_sub_market_key TEXT,identity_team_side TEXT,identity_line REAL,identity_selection_side TEXT);
                INSERT INTO prepared_selections VALUES('domestic','v','home','m',NULL,NULL,'RESULT_1X2',NULL,NULL,'HOME');
                INSERT INTO prepared_selections VALUES('domestic','v','away','m',NULL,NULL,'RESULT_1X2',NULL,NULL,'AWAY');
                INSERT INTO prepared_selections VALUES('domestic','v','btts','m',NULL,NULL,'BTTS',NULL,NULL,'YES');
                CREATE TABLE prepared_simulations(payload TEXT);
                INSERT INTO prepared_simulations VALUES('do not touch betting evidence');
                CREATE TABLE prepared_match_explorer_simulations(competition_id TEXT,snapshot_version TEXT,selection_key TEXT,match_key TEXT,simulation_probability REAL,simulation_push_probability REAL,simulation_runs INT,simulation_model TEXT,metric_key TEXT,expected_home_goals REAL,expected_away_goals REAL,elo_model_version TEXT,home_elo_rating REAL,away_elo_rating REAL,elo_weight REAL,generated_at_ms INT);
                CREATE TABLE prepared_match_metric_simulations(competition_id TEXT,snapshot_version TEXT,match_key TEXT,metric_key TEXT,simulation_runs INT,simulation_model TEXT,expected_home_count REAL,expected_away_count REAL,history_home_sample INT,history_away_sample INT,history_league_sample INT,home_histogram_json TEXT,away_histogram_json TEXT,total_histogram_json TEXT,period_outcomes_json TEXT,generated_at_ms INT);
                INSERT INTO prepared_match_metric_simulations VALUES('domestic','v','m','corners',10000,'old',5,4,10,10,96,'[[5,1.0]]','[[4,1.0]]','[[9,1.0]]',NULL,0);
            ''')
            state={};before=refresh.protected_digest(con)
            report=refresh.refresh(con,root,runs=10000,state=state)
            self.assertEqual(report['updated'],1);self.assertEqual(before,refresh.protected_digest(con))
            row=con.execute('SELECT * FROM prepared_match_simulations').fetchone();self.assertGreater(row['away_win_probability'],row['home_win_probability'])
            self.assertEqual(row['simulation_model'],'match-monte-carlo-v2-elo') # installed APK contract
            scores=json.loads(row['score_distribution_json']);self.assertAlmostEqual(sum(x['probability']for x in scores),1)
            for selection,p in con.execute('SELECT selection_key,simulation_probability FROM prepared_match_explorer_simulations'):
                expected=sum(x['probability']for x in scores if (x['homeGoals']>x['awayGoals']if selection=='home'else x['homeGoals']<x['awayGoals']if selection=='away'else x['homeGoals']>0 and x['awayGoals']>0))
                self.assertAlmostEqual(p,expected)
            self.assertEqual(refresh.refresh(con,root,runs=10000,state=state)['unchanged'],1)
            for metric,raw in con.execute("SELECT metric_key,period_outcomes_json FROM prepared_match_metric_simulations WHERE metric_key LIKE 'goals_%'"):
                outcomes=json.loads(raw);self.assertAlmostEqual(sum(outcomes[k]for k in ['homeWin','draw','awayWin']),1)
            # Exercise the actual full materializer route, including the compatibility contract.
            con.executescript("""
                CREATE TABLE prepared_matches(competition_id TEXT,snapshot_version TEXT,match_key TEXT,payload TEXT);
                ALTER TABLE prepared_fixture_matches ADD COLUMN id TEXT DEFAULT '123';
                ALTER TABLE prepared_fixture_matches ADD COLUMN date TEXT DEFAULT '2026-12-16';
                ALTER TABLE prepared_fixture_matches ADD COLUMN country TEXT DEFAULT 'Greece';
                ALTER TABLE prepared_fixture_matches ADD COLUMN competition TEXT DEFAULT 'Super League';
                ALTER TABLE prepared_fixture_matches ADD COLUMN home_team_logo TEXT;
                ALTER TABLE prepared_fixture_matches ADD COLUMN away_team_logo TEXT;
                ALTER TABLE prepared_fixture_matches ADD COLUMN usable_for_stats INT DEFAULT 1;
                ALTER TABLE prepared_selections ADD COLUMN selection_odd REAL DEFAULT 1.8;
                ALTER TABLE prepared_selections ADD COLUMN bm_market_probability REAL DEFAULT .5;
                CREATE TABLE prepared_team_elo_meta(league_code TEXT,season TEXT,model_version TEXT,rating_scale REAL,home_advantage REAL);
                CREATE TABLE prepared_team_elo(league_code TEXT,season TEXT,team_key TEXT,elo_rating REAL,current_matches INT);
                INSERT INTO prepared_team_elo_meta VALUES('G1','2026-2027','team-elo-v1',400,65);
                INSERT INTO prepared_team_elo VALUES('G1','2026-2027','weak',1400,12);
                INSERT INTO prepared_team_elo VALUES('G1','2026-2027','strong',1600,12);
            """)
            with patch.object(refresh.legacy,'ROOT',root),patch.object(refresh.legacy,'INDEX_PATH',idx),patch.object(sys,'argv',['simulation',str(root/'prepared.db'),'--runs','1000']):
                self.assertEqual(refresh.legacy.main(),0)
            result=con.execute('SELECT expected_home_goals,expected_away_goals,elo_weight FROM prepared_match_simulations').fetchone()
            self.assertLess(result[0],result[1]);self.assertEqual(result[2],0.0)

if __name__=='__main__':unittest.main()
