import json
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import materialize_prepared_simulations as simulation


def fixture(number=0, stats=None):
    return {
        "fixture_id": number,
        "date": f"2026-09-{number % 28 + 1:02d}", "status": "FT",
        "home_team": "Athens", "away_team": "Sparta",
        "home_goals": 3, "away_goals": 1, "hthg": 1, "htag": 0,
        "normalized_stats": stats or {},
        "raw_statistics": [
            {"team": {"name": "Athens"}, "statistics": [{"type": "Corner Kicks", "value": 6}]},
            {"team": {"name": "Sparta"}, "statistics": [{"type": "Corner Kicks", "value": 2}]},
        ],
    }


class ExtraSimulationMetricsTest(unittest.TestCase):
    def test_missing_counts_stay_missing_and_known_zeros_are_retained(self):
        home, away = simulation.metric_values(fixture(stats={
            "HOffsides": 0, "AOffsides": 3, "HThrowIns": None,
            "HWoodwork": -1, "ABlockedShots": float("nan"), "HPenTaken": 0,
            "HC1H": 2, "AC1H": 0,
        }))
        self.assertEqual(home["offsides"], 0)
        self.assertEqual(away["offsides"], 3)
        self.assertEqual(home["penalties"], 0)
        self.assertEqual(home["corners_2h"], 4)
        self.assertEqual(away["corners_2h"], 2)
        for key in ("throw_ins", "woodwork", "blocked_shots"):
            self.assertNotIn(key, home)
        self.assertNotIn("blocked_shots", away)
        self.assertNotIn("penalties", away)
        self.assertEqual((home["goals_1h"], home["goals_2h"]), (1, 2))
        self.assertEqual((away["goals_1h"], away["goals_2h"]), (0, 1))

    def test_no_half_market_is_invented_when_half_score_is_absent(self):
        raw = fixture()
        raw.pop("hthg")
        raw.pop("htag")
        home, away = simulation.metric_values(raw)
        self.assertNotIn("goals_1h", home)
        self.assertNotIn("goals_2h", away)
        raw["status"] = "AET"
        raw["hthg"] = 1
        raw["htag"] = 0
        # AET final totals must not be used as regulation second-half totals.
        self.assertNotIn("goals_2h", simulation.metric_values(raw)[0])

    def test_half_draws_add_to_the_same_full_time_draw_and_result_masses_agree(self):
        history = simulation.LeagueHistory([fixture(i) for i in range(12)])
        home = [0, 1, 2, 3, 5] * 200
        away = [0, 0, 1, 2, 3] * 200
        halves = simulation.simulate_goal_halves(history, "athens", "sparta", home, away, random.Random(12))
        first = halves["goals_1h"]
        second = halves["goals_2h"]
        self.assertEqual(home, [a + b for a, b in zip(first[0], second[0])])
        self.assertEqual(away, [a + b for a, b in zip(first[1], second[1])])
        for _, _, _, outcomes in halves.values():
            self.assertAlmostEqual(sum(outcomes[k] for k in ("homeWin", "draw", "awayWin")), 1)
        joint = first[3]["htFt"]
        self.assertAlmostEqual(sum(joint.values()), 1)
        self.assertAlmostEqual(sum(p for key, p in joint.items() if key.endswith("_HOME")), .8)
        self.assertAlmostEqual(sum(p for key, p in joint.items() if key.startswith("DRAW_")), first[3]["draw"])

    def test_verified_event_zero_and_missing_event_coverage_are_distinct(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "cache.json").write_text(json.dumps({"fixtures": [fixture(1), fixture(2)]}))
            context = root / "data/statmaker/schedule_scorers"
            context.mkdir(parents=True)
            (context / "domestic_match_context.json").write_text(json.dumps({"fixturePenalties": {
                "1": {"HPenTaken": 0, "HPenScored": 0, "HPenMissed": 0,
                      "APenTaken": 1, "APenScored": 0, "APenMissed": 1}
            }}))
            with patch.object(simulation, "ROOT", root):
                history = simulation.load_history({"cache_path": "cache.json"}, {})
            self.assertEqual(history.league_home["penalties"], [0])
            self.assertEqual(history.league_away["penalties"], [1])

    def test_database_materialization_includes_extra_and_period_rows_with_probability_mass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / "snapshot.db"
            with sqlite3.connect(database) as con:
                con.executescript("""
                    CREATE TABLE prepared_matches(competition_id TEXT,snapshot_version TEXT,match_key TEXT,payload TEXT);
                    CREATE TABLE prepared_selections(
                        competition_id TEXT,snapshot_version TEXT,selection_key TEXT,match_key TEXT,
                        selection_team TEXT,selection_line REAL,selection_odd REAL,bm_market_probability REAL,
                        identity_sub_market_key TEXT,identity_team_side TEXT,identity_line REAL,identity_selection_side TEXT);
                    CREATE TABLE prepared_team_elo_meta(league_code TEXT,season TEXT,model_version TEXT,rating_scale REAL,home_advantage REAL);
                    CREATE TABLE prepared_team_elo(league_code TEXT,season TEXT,team_key TEXT,elo_rating REAL,current_matches INT);
                    INSERT INTO prepared_team_elo_meta VALUES('G1','2026','team-elo-v1',400,50);
                    INSERT INTO prepared_team_elo VALUES('G1','2026','athens',1550,12);
                    INSERT INTO prepared_team_elo VALUES('G1','2026','sparta',1450,12);
                """)
                con.execute("INSERT INTO prepared_matches VALUES(?,?,?,?)", ("domestic", "v1", "fixture", json.dumps({
                    "leagueCode": "G1", "season": "2026", "homeTeam": "Athens", "awayTeam": "Sparta",
                })))
            index = root / "index.json"
            index.write_text("{}")
            history = simulation.LeagueHistory([fixture(i, {"HOffsides": i % 4, "AOffsides": 1,
                "HPenTaken": 0, "APenTaken": 0, "HC1H": 2, "AC1H": 0}) for i in range(12)])
            with patch.object(simulation, "INDEX_PATH", index), patch.object(simulation, "choose_index_entry", return_value={"cache_path": "cache.json"}), \
                    patch.object(simulation, "load_history", return_value=history), \
                    patch.object(sys, "argv", ["simulation", str(database), "--runs", "1000"]):
                self.assertEqual(simulation.main(), 0)
            with sqlite3.connect(database) as con:
                rows = con.execute("SELECT metric_key,home_histogram_json,away_histogram_json,total_histogram_json,period_outcomes_json FROM prepared_match_metric_simulations").fetchall()
                by_metric = {row[0]: row for row in rows}
                self.assertIn("offsides", by_metric)
                self.assertIn("penalties", by_metric)
                self.assertIn("goals_1h", by_metric)
                self.assertIn("goals_2h", by_metric)
                self.assertNotIn("woodwork", by_metric)
                self.assertEqual(json.loads(by_metric["penalties"][1]), [[0, 1.0]])
                for row in rows:
                    for histogram in row[1:4]:
                        self.assertAlmostEqual(sum(p for count, p in json.loads(histogram)), 1)
                self.assertAlmostEqual(sum(json.loads(by_metric["goals_1h"][4])["htFt"].values()), 1)


if __name__ == "__main__":
    unittest.main()
