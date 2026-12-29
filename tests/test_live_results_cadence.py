from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import yaml

from scripts.maintain_live_results_cadence import GitHub, active, probe, run_once

NOW = datetime(2026,10,31,20,12,tzinfo=timezone.utc)


def document(checked=None, status='1H'):
    return {'contract':'statmaker-league-tables-v1','leagueCode':'I1','season':2026,
            'resultsCheckedAtUTC':(checked or NOW-timedelta(minutes=12)).isoformat(),
            'fixtures':[{'date_utc':(NOW-timedelta(minutes=27)).isoformat(),'status':status}]}


class Client:
    def __init__(self, doc, busy=False):
        self.doc, self.running, self.dispatched = doc, busy, 0
    def document(self, code): return self.doc
    def busy(self): return self.running
    def dispatch(self):
        self.dispatched += 1
        return 'dispatched'


class LiveResultsCadenceTest(unittest.TestCase):
    specs = {'I1': {'tier':'primary','season':2026}}

    def test_stale_milan_live_file_dispatches_the_existing_guarded_writer(self):
        client = Client(document())
        self.assertEqual('dispatched:I1',probe({'I1':document()},self.specs,client,NOW))
        self.assertEqual(1,client.dispatched)

    def test_dispatch_retries_transient_post_after_checking_for_a_run(self):
        client = GitHub.__new__(GitHub)
        unavailable = HTTPError('https://api.github.com', 500, 'temporary failure', None, None)
        with patch.object(client, 'request', side_effect=[unavailable, {'workflow_runs': []}, {}]) as request, \
             patch('scripts.maintain_live_results_cadence.time.sleep'):
            self.assertEqual('dispatched', client.dispatch())
        self.assertEqual([2, 1, 2], [len(call.args) for call in request.call_args_list])

    def test_dispatch_does_not_repeat_an_accepted_post_or_hide_permission_failure(self):
        client = GitHub.__new__(GitHub)
        unavailable = HTTPError('https://api.github.com', 500, 'temporary failure', None, None)
        run = {'status': 'completed', 'created_at': (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()}
        with patch.object(client, 'request', side_effect=[unavailable, {'workflow_runs': [run]}]) as request, \
             patch('scripts.maintain_live_results_cadence.time.sleep'):
            self.assertEqual('already-running', client.dispatch())
        self.assertEqual(2, request.call_count)
        forbidden = HTTPError('https://api.github.com', 403, 'forbidden', None, None)
        with patch.object(client, 'request', side_effect=forbidden) as request:
            with self.assertRaises(HTTPError):
                client.dispatch()
        request.assert_called_once()

    def test_dispatch_defers_after_bounded_retries(self):
        client = GitHub.__new__(GitHub)
        unavailable = HTTPError('https://api.github.com', 503, 'unavailable', None, None)
        with patch.object(client, 'request', side_effect=[
                unavailable, {'workflow_runs': []}, unavailable, unavailable]) as request, \
             patch('scripts.maintain_live_results_cadence.time.sleep'):
            self.assertEqual('github-dispatch-unavailable', client.dispatch())
        self.assertEqual([2, 1, 2, 1], [len(call.args) for call in request.call_args_list])

    def test_ambiguous_network_post_checks_for_an_accepted_run_before_retry(self):
        from urllib.error import URLError
        client=GitHub.__new__(GitHub)
        run={'status':'completed','created_at':(datetime.now(timezone.utc)+timedelta(seconds=2)).isoformat()}
        with patch.object(client,'request',side_effect=[URLError('connection reset'),{'workflow_runs':[run]}])as request, \
             patch('scripts.maintain_live_results_cadence.time.sleep'):
            self.assertEqual('already-running',client.dispatch())
        self.assertEqual(2,request.call_count)

    def test_transient_network_get_is_deferred_without_dispatching(self):
        from urllib.error import URLError
        client=Client(document())
        with patch.object(client,'document',side_effect=URLError('timeout')):
            self.assertEqual('github-network-unavailable',run_once({'I1':document()},self.specs,client,NOW))
        self.assertEqual(0,client.dispatched)

    def test_current_five_minute_bucket_does_not_spend_another_provider_refresh(self):
        client = Client(document(NOW-timedelta(seconds=30)))
        self.assertEqual('fresh',probe({'I1':document()},self.specs,client,NOW))
        self.assertEqual(0,client.dispatched)

    def test_existing_queued_writer_is_not_duplicated(self):
        client = Client(document(),busy=True)
        self.assertEqual('already-running',probe({'I1':document()},self.specs,client,NOW))
        self.assertEqual(0,client.dispatched)

    def test_finished_fixture_stops_followup_checks(self):
        client = Client(document(status='FT'))
        self.assertEqual('inactive',probe({'I1':document()},self.specs,client,NOW))
        self.assertEqual('inactive',probe({'I1':client.doc},self.specs,client,NOW))
        self.assertEqual(0,client.dispatched)

    def test_wrong_season_is_rejected(self):
        client = Client({**document(), 'season':2025})
        with self.assertRaises(ValueError): probe({'I1':document()},self.specs,client,NOW)

    def test_unknown_leagues_or_stuck_historical_live_matches_do_not_add_calls(self):
        client = Client(document())
        self.assertEqual('inactive',probe({'I1':document()},{},client,NOW))
        old = document(); old['fixtures'][0]['date_utc']=(NOW-timedelta(days=1)).isoformat()
        self.assertFalse(active(old,NOW))

    def test_one_wakeup_checks_once_and_never_sleeps_for_future_slots(self):
        client = Client(document())
        with patch('scripts.maintain_live_results_cadence.time.sleep') as sleep:
            self.assertEqual('dispatched:I1', run_once({'I1':document()},self.specs,client,NOW))
        self.assertEqual(1, client.dispatched)
        sleep.assert_not_called()

    def test_transient_get_is_deferred_to_the_next_wakeup_but_permission_failure_is_not_hidden(self):
        client = Client(document())
        error = HTTPError('https://api.github.com',503,'temporary',None,None)
        with patch.object(client,'document',side_effect=error):
            self.assertEqual('github-http-503',run_once({'I1':document()},self.specs,client,NOW))
        error = HTTPError('https://api.github.com',403,'forbidden',None,None)
        with patch.object(client,'document',side_effect=error):
            with self.assertRaises(HTTPError): run_once({'I1':document()},self.specs,client,NOW)
        self.assertEqual(0,client.dispatched)

    def test_postmatch_watchdog_completion_cannot_create_a_timer_loop(self):
        path=Path(__file__).resolve().parents[1]/'.github/workflows/live-results-cadence.yml'
        doc=yaml.safe_load(path.read_text())
        self.assertIn("github.event.workflow_run.event != 'workflow_run'",doc['jobs']['maintain']['if'])
        self.assertEqual('statmaker-live-results-cadence',doc['concurrency']['group'])
        self.assertNotIn('API_FOOTBALL_KEY',path.read_text())

    def test_slow_tables_job_does_not_block_the_next_live_refresh(self):
        client = GitHub.__new__(GitHub)
        run = {'id': 42, 'status': 'in_progress'}
        jobs = [{'name': 'refresh', 'status': 'in_progress'},
                {'name': 'live-scores', 'status': 'completed', 'conclusion': 'success'}]
        with patch.object(client, 'request', side_effect=[{'workflow_runs': [run]}, {'jobs': jobs}]):
            self.assertFalse(client.busy())
        # A previous failed fast job is also eligible for the next normal cycle.
        jobs[1]['conclusion'] = 'failure'
        with patch.object(client, 'request', side_effect=[{'workflow_runs': [run]}, {'jobs': jobs}]):
            self.assertFalse(client.busy())

    def test_queued_or_running_live_writer_is_not_duplicated(self):
        client = GitHub.__new__(GitHub)
        run = {'id': 42, 'status': 'in_progress'}
        for status in ('queued', 'pending', 'in_progress'):
            jobs = [{'name': 'refresh-priority-results-and-standings / live-scores', 'status': status}]
            with patch.object(client, 'request', side_effect=[{'workflow_runs': [run]}, {'jobs': jobs}]):
                self.assertTrue(client.busy())
        with patch.object(client, 'request', side_effect=[{'workflow_runs': [run]},
                {'jobs': [{'name': 'refresh', 'status': 'in_progress'}]}]):
            self.assertTrue(client.busy())

    def test_old_slow_run_does_not_hide_an_unaccepted_dispatch_retry(self):
        client = GitHub.__new__(GitHub)
        start = datetime.now(timezone.utc).replace(microsecond=0)
        run = {'id': 42, 'status': 'in_progress', 'created_at': (start-timedelta(minutes=10)).isoformat()}
        jobs = [{'name': 'refresh', 'status': 'in_progress'}, {'name': 'live-scores', 'status': 'completed'}]
        with patch.object(client, 'request', side_effect=[{'workflow_runs': [run]}, {'jobs': jobs}]):
            self.assertFalse(client.busy(started_since=start))
        run['created_at'] = start.isoformat()
        with patch.object(client, 'request', return_value={'workflow_runs': [run]}) as request:
            self.assertTrue(client.busy(started_since=start))
            self.assertEqual(1, request.call_count)

    def test_watchdog_wakes_live_at_start_and_has_an_independent_timer(self):
        root = Path(__file__).resolve().parents[1]
        doc = yaml.safe_load((root/'.github/workflows/live-results-cadence.yml').read_text())
        triggers = doc.get('on', doc.get(True))
        self.assertEqual(['in_progress'], triggers['workflow_run']['types'])
        self.assertEqual([{'cron': '*/5 * * * *'}], triggers['schedule'])
        # Fast and slow writers have separate locks and no dependency. An old
        # general refresh must not queue the next cycle's Live publication.
        producer = yaml.safe_load((root/'.github/workflows/priority-results-standings.yml').read_text())
        self.assertNotIn('concurrency', producer)
        slow, fast = producer['jobs']['refresh'], producer['jobs']['live-scores']
        self.assertNotIn('needs', fast)
        self.assertNotEqual(slow['concurrency']['group'], fast['concurrency']['group'])
        self.assertFalse(fast['concurrency']['cancel-in-progress'])
        self.assertNotIn('refresh_priority_matches', str(fast))
        self.assertIn('--max-requests 20 --publish', str(fast))
        self.assertNotIn('refresh_schedule_live_uat', str(slow))


if __name__ == '__main__': unittest.main()
