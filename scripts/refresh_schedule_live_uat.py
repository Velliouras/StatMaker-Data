#!/usr/bin/env python3
"""Shared, bounded minute score updates, using the existing five-minute wakeup.

No standings/events/statistics calls. At most twenty shared date requests; the
normal Priority refresh supplies the first snapshot. Production and existing UAT
clients receive identical snapshots from the same provider requests.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import time

CONTRACT = 'statmaker-schedule-live-v1'
FEED = 'data/statmaker/live_scores.json'
UAT_FEED = 'data/statmaker/live_scores_uat.json'
OUTPUTS = (FEED, UAT_FEED)
MINUTE_LEAGUES = frozenset(('E0', 'SP1', 'D1', 'I1', 'F1', 'G1', 'G2', 'P1', 'SWZ', 'T1', 'N1', 'SC0', 'CL', 'EL', 'UECL'))
MAX_REQUESTS = 20
MAX_DURATION_MINUTES = 20
LIVE = frozenset(('1H', 'HT', '2H', 'ET', 'BT', 'P', 'LIVE'))
FINISHED = frozenset(('FT', 'AET', 'PEN'))


def instant(value):
    try:
        value = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return value.astimezone(timezone.utc) if value.tzinfo else None
    except (ValueError, TypeError):
        return None


def read(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def integer(value, low=0, high=99):
    return value if type(value) is int and low <= value <= high else None


def compact(f, code, league_id, season, checked, now):
    start = instant(f.get('date_utc'))
    stamp = instant(checked)
    fid = integer(f.get('fixture_id'), 1, 2**53)
    if not fid or not start or not stamp or stamp > now or not now-timedelta(hours=8) <= start <= now+timedelta(days=1):
        return None
    if not f.get('home_team') or not f.get('away_team') or f['home_team'] == f['away_team']:
        return None
    return dict(fixture_id=fid, league_code=code, league_id=int(league_id), season=int(season),
                date_utc=start.isoformat(), home_team=f['home_team'], away_team=f['away_team'],
                home_team_id=integer(f.get('home_team_id'), 1, 2**53),
                away_team_id=integer(f.get('away_team_id'), 1, 2**53),
                status=f.get('status') or 'TBD', home_goals=integer(f.get('home_goals')),
                away_goals=integer(f.get('away_goals')), checkedAtUTC=stamp.isoformat(),
                elapsed=integer(f.get('elapsed'),0,130), extra_time=integer(f.get('extra_time'),0,60))


def seed(root, now):
    specs = read(root/'config/api_football_refresh_policy.json').get('leagueIds', {})
    result = {}
    # During rollout an older running job may still update only the UAT alias.
    # Retain the freshest verified fixture from either path before the next tick.
    for output in OUTPUTS:
        previous = read(root/output)
        if previous.get('contract') != CONTRACT:
            continue
        for f in previous.get('fixtures', []):
            spec = specs.get(str(f.get('league_id')), {})
            if spec.get('code') != f.get('league_code') or spec.get('season') != f.get('season'):
                continue
            row = compact(f, spec['code'], f['league_id'], spec['season'], f.get('checkedAtUTC'), now)
            if row:
                old = result.get(row['fixture_id'])
                if old and (old['checkedAtUTC'] > row['checkedAtUTC'] or
                            old['status'] in FINISHED and row['status'] not in FINISHED):
                    continue
                result[row['fixture_id']] = row
    for league_id, spec in specs.items():
        doc = read(root/'data/statmaker/priority_refresh'/(spec['code']+'.json'))
        if (doc.get('contract') != 'statmaker-league-tables-v1' or
                doc.get('season') != spec['season'] or doc.get('apiFootballLeagueId') != int(league_id)):
            continue
        for f in doc.get('fixtures', []):
            row = compact(f, spec['code'], league_id, spec['season'], doc.get('resultsCheckedAtUTC'), now)
            if row:
                old = result.get(row['fixture_id'])
                if old and (old['checkedAtUTC'] > row['checkedAtUTC'] or
                            old['status'] in FINISHED and row['status'] not in FINISHED):
                    continue
                result[row['fixture_id']] = row
    return specs, result


def active(f, now):
    start = instant(f['date_utc'])
    return ((f['status'] in LIVE and now-timedelta(hours=6) <= start <= now) or
            (f['status'] in ('NS', 'TBD') and now-timedelta(minutes=15) <= start <= now+timedelta(minutes=5)))


def merge(rows, raw, specs, date, now):
    changed = False
    for f in raw:
        league = f.get('league') or {}
        spec = specs.get(str(league.get('id')), {})
        code = spec.get('code')
        if not code or spec.get('season') != league.get('season'):
            continue
        if code in ('CL', 'EL', 'UECL') and any(w in str(league.get('round', '')).lower() for w in ('qualif', 'preliminary')):
            continue
        fixture, teams, goals = f.get('fixture') or {}, f.get('teams') or {}, f.get('goals') or {}
        home, away = teams.get('home') or {}, teams.get('away') or {}
        start = instant(fixture.get('date'))
        if not start or start.date().isoformat() != date:
            continue
        old = rows.get(fixture.get('id'))
        if old and (old['league_id'] != league['id'] or old['season'] != league['season'] or
                    old['home_team_id'] != home.get('id') or old['away_team_id'] != away.get('id')):
            continue
        if (code not in MINUTE_LEAGUES and old and instant(old['checkedAtUTC']) and
                int(instant(old['checkedAtUTC']).timestamp())//300 >= int(now.timestamp())//300):
            continue
        row = compact(dict(fixture_id=fixture.get('id'), date_utc=fixture.get('date'),
            home_team=old['home_team'] if old else home.get('name'), away_team=old['away_team'] if old else away.get('name'),
            home_team_id=home.get('id'), away_team_id=away.get('id'),
            status=(fixture.get('status') or {}).get('short'), home_goals=goals.get('home'), away_goals=goals.get('away'),
            elapsed=(fixture.get('status') or {}).get('elapsed'), extra_time=(fixture.get('status') or {}).get('extra')),
            code, league['id'], league['season'], now.isoformat(), now)
        if not row or old and old['status'] in FINISHED and row['status'] not in FINISHED:
            continue
        if row['status'] in FINISHED and (row['home_goals'] is None or row['away_goals'] is None):
            continue
        rows[row['fixture_id']] = row
        changed = True
    return changed


def save(root, rows, now):
    payload = json.dumps(dict(contract=CONTRACT, generatedAtUTC=now.isoformat(),
        minuteLeagues=sorted(MINUTE_LEAGUES), fixtures=sorted(rows.values(), key=lambda f: f['fixture_id'])),
        ensure_ascii=False, separators=(',', ':'))+'\n'
    for output in OUTPUTS:
        path = root/output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding='utf-8')


def publish(root):
    def command(*args):
        return subprocess.run(args, cwd=root, check=True, capture_output=True, text=True)
    # A queued job may still use the previous sparse-checkout definition.
    command('git', 'add', '--sparse', '--', *OUTPUTS)
    diff = subprocess.run(['git', 'diff', '--cached', '--quiet', '--', *OUTPUTS], cwd=root)
    if diff.returncode == 0:
        return
    if diff.returncode != 1:
        raise RuntimeError('Cannot inspect UAT live changes')
    command('git', 'commit', '-m', 'Refresh shared schedule live scores [skip ci]')
    # Rebase exactly this owned-path commit, preserving other Data producers.
    command(sys.executable, '.github/scripts/publish_generated_paths.py',
            '--path-prefix', FEED, '--path-prefix', UAT_FEED)


def run(root, provider, clock, sleep, publisher=lambda root: None, max_requests=MAX_REQUESTS):
    if not 0 <= max_requests <= MAX_REQUESTS:
        raise ValueError('Live request cap must be between zero and twenty')
    now = clock()
    specs, rows = seed(root, now)
    save(root, rows, now)
    publisher(root)
    calls = 0
    # Bounded by both elapsed time and request count, including midnight matches.
    deadline = now + timedelta(minutes=MAX_DURATION_MINUTES)
    while calls < max_requests:
        now = clock()
        active_rows = [f for f in rows.values() if active(f, now)]
        if not active_rows or now >= deadline:
            break
        target = datetime.fromtimestamp((int(now.timestamp())//60+1)*60, timezone.utc)
        while clock() < target:
            sleep(min(30, (target-clock()).total_seconds()))
        now = clock()
        if now > deadline:
            break
        active_rows = [f for f in active_rows
                       if int(instant(f['checkedAtUTC']).timestamp())//(60 if f['league_code'] in MINUTE_LEAGUES else 300) <
                          int(now.timestamp())//(60 if f['league_code'] in MINUTE_LEAGUES else 300)]
        if not active_rows:
            continue
        dates = {instant(f['date_utc']).date().isoformat() for f in active_rows}
        # A match spanning midnight keeps its original UTC day, including FT.
        date = min(dates, key=lambda day: min(instant(f['checkedAtUTC']) for f in active_rows
                                             if instant(f['date_utc']).date().isoformat() == day))
        candidates = [f for f in active_rows if instant(f['date_utc']).date().isoformat() == date]
        if all(int(instant(f['checkedAtUTC']).timestamp())//(60 if f['league_code'] in MINUTE_LEAGUES else 300) >=
               int(now.timestamp())//(60 if f['league_code'] in MINUTE_LEAGUES else 300) for f in candidates):
            continue
        calls += 1
        try:
            raw = provider.get('fixtures', {'date': date, 'timezone': 'UTC'}, 'primary')
        except Exception as exc:
            # Keep verified values and their old timestamps. No immediate retry.
            print('UAT_LIVE_PROVIDER_ERROR '+type(exc).__name__, flush=True)
            continue
        merge(rows, raw, specs, date, now)
        save(root, rows, now)
        publisher(root)
    return calls


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--max-requests', type=int, default=MAX_REQUESTS, choices=range(MAX_REQUESTS+1))
    args = parser.parse_args()
    from scripts.refresh_priority_matches import Provider
    root = Path(__file__).resolve().parents[1]
    run(root, Provider(args.max_requests), lambda: datetime.now(timezone.utc), time.sleep,
        publish if args.publish else lambda root: None, args.max_requests)


if __name__ == '__main__':
    main()
