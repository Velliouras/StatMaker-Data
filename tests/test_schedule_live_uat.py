import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from scripts.refresh_schedule_live_uat import (CONTRACT, FEED, MINUTE_LEAGUES, active, merge, run, seed)


class ScheduleLiveUatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = datetime(2026, 12, 19, 19, 0, 15, tzinfo=timezone.utc)
        self.clock = self.now
        self.specs = {'197': dict(code='G1', season=2026), '188': dict(code='A1', season=2026)}
        self.put('config/api_football_refresh_policy.json', {'leagueIds': self.specs})

    def put(self, path, value):
        p = self.root/path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(value))

    def fixture(self, status='1H', start=None, fid=10):
        return dict(fixture_id=fid, date_utc=(start or self.now-timedelta(minutes=20)).isoformat(),
                    home_team='Home', away_team='Away', home_team_id=100, away_team_id=200,
                    status=status, home_goals=0, away_goals=1)

    def doc(self, code='G1', status='1H', start=None):
        self.put('data/statmaker/priority_refresh/'+code+'.json', dict(
            contract='statmaker-league-tables-v1', apiFootballLeagueId=197 if code == 'G1' else 188,
            season=2026, resultsCheckedAtUTC=self.now.isoformat(), fixtures=[self.fixture(status, start)]))

    def raw(self, status='2H', league=197, season=2026, start=None, home=100, goals=(0, 2)):
        return dict(league=dict(id=league, season=season, round='Regular Season - 12'),
            fixture=dict(id=10, date=(start or self.now-timedelta(minutes=20)).isoformat(), status=dict(short=status)),
            teams=dict(home=dict(id=home, name='Provider Home'), away=dict(id=200, name='Provider Away')),
            goals=dict(home=goals[0], away=goals[1]))

    def sleep(self, seconds):
        self.clock += timedelta(seconds=seconds)

    def provider(self, response):
        class Fake:
            calls = []
            def get(inner, endpoint, params, tier):
                inner.calls.append((endpoint, params.copy(), tier))
                if isinstance(response, Exception):
                    raise response
                return response
        return Fake()

    def execute(self, provider):
        published = []
        calls = run(self.root, provider, lambda: self.clock, self.sleep,
                    lambda root: published.append(json.loads((root/FEED).read_text())))
        return calls, published

    def test_exact_fifteen_competitions(self):
        self.assertEqual(MINUTE_LEAGUES, set('E0 SP1 D1 I1 F1 G1 G2 P1 SWZ T1 N1 SC0 CL EL UECL'.split()))

    def test_four_extra_shared_calls_and_minor_scores_stay_on_baseline(self):
        self.doc()
        self.doc('A1', '1H')
        # Distinct fixture identity for the minor league.
        p = self.root/'data/statmaker/priority_refresh/A1.json'
        d = json.loads(p.read_text()); d['fixtures'][0]['fixture_id'] = 11; self.put(str(p.relative_to(self.root)), d)
        provider = self.provider([self.raw(), self.raw(league=188)])
        calls, published = self.execute(provider)
        self.assertEqual(calls, 4)
        self.assertEqual(len(provider.calls), 4)
        self.assertEqual(len(published), 5)
        self.assertTrue(all(c[0] == 'fixtures' and c[1] == {'date': '2026-12-19', 'timezone': 'UTC'} for c in provider.calls))
        minor = next(f for f in published[-1]['fixtures'] if f['fixture_id'] == 11)
        self.assertEqual(minor['checkedAtUTC'], self.now.isoformat())
        self.assertEqual(minor['away_goals'], 1)

    def test_inactive_and_minor_only_make_no_provider_requests(self):
        for code, status in [('G1', 'FT'), ('G1', 'PST'), ('A1', '1H')]:
            self.doc(code, status)
            provider = self.provider([])
            calls, published = self.execute(provider)
            self.assertEqual(calls, 0)
            self.assertEqual(provider.calls, [])
            self.assertEqual(published[0]['contract'], CONTRACT)

    def test_stop_after_confirmed_final_and_preserve_zero(self):
        self.doc()
        provider = self.provider([self.raw('FT', goals=(0, 0))])
        calls, published = self.execute(provider)
        self.assertEqual(calls, 1)
        self.assertEqual(published[-1]['fixtures'][0]['home_goals'], 0)
        self.assertEqual(published[-1]['fixtures'][0]['status'], 'FT')

    def test_halftime_extra_time_and_prestart_are_active_but_no_clock_generated_live(self):
        for status in ('HT', 'ET', 'P', 'LIVE'):
            self.doc(status=status)
            row = next(iter(seed(self.root, self.now)[1].values()))
            self.assertTrue(active(row, self.now))
        self.doc(status='NS', start=self.now+timedelta(minutes=4))
        row = next(iter(seed(self.root, self.now)[1].values()))
        self.assertTrue(active(row, self.now))
        self.assertEqual(row['status'], 'NS')

    def test_midnight_fetches_original_day_until_final(self):
        self.now = datetime(2026, 12, 20, 0, 0, 15, tzinfo=timezone.utc); self.clock = self.now
        start = self.now-timedelta(hours=1)
        self.doc(start=start)
        provider = self.provider([self.raw('FT', start=start)])
        calls, _ = self.execute(provider)
        self.assertEqual(calls, 1)
        self.assertEqual(provider.calls[0][1]['date'], '2026-12-19')

    def test_failed_response_does_not_advance_freshness_or_erase_score(self):
        self.doc()
        calls, published = self.execute(self.provider(ValueError('bad data')))
        self.assertEqual(calls, 4)
        self.assertEqual(len(published), 1)
        self.assertEqual(published[-1]['fixtures'][0]['checkedAtUTC'], self.now.isoformat())

    def test_identity_season_and_terminal_regressions_are_rejected(self):
        self.doc(status='FT')
        specs, rows = seed(self.root, self.now)
        original = dict(rows[10])
        for raw in [self.raw('NS'), self.raw('FT', season=2025), self.raw('FT', home=101), self.raw('FT', goals=(None, None))]:
            merge(rows, [raw], specs, '2026-12-19', self.now+timedelta(minutes=1))
            self.assertEqual(rows[10], original)

    def test_fresher_uat_snapshot_wins_over_stale_five_minute_seed(self):
        self.doc()
        specs, rows = seed(self.root, self.now)
        row = rows[10]; row['away_goals'] = 2; row['checkedAtUTC'] = (self.now+timedelta(seconds=30)).isoformat()
        self.put(FEED, dict(contract=CONTRACT, fixtures=[row]))
        self.assertEqual(seed(self.root, self.now+timedelta(minutes=1))[1][10]['away_goals'], 2)

    def test_invalid_quota_cap_refused(self):
        with self.assertRaises(ValueError):
            run(self.root, self.provider([]), lambda: self.now, self.sleep, max_requests=5)

    def test_existing_wakeup_and_shared_budget_are_preserved(self):
        import yaml
        flow = yaml.safe_load((Path(__file__).resolve().parents[1]/'.github/workflows/priority-results-standings.yml').read_text())
        triggers = flow.get('on', flow.get(True))
        self.assertIn('workflow_dispatch', triggers)
        self.assertEqual(triggers['schedule'], [{'cron': '2-59/5 * * * *'}])
        self.assertEqual(flow['concurrency']['group'], 'statmaker-priority-results-standings')
        self.assertEqual(str(flow['env']['STATMAKER_API_BUDGET_ENFORCE']).lower(), 'true')
        steps = flow['jobs']['refresh']['steps']
        self.assertIn('--max-requests 176', next(s['run'] for s in steps if 'python -m scripts.refresh_priority_matches' in s.get('run', '')))
        self.assertIn('--max-requests 4', next(s['run'] for s in steps if 'python -m scripts.refresh_schedule_live_uat' in s.get('run', '')))


if __name__ == '__main__':
    unittest.main()
