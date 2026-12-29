"""Shared five-minute fixture details and persistent daily history. No device API calls."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import math
from pathlib import Path
from api_football_budget import BudgetStop
from scripts.build_league_tables_program import instant, goal_events

FOLDER = 'data/statmaker/match_details'
CONTRACT = 'statmaker-schedule-live-v1'
LIVE = {'1H', 'HT', '2H', 'ET', 'BT', 'P', 'LIVE'}
DONE = {'FT', 'AET', 'PEN'}
METRICS = {'Total Shots':'S', 'Shots on Goal':'ST', 'Shots off Goal':'ShotsOffTarget',
    'Shots insidebox':'ShotsInsideBox', 'Shots outsidebox':'ShotsOutsideBox', 'Blocked Shots':'BlockedShots',
    'Fouls':'F', 'Corner Kicks':'C', 'Offsides':'Offsides', 'Ball Possession':'Possession',
    'Yellow Cards':'Y', 'Red Cards':'R', 'Goalkeeper Saves':'Saves', 'Total passes':'Passes',
    'Passes accurate':'PassesAccurate', 'Passes %':'PassAccuracy', 'expected_goals':'xG'}

def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}

def integer(n, low=0, high=130):
    return n if type(n) is int and low <= n <= high else None

def statistics(raw, fixture):
    result, seen = {}, set()
    for row in raw if isinstance(raw, list) else []:
        tid = (row.get('team') or {}).get('id')
        side = 'H' if tid == fixture.get('home_team_id') else 'A' if tid == fixture.get('away_team_id') else None
        if side is None or side in seen:
            continue
        seen.add(side)
        for item in row.get('statistics') or []:
            code, value = METRICS.get(item.get('type')), item.get('value')
            if code is None or value is None or isinstance(value, bool):
                continue
            try: value = float(str(value).rstrip('%'))
            except (TypeError, ValueError): continue
            if math.isfinite(value) and value >= 0:
                result[side+code] = value
    return result

def cards(raw, fixture):
    if not isinstance(raw, list):
        return None
    result, seen = [], set()
    kinds = {'yellow card':'yellow', 'red card':'red', 'second yellow card':'second_yellow'}
    for item in raw:
        if item.get('type') != 'Card': continue
        kind = kinds.get(str(item.get('detail', '')).lower())
        player, team, clock = item.get('player') or {}, item.get('team') or {}, item.get('time') or {}
        side = 'home' if team.get('id') == fixture.get('home_team_id') else 'away' if team.get('id') == fixture.get('away_team_id') else None
        minute = integer(clock.get('elapsed'))
        if not kind or side is None or minute is None or not str(player.get('name') or '').strip(): continue
        if 'coach' in str(item.get('comments') or '').lower(): continue
        extra = integer(clock.get('extra'), 0, 60) or 0
        key = (side, player.get('id'), player['name'], minute, extra, kind)
        if key in seen: continue
        seen.add(key)
        result.append(dict(team=fixture[side+'_team'], player=player['name'].strip(),
            playerId=player.get('id'), minute=minute, extraMinute=extra, kind=kind))
    return sorted(result, key=lambda e:(e['minute'], e['extraMinute']))

def refresh(root, docs, provider, now, max_calls=8):
    """Use at most eight batched calls inside the existing Priority per-run cap."""
    folder = root/FOLDER
    index = read(folder/'index.json')
    days, touched, refs = {}, set(), {}
    stamp = now.isoformat()
    def day_rows(day):
        if day not in days:
            doc = read(folder/(day+'.json'))
            days[day] = {f['fixture_id']:f for f in doc.get('fixtures', [])}
        return days[day]
    for doc in docs.values():
        for fixture in doc.get('fixtures', []):
            start = instant(fixture.get('date_utc'))
            if not start or start > now+timedelta(days=1): continue
            fid = fixture.get('fixture_id')
            if type(fid) is not int or fid <= 0: continue
            day = start.astimezone(ZoneInfo('Europe/Athens')).date().isoformat()
            rows = day_rows(day)
            previous = rows.get(fid, {})
            row = {**previous, **{k:fixture.get(k) for k in ('fixture_id','date_utc','home_team','away_team',
                'home_team_id','away_team_id','home_goals','away_goals','status','elapsed','extra_time','venue')}}
            row.update(league_code=doc['leagueCode'], league_id=doc['apiFootballLeagueId'], season=doc['season'])
            if previous.get('status') in DONE and row.get('status') not in DONE: continue
            row['normalized_stats'] = fixture.get('normalized_stats') or previous.get('normalized_stats') or {}
            for key in ('goal_events','goal_events_score','card_events'):
                if key in fixture: row[key] = fixture[key]
            if row != previous:
                row['checkedAtUTC'] = doc.get('resultsCheckedAtUTC') or stamp
                rows[fid] = row; touched.add(day)
            refs[fid] = (doc, fixture, rows[fid], day)
    last = instant(index.get('lastAttemptUTC'))
    due = last is None or int(last.timestamp())//300 < int(now.timestamp())//300
    calls, errors = 0, []
    if due:
        candidates = []
        for fid, (_, fixture, record, _) in refs.items():
            start = instant(fixture['date_utc'])
            status = fixture.get('status')
            live = status in LIVE or status in ('NS','TBD') and now-timedelta(minutes=15) <= start <= now
            final = status in DONE and start >= now-timedelta(days=1) and not record.get('detailsFinalized')
            if live or final:
                candidates.append(fid)
        candidates.sort(key=lambda fid:(refs[fid][2].get('detailsCheckedAtUTC', ''),
                                        refs[fid][1].get('status') not in LIVE, fid))
        for offset in range(0, min(len(candidates), max_calls*20), 20):
            batch = candidates[offset:offset+20]
            calls += 1
            try:
                raw = provider.get('fixtures', {'ids':'-'.join(map(str,batch)), 'timezone':'UTC'}, 'primary')
            except BudgetStop as exc:
                errors.append('budget: '+exc.reason); break
            except (OSError, ValueError, RuntimeError) as exc:
                errors.append(type(exc).__name__); continue
            for item in raw:
                f, league, teams = item.get('fixture') or {}, item.get('league') or {}, item.get('teams') or {}
                fid = f.get('id')
                if fid not in batch: continue
                doc, fixture, record, day = refs[fid]
                if (league.get('id') != doc['apiFootballLeagueId'] or league.get('season') != doc['season'] or
                    (teams.get('home') or {}).get('id') != fixture.get('home_team_id') or
                    (teams.get('away') or {}).get('id') != fixture.get('away_team_id')): continue
                status = (f.get('status') or {}).get('short')
                if fixture.get('status') in DONE and status not in DONE: continue
                goals = item.get('goals') or {}
                hg, ag = integer(goals.get('home'),0,99), integer(goals.get('away'),0,99)
                if status in LIVE|DONE and (hg is None or ag is None): continue
                fixture.update(status=status, home_goals=hg, away_goals=ag,
                    elapsed=integer((f.get('status') or {}).get('elapsed')),
                    extra_time=integer((f.get('status') or {}).get('extra'),0,60))
                stats = statistics(item.get('statistics'), fixture)
                if stats:
                    fixture['normalized_stats'] = {**(fixture.get('normalized_stats') or {}), **stats}
                    record.update(normalized_stats=fixture['normalized_stats'], statsCheckedAtUTC=stamp)
                events = item.get('events')
                verified = goal_events(events, fixture) if isinstance(events,list) and hg is not None and ag is not None else None
                if verified is not None:
                    fixture.update(goal_events=verified, goal_events_score=[hg,ag], goal_events_status=status,
                        goal_events_checked_at=stamp, live_goal_tracking=True)
                elif fixture.get('goal_events_score') != [hg,ag]:
                    fixture.pop('goal_events',None);fixture.pop('goal_events_score',None)
                    record.pop('goal_events',None);record.pop('goal_events_score',None)
                cc = cards(events, fixture)
                if cc is not None:
                    fixture['card_events'] = cc
                    record['cardsCheckedAtUTC'] = stamp
                record.update({k:fixture.get(k) for k in ('status','home_goals','away_goals','elapsed','extra_time')})
                for key in ('goal_events','goal_events_score','card_events'):
                    if key in fixture: record[key] = fixture[key]
                record.update(checkedAtUTC=stamp, detailsCheckedAtUTC=stamp, detailsFinalized=status in DONE)
                touched.add(day)
        index['lastAttemptUTC'] = stamp
    changed = bool(touched) or due
    folder.mkdir(parents=True,exist_ok=True)
    for day in touched:
        payload = dict(contract=CONTRACT, localDate=day, generatedAtUTC=stamp,
                       fixtures=sorted(days[day].values(),key=lambda f:f['fixture_id']))
        (folder/(day+'.json')).write_text(json.dumps(payload,ensure_ascii=False,separators=(',',':'))+'\n')
    if changed:
        index.update(contract=CONTRACT, intervalMinutes=5, lastRunUTC=stamp, requests=calls, errors=errors)
        (folder/'index.json').write_text(json.dumps(index,ensure_ascii=False)+'\n')
    return changed
