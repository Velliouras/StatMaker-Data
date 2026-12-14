import json
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import materialize_prepared_simulations as counts
import materialize_prepared_fixture_index as fixtures
import refresh_uefa_current_stats as refresh
import uefa_match_metrics


class UefaMatchExpansionTest(unittest.TestCase):
    def test_cached_penalties_require_the_exact_provider_fixture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / "data/api_football/league_tables"
            directory.mkdir(parents=True)
            fixture = {"fixtureId": 10, "status": "FT", "homeTeamId": 1, "awayTeamId": 2}
            payload = {"endpoint": "fixtures/events", "params": {"fixture": 10}, "response": [
                {"type": "Goal", "detail": "Penalty", "team": {"id": 2}}]}
            path = directory / "events_10.json"
            path.write_text(json.dumps(payload))
            with patch.object(counts, "ROOT", root):
                stats = counts.cached_uefa_penalties(fixture)
                self.assertEqual((0, 1), (stats["HPenTaken"], stats["APenTaken"]))
                payload["params"]["fixture"] = 11
                path.write_text(json.dumps(payload))
                self.assertEqual({}, counts.cached_uefa_penalties(fixture))
                path.unlink()
                self.assertEqual({}, counts.cached_uefa_penalties(fixture))

    def test_halftime_and_extra_statistics_use_provider_identity_and_keep_missing_unknown(self):
        item={"fixture":{"id":10,"status":{"short":"FT"}},"teams":{"home":{"id":1},"away":{"id":2}}}
        raw=[{"team":{"id":2},"statistics":[{"type":"Offsides","value":2}],
              "statistics_1h":[{"type":"Corner Kicks","value":0}]},
             {"team":{"id":1},"statistics":[{"type":"Offsides","value":None}],
              "statistics_2h":[{"type":"Corner Kicks","value":3}]}]
        out=refresh.simulation_statistics(raw,item)
        self.assertEqual(out["AOffsides"],2)
        self.assertEqual(out["AC1H"],0)
        self.assertEqual(out["HC2H"],3)
        self.assertNotIn("HOffsides",out)

    def test_cached_remaining_schedule_has_all_three_competitions_and_exact_current_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            directory=root/"data/statmaker/league_tables"
            directory.mkdir(parents=True)
            snapshots={}
            for code,cid in (("CL","champions_league"),("EL","europa_league"),("UECL","conference_league")):
                snapshots[cid]=("snapshot","{}")
                doc={"leagueCode":code,"country":"UEFA","competition":cid,"displaySeason":"2026-2027",
                     "fixtures":[{"fixture_id":1,"date_utc":"2027-01-21T20:00:00+00:00","status":"NS","home_team":"A","away_team":"B"},
                                 {"fixture_id":2,"date_utc":"2026-09-10T20:00:00+00:00","status":"FT","home_team":"A","away_team":"B"}]}
                (directory/(code+".json")).write_text(json.dumps(doc))
            with patch.object(fixtures,"REPO_ROOT",root):
                rows=fixtures.supplemental_uefa_schedule_rows(snapshots)
            self.assertEqual(len(rows),3)
            self.assertEqual({r[0] for r in rows},set(snapshots))
            self.assertEqual({r[7] for r in rows},{"CL","EL","UECL"})

    def test_uefa_metric_histograms_and_halves_are_materialized_from_same_goal_draws(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            directory=root/"data/statmaker"
            directory.mkdir(parents=True)
            records=[]
            for n in range(12):
                records.append({"date":f"2026-09-{n+1:02d}","status":"FT","homeTeam":"A","awayTeam":"B",
                    "homeGoals":2,"awayGoals":1,"normalizedStats":{"HS":10,"AS":7,"HC":5,"AC":3,
                    "HOffsides":1,"AOffsides":0,"HPenTaken":0,"APenTaken":0,"HC1H":2,"AC1H":1},
                    "score":{"halftime":{"home":1,"away":0},"fulltime":{"home":2,"away":1}}})
            (directory/"uefa_current_stats.json").write_text(json.dumps({"competitions":[
                {"competitionId":"champions_league","participants":["A","B"],"fixtures":records}]}))
            (directory/"uefa_team_support_history.json").write_text('{"participants":[]}')
            con=sqlite3.connect(":memory:")
            draws=[(2,1),(0,0),(1,3)]*1000
            with patch.object(counts,"UEFA_CURRENT_HISTORY_PATH",directory/"uefa_current_stats.json"), \
                 patch.object(counts,"UEFA_TEAM_HISTORY_PATH",directory/"uefa_team_support_history.json"):
                number=uefa_match_metrics.materialize(con,"champions_league","v","match","A","B",
                    "2027-01-21",draws,3000,123)
            self.assertGreater(number,5)
            rows={m:(json.loads(h),json.loads(a),json.loads(o)) for m,h,a,o in con.execute(
                "SELECT metric_key,home_histogram_json,away_histogram_json,period_outcomes_json FROM prepared_match_metric_simulations")}
            self.assertIn("offsides",rows)
            self.assertIn("penalties",rows)
            mean=lambda hist:sum(n*p for n,p in hist)
            self.assertAlmostEqual(mean(rows["goals_1h"][0])+mean(rows["goals_2h"][0]),sum(h for h,a in draws)/len(draws))
            self.assertAlmostEqual(sum(rows["goals_1h"][2]["htFt"].values()),1)
            self.assertEqual(rows["penalties"][0],[[0,1.0]])
            con.close()


if __name__=="__main__":
    unittest.main()

class SimFinderQuoteIndexTest(unittest.TestCase):
    def test_prices_are_joined_by_provider_identity_and_keep_actual_quote_time(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/"data/statmaker"
            path.mkdir(parents=True)
            q={"market":"MATCH_GOALS","selection":"Over","line":2.5,"odds":1.8,
               "exactBookmakerOdds":True,"bookmaker":"Bet365","oddsUpdatedAt":"2026-12-14T06:00:00Z"}
            doc={"contract":"statmaker-sim-finder-quotes-v1","feeds":[{"leagueCode":"G1","matches":[
                {"apiFootballFixtureId":"10","homeTeam":"Athens","awayTeam":"Sparta",
                 "kickoff":"2026-12-20T20:00:00Z","markets":[q]}]}]}
            (path/"sim_finder_odds.json").write_text(json.dumps(doc))
            c=sqlite3.connect(":memory:")
            fixtures.create_schema(c)
            c.execute("""INSERT INTO prepared_fixture_matches(
                competition_id,snapshot_version,match_key,local_date,id,date,kickoff,
                league_code,country,competition,season,provider_home_team,provider_away_team,
                home_team,away_team,team_mapping_status,usable_for_stats)
                VALUES('domestic','v','10','2026-12-20','10','2026-12-20','2026-12-20T20:00:00Z',
                    'G1','Greece','Super League','2026-2027','Athens','Sparta','Athens','Sparta','matched',1)""")
            with patch.object(fixtures,"REPO_ROOT",root):
                self.assertEqual(1,fixtures.apply_sim_finder_quotes(c))
                self.assertEqual((1.8,"2026-12-14T06:00:00Z","Bet365"),
                    c.execute("SELECT odd,quoted_at,quote_source FROM prepared_fixture_markets").fetchone())
                doc["feeds"][0]["matches"][0]["apiFootballFixtureId"]="11"
                (path/"sim_finder_odds.json").write_text(json.dumps(doc))
                self.assertEqual(0,fixtures.apply_sim_finder_quotes(c))
            c.close()
