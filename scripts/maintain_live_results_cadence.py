"""One bounded Live check per five-minute/watchdog wakeup; never call the provider."""
from datetime import datetime, timedelta, timezone
import base64
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

LIVE = {'1H', 'HT', '2H', 'ET', 'BT', 'P'}
WORKFLOW = 'priority-results-standings.yml'
RETRYABLE_HTTP = {500, 502, 503, 504}
DISPATCH_RETRY_DELAYS = (2, 5)


def instant(value):
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def active(document, now):
    for fixture in document.get('fixtures', []):
        kickoff = instant(fixture.get('date_utc'))
        if not kickoff:
            continue
        if fixture.get('status') in LIVE and now-timedelta(hours=6) <= kickoff <= now:
            return True
        if fixture.get('status') in {'NS', 'TBD'} and now-timedelta(minutes=15) <= kickoff <= now+timedelta(minutes=15):
            return True
    return False


class GitHub:
    def __init__(self):
        self.root = 'https://api.github.com/repos/' + os.environ['GITHUB_REPOSITORY'] + '/'
        self.token = os.environ['GITHUB_TOKEN']

    def request(self, path, body=None):
        request = Request(self.root + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Authorization': 'Bearer ' + self.token,
                     'Accept': 'application/vnd.github+json',
                     'Content-Type': 'application/json',
                     'X-GitHub-Api-Version': '2022-11-28',
                     'User-Agent': 'StatMaker-Live-Cadence'})
        with urlopen(request, timeout=30) as response:
            raw = response.read(8_000_001)
        if len(raw) > 8_000_000:
            raise ValueError('Oversized GitHub response')
        value = json.loads(raw) if raw else {}
        if value.get('encoding') == 'base64' and 'content' in value:
            return json.loads(base64.b64decode(value['content']))
        return value

    def document(self, code):
        return self.request('contents/data/statmaker/priority_refresh/' + code + '.json?ref=main')

    def busy(self, started_since=None):
        runs = self.request('actions/workflows/' + WORKFLOW + '/runs?branch=main&per_page=5')
        rows = runs['workflow_runs']
        if not isinstance(rows, list):
            raise ValueError('Invalid GitHub workflow runs response')
        for run in rows:
            created = instant(run.get('created_at'))
            if started_since is not None and created is not None and created >= started_since:
                return True
            if run.get('status') in {'queued', 'in_progress', 'waiting', 'pending', 'requested'}:
                # A retry after an ambiguous POST must never duplicate a run.
                # Normal cadence probes, however, must not wait for a finished
                # Live job's slower tables/details sibling to complete.
                if started_since is not None and created is None:
                    return True
                jobs = self.request('actions/runs/' + str(run['id']) + '/jobs?per_page=100').get('jobs')
                if not isinstance(jobs, list):
                    raise ValueError('Invalid GitHub Live jobs response')
                live = [job for job in jobs if job.get('name', '').split(' / ')[-1] == 'live-scores']
                if not live:  # Running pre-upgrade workflows still publish Live in refresh.
                    return True
                if any(job.get('status') != 'completed' for job in live):
                    return True
        return False

    def dispatch(self):
        path = 'actions/workflows/' + WORKFLOW + '/dispatches'
        started = datetime.now(timezone.utc).replace(microsecond=0)
        # A 5xx on a POST can arrive after GitHub accepted it. Check for a
        # queued or already completed run before each bounded retry.
        retry = False
        for delay in (0, *DISPATCH_RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            try:
                if retry and self.busy(started_since=started):
                    return 'already-running'
                self.request(path, {'ref': 'main'})
                return 'dispatched'
            except HTTPError as exc:
                if exc.code not in RETRYABLE_HTTP:
                    raise
                retry = True
            except (URLError, TimeoutError, ConnectionError):
                retry = True
        return 'github-dispatch-unavailable'


def probe(models, specs, github, now):
    candidates = [code for code, doc in models.items()
                  if specs.get(code, {}).get('tier') in {'primary', 'europe', 'background'} and active(doc, now)]
    overdue = []
    live_count = 0
    for code in candidates:
        document = github.document(code)
        if (document.get('contract') != 'statmaker-league-tables-v1' or
                document.get('leagueCode') != code or document.get('season') != specs[code]['season']):
            raise ValueError('Invalid live read model: ' + code)
        models[code] = document
        if not active(document, now):
            continue
        live_count += 1
        checked = instant(document.get('resultsCheckedAtUTC'))
        if checked is None or int(checked.timestamp())//300 < int(now.timestamp())//300:
            overdue.append(code)
    if not overdue:
        return 'fresh' if live_count else 'inactive'
    if github.busy():
        return 'already-running'
    result = github.dispatch()
    return 'dispatched:' + ','.join(sorted(overdue)) if result == 'dispatched' else result


def run_once(models, specs, github, now):
    try:
        result = probe(models, specs, github, now)
    except HTTPError as exc:
        if exc.code not in RETRYABLE_HTTP:
            raise
        result = f'github-http-{exc.code}'
    except (URLError, TimeoutError, ConnectionError):
        result = 'github-network-unavailable'
    if result.startswith('github-'):
        print(f'::warning::Live refresh deferred ({result}); next timer or Watchdog will retry.', flush=True)
    print('LIVE_CADENCE', now.isoformat(), result, flush=True)
    return result


def main():
    root = Path(__file__).resolve().parents[1]
    policy = json.loads((root/'config/api_football_refresh_policy.json').read_text())
    specs = {row['code']: row for row in policy['leagueIds'].values()}
    models = {p.stem: json.loads(p.read_text()) for p in
              (root/'data/statmaker/priority_refresh').glob('*.json') if p.stem != 'index'}
    github = GitHub()
    # schedule*/5 and the external watchdog already provide the next wakeup.
    # Sleeping on a runner kept this lock for ten minutes and delayed newer probes.
    run_once(models, specs, github, datetime.now(timezone.utc))


if __name__ == '__main__':
    main()
