from collections import Counter
from pathlib import Path
import tempfile
import unittest

from scripts.build_league_tables_program import uefa_document, verified_goal_fallback


class UefaOfficialGoalFallbackTest(unittest.TestCase):
    def setUp(self):
        self.fixture = {
            "league_code": "UECL", "fixture_id": 1636421, "status": "FT",
            "date_utc": "2026-11-26T17:45:00+00:00", "home_team_id": 254,
            "away_team_id": 91, "home_team": "Hearts", "away_team": "Monaco",
            "home_goals": 2, "away_goals": 3,
        }

    def test_exact_fixture_fallback_and_mismatches(self):
        events = verified_goal_fallback(self.fixture, 2026)
        self.assertEqual(Counter(e["team"] for e in events), {"Hearts": 2, "Monaco": 3})
        self.assertEqual([e["player"] for e in events if e["penalty"]], ["F. Balogun"])
        self.assertEqual(events[-1]["extraMinute"], 4)
        for key, value in (("fixture_id", 1), ("home_goals", 3), ("away_team_id", 1),
                           ("status", "1H"), ("league_code", "EL"), ("date_utc", "2026-10-15")):
            self.assertIsNone(verified_goal_fallback({**self.fixture, key: value}, 2026))
        self.assertIsNone(verified_goal_fallback(self.fixture, 2025))

    def test_enters_leaderboard_without_inventing_full_penalty_statistics(self):
        raw = {
            "fixture": {"id": 1636421, "date": self.fixture["date_utc"],
                        "status": {"short": "FT"}},
            "teams": {"home": {"id": 254, "name": "Hearts"},
                      "away": {"id": 91, "name": "Monaco"}},
            "goals": {"home": 2, "away": 3},
            "league": {"id": 848, "season": 2026, "round": "League Stage - 4"},
        }
        class Provider:
            def get(self, *args, **kwargs):
                return []
        with tempfile.TemporaryDirectory() as d:
            doc = uefa_document(Path(d), "UECL", {"season": 2026}, Provider(),
                                rows=[raw], standings_raw=[])
        self.assertTrue(doc["scorers"]["verified"])
        self.assertEqual(doc["scorers"]["verifiedFixtures"], 1)
        self.assertEqual(doc["scorers"]["players"][0],
                         {"player": "F. Balogun", "team": "Monaco", "goals": 2})
        self.assertEqual(doc["fixtures"][0]["normalized_stats"], {})
