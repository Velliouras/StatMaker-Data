#!/usr/bin/env python3
"""Build a verified UEFA participant feed with a published schedule fallback.

Repairs the no-op UEFA backfill when live odds feeds have zero matches.
Reads a SHA256-verified PROD App-Ready artifact and published fixtures; it never
fabricates match statistics or calls external providers. Exports team/date
metadata, not odds prices. Feed entries remain league-scoped.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

FILES={"CL":"champions_league_odds.json",
       "EL":"europa_league_odds.json",
       "UECL":"conference_league_odds.json"}
ALIASES={"CONF":"UECL","CONFERENCE_LEAGUE":"UECL"}


def _date(value):
    try:
        d=datetime.fromisoformat(str(value or "").replace("Z","+00:00"))
        return d.astimezone(timezone.utc) if d.tzinfo else None
    except (ValueError,TypeError):
        return None


def load_bundle(root):
    raw=json.loads((root/"data/statmaker/app_ready/update_manifest.json").read_text(encoding="utf-8"))
    chosen=[x for x in raw.get("artifacts") or [] if x.get("id")=="app_ready_betting_bundle"]
    if len(chosen)!=1:
        raise ValueError("Expected one canonical betting artifact")
    item=chosen[0]
    path=(root/item["path"]).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file() or path.suffix!=".zip":
        raise ValueError("Unsafe or absent canonical App-Ready ZIP")
    actual=hashlib.sha256(path.read_bytes()).hexdigest()
    if actual!=item["sha256"]:
        raise ValueError("Canonical App-Ready checksum mismatch")
    return path,actual


PRIORITY_LEAGUE_IDS = {"CL": 2, "EL": 3, "UECL": 848}


def priority_fixtures(root, code, now):
    """Read participant metadata from the repository's published schedule."""
    path = root / "data/statmaker/priority_refresh" / f"{code}.json"
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    season = payload.get("season")
    fixtures = payload.get("fixtures")
    if (payload.get("contract") != "statmaker-league-tables-v1"
            or payload.get("leagueCode") != code
            or payload.get("apiFootballLeagueId") != PRIORITY_LEAGUE_IDS[code]
            or type(season) is not int or season not in {now.year - 1, now.year}
            or not isinstance(fixtures, list)):
        raise ValueError(f"Invalid published UEFA schedule scope: {code}")
    result = []
    seen = set()
    for row in fixtures:
        if not isinstance(row, dict):
            raise ValueError(f"Invalid published UEFA fixture: {code}")
        if row.get("status") != "NS":
            continue
        kickoff = _date(row.get("date_utc"))
        if kickoff is None:
            raise ValueError(f"Invalid published UEFA kickoff: {code}")
        if kickoff <= now:
            continue
        fixture, home_id, away_id = (row.get(k) for k in
            ("fixture_id", "home_team_id", "away_team_id"))
        home, away = (str(row.get(k) or "").strip() for k in ("home_team", "away_team"))
        if (row.get("league_code") != code or kickoff.year not in {season, season + 1}
                or any(type(n) is not int or n <= 0 for n in (fixture, home_id, away_id))
                or home_id == away_id or not home or not away
                or home.casefold() == away.casefold() or fixture in seen):
            raise ValueError(f"Invalid published UEFA participant identity: {code}")
        seen.add(fixture)
        result.append({"canonicalHomeTeam": home, "canonicalAwayTeam": away,
                       "kickoff": kickoff.isoformat(), "fixtureId": fixture,
                       "source": "PUBLISHED_PRIORITY_SCHEDULE"})
    return result


def create_feeds(root:Path,feed_dir:Path,now:datetime,*,allow_inactive:bool=False)->dict:
    root=root.resolve()
    archive,checksum=load_bundle(root)
    feed_dir.mkdir(parents=True,exist_ok=True)
    records={code:{} for code in FILES}
    counters=Counter()
    covered=set()
    with ZipFile(archive) as z:
        for name in z.namelist():
            if not name.startswith("files/app_ready_odds/") or not name.endswith(".json"):
                continue
            payload=json.loads(z.read(name))
            for scope in payload.get("leagues",[payload]):
                code=ALIASES.get(str(scope.get("leagueCode") or "").upper(),
                                 str(scope.get("leagueCode") or "").upper())
                if code not in FILES:
                    continue
                covered.add(code)
                if not isinstance(scope.get("matches", []), list):
                    raise ValueError("Invalid canonical UEFA matches: " + code)
                for match in scope.get("matches") or []:
                    if not isinstance(match,dict):
                        raise ValueError("Invalid canonical UEFA fixture")
                    date=_date(match.get("kickoff") or match.get("date"))
                    if not date:
                        counters["INVALID_KICKOFF"]+=1
                        continue
                    if date<=now:
                        counters["EXPIRED_FIXTURE"]+=1
                        continue
                    home=str(match.get("canonicalHomeTeam") or
                             match.get("homeTeam") or match.get("providerHomeTeam") or "").strip()
                    away=str(match.get("canonicalAwayTeam") or
                             match.get("awayTeam") or match.get("providerAwayTeam") or "").strip()
                    if not home or not away or home.casefold()==away.casefold():
                        counters["INVALID_TEAM_PAIR"]+=1
                        continue
                    key=(date.isoformat(),home.casefold(),away.casefold())
                    records[code][key]={
                        "canonicalHomeTeam":home,"canonicalAwayTeam":away,
                        "kickoff":date.isoformat(),
                        "source":"SHA256_VERIFIED_CANONICAL_APP_READY",
                    }
    result={}
    for code,file in FILES.items():
        path=feed_dir/file
        original=json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        live=original.get("matches", [])
        if not isinstance(live,list):
            raise ValueError("Invalid live UEFA matches: " + code)
        unique={}
        for m in live:
            key=(_date(m.get("kickoff") or m.get("date")),
                 str(m.get("canonicalHomeTeam") or m.get("homeTeam") or "").casefold(),
                 str(m.get("canonicalAwayTeam") or m.get("awayTeam") or "").casefold())
            if all(key) and key[0]>now:
                unique[key]=m
        live_count=len(unique)
        for m in records[code].values():
            key=(_date(m["kickoff"]),m["canonicalHomeTeam"].casefold(),m["canonicalAwayTeam"].casefold())
            unique.setdefault(key,m)
        schedule = priority_fixtures(root, code, now) if not unique else []
        for m in schedule:
            key = (_date(m["kickoff"]), m["canonicalHomeTeam"].casefold(),
                   m["canonicalAwayTeam"].casefold())
            unique.setdefault(key, m)
        prepared={**original,"leagueCode":code,
                  "matches":list(unique.values()),
                  "phase1CanonicalBundleChecksum":checksum}
        path.write_text(json.dumps(prepared,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        result[code]={"liveFixtures":live_count,
                      "canonicalSupplementalFixtures":len(records[code]),
                      "prioritySupplementalFixtures":len(schedule),
                      "finalFixtures":len(unique),
                      "uniqueTeamNames":len({n for m in unique.values() for n in (
                           m.get("canonicalHomeTeam") or m.get("homeTeam"),
                           m.get("canonicalAwayTeam") or m.get("awayTeam")) if n})}
    active=any(v["finalFixtures"] for v in result.values())
    if not active:
        if not allow_inactive:
            raise ValueError("UEFA live and canonical App-Ready feeds are both empty; refusing a no-op backfill")
        if covered != set(FILES) or counters["INVALID_KICKOFF"] or counters["INVALID_TEAM_PAIR"]:
            raise ValueError("Cannot confirm inactive UEFA scope: incomplete or invalid canonical feeds")
    via_schedule = any(v["prioritySupplementalFixtures"] for v in result.values())
    return {"status":"ready" if active else "inactive",
            "source": ("CANONICAL_APP_READY_PLUS_LIVE_WITH_PRIORITY_SCHEDULE"
                       if via_schedule else "SHA256_VERIFIED_CANONICAL_APP_READY_PLUS_LIVE"),
            "bundleSha256":checksum,"byLeague":result,"excluded":dict(counters),
            "apiCalls":0,"noOddsPricesExported":True}


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--root",type=Path,default=Path("."))
    ap.add_argument("--feed-dir",type=Path,required=True)
    ap.add_argument("--report",type=Path,required=True)
    ap.add_argument("--allow-inactive",action="store_true",
                    help="Skip support refresh only after verifying all three empty canonical UEFA scopes")
    ap.add_argument("--github-output",type=Path)
    args=ap.parse_args()
    result=create_feeds(args.root,args.feed_dir,datetime.now(timezone.utc),allow_inactive=args.allow_inactive)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    if args.github_output:
        with args.github_output.open("a",encoding="utf-8") as output:
            output.write("active=" + ("true" if result["status"] == "ready" else "false") + "\n")
    print("UEFA_CANONICAL_FEED_" + result["status"].upper(),json.dumps(result["byLeague"],ensure_ascii=False))


if __name__=="__main__":
    main()
