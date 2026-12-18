"""Small, schedule-scoped availability snapshot. Shares the existing capped provider budget.

Never changes odds, recommendations, or the original match context cache. Uses fixture
IDs already verified in the published priority schedule, so no additional mapping calls.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

PRIORITY_CODES = {"CL", "EL", "UECL", "G1", "E0", "SP1", "D1", "I1", "F1",
                  "P1", "N1", "SC0", "T1", "SWZ"}
UPCOMING = {"NS", "1H", "HT", "2H", "ET", "BT", "P", "LIVE"}
CONTRACT = "statmaker-league-tables-v1"
BATCH_SIZE = 20


def parse_time(value: Any):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else None
    except (ValueError, TypeError):
        return None


def stamp(now):
    return now.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def number(value):
    try:
        return int(value) if value is not None else 0
    except (ValueError, TypeError):
        return 0


def read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def in_window(row, now):
    start = parse_time(row.get("kickoff"))
    return start is not None and now - dt.timedelta(hours=2) <= start <= now + dt.timedelta(hours=72)


def fixture_valid(row):
    return (number(row.get("fixtureId")) > 0 and number(row.get("homeTeamId")) > 0
            and number(row.get("awayTeamId")) > 0 and row["homeTeamId"] != row["awayTeamId"]
            and bool(row.get("homeTeam")) and bool(row.get("awayTeam")) and bool(row.get("leagueCode")))


def schedule_rows(directory: Path, now):
    index = read(directory / "index.json", {})
    if index.get("contract") != CONTRACT:
        return []
    rows = []
    for league in index.get("leagues", []):
        code = str(league.get("leagueCode", ""))
        if not code.isalnum():
            continue
        document = read(directory / f"{code}.json", {})
        if (document.get("contract") != CONTRACT or document.get("leagueCode") != code
                or document.get("season") != league.get("season")):
            continue
        for match in document.get("fixtures", []):
            if match.get("status") not in UPCOMING:
                continue
            row = {
                "fixtureId": number(match.get("fixture_id")),
                "kickoff": match.get("date_utc"),
                "homeTeamId": number(match.get("home_team_id")),
                "awayTeamId": number(match.get("away_team_id")),
                "homeTeam": match.get("home_team"),
                "awayTeam": match.get("away_team"),
                "leagueCode": code,
                "providerLeagueId": number(document.get("apiFootballLeagueId")),
                "providerSeason": number(document.get("season")),
            }
            if fixture_valid(row) and in_window(row, now):
                rows.append(row)
    return rows


def same_fixture(left, right):
    a, b = parse_time(left.get("kickoff")), parse_time(right.get("kickoff"))
    return (a is not None and b is not None and abs(a - b) <= dt.timedelta(minutes=30)
            and all(left.get(k) == right.get(k) for k in ("fixtureId", "homeTeamId", "awayTeamId", "leagueCode")))


def copy_context(row, old, now):
    if not same_fixture(row, old):
        return
    queried = parse_time(old.get("injuriesQueriedAt"))
    existing = parse_time(row.get("injuriesQueriedAt"))
    if (queried is not None and queried <= now and isinstance(old.get("injuries"), list)
            and (existing is None or queried > existing)):
        row["injuriesQueriedAt"] = old["injuriesQueriedAt"]
        row["injuries"] = old["injuries"]
    retry = parse_time(old.get("leagueInjuriesQueriedAt"))
    if retry is not None and retry <= now:
        current_retry = parse_time(row.get("leagueInjuriesQueriedAt"))
        if current_retry is None or retry > current_retry:
            row["leagueInjuriesQueriedAt"] = old["leagueInjuriesQueriedAt"]
    if old.get("lineupConfirmed") and all(isinstance(old.get(p), list) and len(old[p]) == 11
                                           for p in ("homeStarters", "awayStarters")):
        row["lineupConfirmed"] = True
        row["homeStarters"] = old["homeStarters"]
        row["awayStarters"] = old["awayStarters"]


def merge_rows(scheduled, odds_mappings, previous, now):
    # Schedule is authoritative for fixture identity. Odds-only mappings remain available
    # for competitions not yet in priority_refresh, but never override a schedule row.
    rows = {}
    for entry in scheduled:
        if fixture_valid(entry) and in_window(entry, now):
            rows[entry["fixtureId"]] = dict(entry)
    for entry in odds_mappings:
        if fixture_valid(entry) and in_window(entry, now):
            fid = entry["fixtureId"]
            if fid not in rows:
                rows[fid] = {k: entry[k] for k in ("fixtureId", "kickoff", "homeTeamId",
                                                   "awayTeamId", "homeTeam", "awayTeam", "leagueCode")}
            copy_context(rows[fid], entry, now)
    for entry in previous:
        fid = entry.get("fixtureId")
        if fid in rows:
            copy_context(rows[fid], entry, now)
    return list(rows.values())


def due(row, now):
    last = parse_time(row.get("injuriesQueriedAt"))
    return last is None or now - last >= dt.timedelta(hours=4 if
            parse_time(row["kickoff"]) <= now + dt.timedelta(hours=24) else 12)


def priority(row, now):
    # First cover never-queried fixtures, then refresh older reports. Within that,
    # prioritize major competitions and kickoffs closest to the scheduled run.
    return (parse_time(row.get("injuriesQueriedAt")) is not None,
            row["leagueCode"] not in PRIORITY_CODES, parse_time(row["kickoff"]), row["fixtureId"])


def batches(rows):
    for start in range(0, len(rows), BATCH_SIZE):
        yield rows[start:start+BATCH_SIZE]


def injury_records(items, by_id):
    grouped = {fid: [] for fid in by_id}
    for item in items:
        fid = number((item.get("fixture") or {}).get("id"))
        row = by_id.get(fid)
        if not row:
            continue
        team = number((item.get("team") or {}).get("id"))
        player = item.get("player") or {}
        name = str(player.get("name") or "").strip()
        if team not in (row["homeTeamId"], row["awayTeamId"]) or not name:
            continue
        grouped[fid].append({"teamId": team, "playerId": number(player.get("id")) or None,
            "playerName": name, "type": str(player.get("type") or "Missing Fixture"),
            "reason": str(player.get("reason") or "")})
    return grouped


def retry_greek_injuries(rows, api, now, report):
    # An empty batch result is not proof of no absences. Retry Greek fixtures by
    # documented league/season/date parameters, retaining only exact fixture/team IDs.
    # Limit to two requests per run, using the same existing shared request cap.
    groups = {}
    for row in rows:
        if row.get("leagueCode") not in {"G1", "G2"} or row.get("injuries"):
            continue
        league, season = number(row.get("providerLeagueId")), number(row.get("providerSeason"))
        last = parse_time(row.get("leagueInjuriesQueriedAt"))
        if not league or not season or (last and now - last < dt.timedelta(hours=4)):
            continue
        day = parse_time(row["kickoff"]).date().isoformat()
        groups.setdefault((league, season, day), []).append(row)
    report["greekInjuryRetryRequests"] = 0
    report["greekInjuryRetryFixturesWithData"] = 0
    # Untried dates first; prefer the top Greek division on equal retry history.
    def retry_priority(entry):
        last = min((parse_time(row.get("leagueInjuriesQueriedAt")) or
                    dt.datetime.min.replace(tzinfo=dt.timezone.utc)) for row in entry[1])
        return (last, entry[1][0]["leagueCode"] != "G1", entry[0][2])
    ordered = sorted(groups.items(), key=retry_priority)
    for (league, season, day), batch in ordered[:2]:
        if api.remaining <= 0:
            break
        report["greekInjuryRetryRequests"] += 1
        items = api.get("/injuries", {"league": league, "season": season, "date": day, "timezone": "UTC"})
        if items is None:
            continue
        by_id = {r["fixtureId"]: r for r in batch}
        grouped = injury_records(items, by_id)
        for fid, row in by_id.items():
            row["leagueInjuriesQueriedAt"] = stamp(now)
            row.update(injuriesQueriedAt=stamp(now), injuries=grouped[fid])
            report["scheduleInjuryFixturesRefreshed"] += 1
            if grouped[fid]:
                report["greekInjuryRetryFixturesWithData"] += 1


def refresh(rows, api, now, extract_lineups, report):
    retry_greek_injuries(rows, api, now, report)
    # Keep one existing-budget call for imminent confirmed lineups when necessary.
    lineups = [r for r in rows if not r.get("lineupConfirmed") and
               now - dt.timedelta(minutes=20) <= parse_time(r["kickoff"]) <= now + dt.timedelta(minutes=150)]
    if lineups and api.remaining:
        batch = sorted(lineups, key=lambda r: priority(r, now))[:BATCH_SIZE]
        by_id = {r["fixtureId"]: r for r in batch}
        items = api.get("/fixtures", {"ids": "-".join(map(str, by_id)), "timezone": "UTC"})
        if items is not None:
            for item in items:
                row = by_id.get(number((item.get("fixture") or {}).get("id")))
                if not row:
                    continue
                extracted = extract_lineups(item)
                home = extracted.get(row["homeTeamId"], [])
                away = extracted.get(row["awayTeamId"], [])
                if len({p["id"] for p in home}) == len({p["id"] for p in away}) == 11:
                    row.update(lineupConfirmed=True, homeStarters=home, awayStarters=away)
                    report["scheduleConfirmedLineups"] += 1
    # An unqueried fixture has no injury report; an empty injury list is recorded
    # only after the provider returns a successful response for the batch.
    for batch in batches(sorted((r for r in rows if due(r, now)), key=lambda r: priority(r, now))):
        if api.remaining <= 0:
            break
        by_id = {r["fixtureId"]: r for r in batch}
        items = api.get("/injuries", {"ids": "-".join(map(str, by_id)), "timezone": "UTC"})
        if items is None:
            continue
        grouped = injury_records(items, by_id)
        for fid, row in by_id.items():
            row.update(injuriesQueriedAt=stamp(now), injuries=grouped[fid])
            report["scheduleInjuryFixturesRefreshed"] += 1


def publish(directory, output, odds_cache, api, now, extract_lineups, report):
    old = read(output, {})
    rows = merge_rows(schedule_rows(directory, now), list(odds_cache.get("matchMappings", {}).values()),
                      old.get("fixtures", []) if old.get("schemaVersion") == 1 else [], now)
    report.update(scheduleAvailabilityFixtures=len(rows), scheduleInjuryFixturesRefreshed=0, scheduleConfirmedLineups=0)
    refresh(rows, api, now, extract_lineups, report)
    report["scheduleAvailabilityChecked"] = sum(bool(r.get("injuriesQueriedAt")) for r in rows)
    snapshot = {"schemaVersion": 1, "generatedAt": stamp(now),
                "fixtures": sorted(rows, key=lambda r: (r["kickoff"], r["fixtureId"]))}
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(output)
