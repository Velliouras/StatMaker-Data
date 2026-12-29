"""Collect current exact quotes using the existing verified bookmaker normalization."""
import argparse
import json
import os
from datetime import datetime,timezone
from pathlib import Path
import refresh_primary_odds as primary

ROOT=Path(__file__).resolve().parents[1]
OUTPUT=ROOT/"data/statmaker/sim_finder_odds.json"
STATE=ROOT/"data/statmaker/sim_finder_odds_state.json"


def refresh(root=ROOT,max_requests=96):
    now=datetime.now(timezone.utc)
    policy=primary.load(root/"config/api_football_refresh_policy.json")
    index=primary.FixtureIndex(root,policy,now)
    previous=primary.load(root/"data/statmaker/sim_finder_odds.json")
    previous_by_code={f["leagueCode"]:f for f in previous.get("feeds",[])}
    feeds=[]
    for code,fixtures in index.by_code.items():
        meta=index.policy[code]
        matches=[]
        for f in fixtures.values():
            if f.get("invalid"):
                continue
            matches.append(dict(id=str(f["id"]),apiFootballFixtureId=str(f["id"]),
                date=f["kickoff"][:10],kickoff=f["kickoff"],leagueCode=code,
                homeTeam=f["home"],awayTeam=f["away"],providerHomeTeam=f["home"],providerAwayTeam=f["away"],
                canonicalHomeTeam=f["home"],canonicalAwayTeam=f["away"],usableForStats=True,teamMappingStatus="matched",
                homeTeamLogo="https://media.api-sports.io/football/teams/"+str(f["homeId"])+".png",
                awayTeamLogo="https://media.api-sports.io/football/teams/"+str(f["awayId"])+".png",markets=[]))
        if matches:
            feeds.append(dict(leagueCode=code,country=meta["country"],competition=meta["competition"],
                season=str(meta.get("displaySeason",meta["season"])),generatedAt=now.isoformat(),
                bookmaker="Bet365",matches=matches))
    state=primary.load(root/"data/statmaker/sim_finder_odds_state.json")
    key=os.environ.get("API_FOOTBALL_KEY","")
    if not key:
        raise RuntimeError("API_FOOTBALL_KEY is required for exact quotes")
    report=primary.refresh(feeds,[previous_by_code.get(f["leagueCode"],{}) for f in feeds],
        index,state,key,now,max_requests=max_requests)
    payload=dict(contract="statmaker-sim-finder-quotes-v1",generatedAt=now.isoformat(),feeds=feeds,report=report)
    primary.write(root/"data/statmaker/sim_finder_odds.json",payload)
    primary.write(root/"data/statmaker/sim_finder_odds_state.json",state)
    primary.write(root/"reports/sim_finder_odds.json",report)
    print("SIM_FINDER_QUOTES",json.dumps(report))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--max-requests",type=int,default=96)
    args=parser.parse_args()
    refresh(max_requests=max(1,min(120,args.max_requests)))
