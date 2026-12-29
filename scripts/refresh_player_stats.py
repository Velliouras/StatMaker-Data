"""Bounded, resumable player statistics shared by all StatMaker views.

Only this producer calls API-Football. Android reads checksummed published files.
Season snapshots and fixture samples stay separate; missing values stay unknown.
"""
from __future__ import annotations
import argparse,gzip,hashlib,json,math,os,time
from datetime import datetime,timezone,timedelta
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError,URLError

ROOT=Path(__file__).resolve().parents[1]
BASE="https://v3.football.api-sports.io/"
FIELDS={
 "appearances":("games","appearences"),"starts":("games","lineups"),"minutes":("games","minutes"),"rating":("games","rating"),
 "goals":("goals","total"),"assists":("goals","assists"),"shots":("shots","total"),"shots_on_target":("shots","on"),
 "passes":("passes","total"),"key_passes":("passes","key"),"pass_accuracy":("passes","accuracy"),
 "tackles":("tackles","total"),"blocks":("tackles","blocks"),"interceptions":("tackles","interceptions"),
 "duels":("duels","total"),"duels_won":("duels","won"),"dribbles":("dribbles","attempts"),"dribbles_won":("dribbles","success"),
 "dribbled_past":("dribbles","past"),"fouls":("fouls","committed"),"fouls_drawn":("fouls","drawn"),
 "yellow":("cards","yellow"),"yellow_red":("cards","yellowred"),"red":("cards","red"),
 "penalties_won":("penalty","won"),"penalties_committed":("penalty","commited"),"penalties_scored":("penalty","scored"),
 "penalties_missed":("penalty","missed"),"penalties_saved":("penalty","saved"),"goals_conceded":("goals","conceded"),"saves":("goals","saves")}
FIELD_KEYS=list(FIELDS)+["accurate_passes"]
FINISHED={"FT","AET","PEN"}
PRIORITY=["G1","G2","CL","EL","UECL","E0","F1","D1","SP1","I1"]


def load(path,default):
 try:return json.loads(path.read_text(encoding="utf-8"))
 except FileNotFoundError:return default


def write(path,value):
 path.parent.mkdir(parents=True,exist_ok=True)
 tmp=path.with_suffix(path.suffix+".tmp")
 tmp.write_text(json.dumps(value,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
 tmp.replace(path)


def number(value):
 if value is None or isinstance(value,bool):return None
 try:v=float(str(value).strip().rstrip('%'))
 except (ValueError,TypeError):return None
 return v if math.isfinite(v) and v>=0 else None


def values(stats,fixture=False):
 out=[number((stats.get(group)or{}).get(key))for group,key in FIELDS.values()]+[None]
 if fixture:
  minutes=out[FIELD_KEYS.index("minutes")]
  out[0]=1 if minutes is not None and minutes>0 else None
  substitute=(stats.get("games")or{}).get("substitute")
  out[1]=(0 if substitute else 1)if minutes is not None and minutes>0 and isinstance(substitute,bool)else None
  total=out[FIELD_KEYS.index("passes")];accurate=number((stats.get("passes")or{}).get("accuracy"))
  out[-1]=accurate if total is not None and accurate is not None and accurate<=total else None
  out[FIELD_KEYS.index("pass_accuracy")]=(100*accurate/total if total and accurate is not None and accurate<=total else None)
 else:
  i=FIELD_KEYS.index("pass_accuracy")
  if out[i] is not None and out[i]>100:out[i]=None
 return out


def profile(raw):
 pid=raw.get("id")
 if not isinstance(pid,int)or isinstance(pid,bool)or pid<=0:raise ValueError("Invalid player identity")
 return {k:raw.get(k)for k in ("id","name","firstname","lastname","age","birth","nationality","height","weight","injured","photo")}


def season_players(rows,league_id,season):
 out=[]
 for row in rows:
  player=profile(row.get("player")or{});blocks=[]
  for stats in row.get("statistics")or[]:
   league=stats.get("league")or{};team=stats.get("team")or{}
   if league.get("id")!=league_id or league.get("season")!=season:continue
   if not isinstance(team.get("id"),int):continue
   blocks.append({"teamId":team["id"],"teamName":team.get("name"),"teamLogo":team.get("logo"),
       "position":(stats.get("games")or{}).get("position"),"values":values(stats)})
  if blocks:out.append({**player,"statistics":blocks})
 return out


def fixture_players(rows,fixture):
 expected={fixture["homeId"],fixture["awayId"]};seen=set();players=[]
 for side in rows:
  tid=(side.get("team")or{}).get("id")
  if tid not in expected or tid in seen:raise ValueError("Player fixture/team identity mismatch")
  seen.add(tid)
  for row in side.get("players")or[]:
   player=profile(row.get("player")or{});statistics=row.get("statistics")or[]
   if len(statistics)!=1:continue
   stats=statistics[0]
   players.append({"id":player["id"],"name":player.get("name"),"photo":player.get("photo"),"teamId":tid,
       "position":(stats.get("games")or{}).get("position"),"values":values(stats,True)})
 if seen!=expected or not players:raise ValueError("Incomplete fixture player response")
 if len({(p["id"],p["teamId"])for p in players})!=len(players):raise ValueError("Duplicate fixture players")
 return players


class Client:
 def __init__(self,state,max_requests,daily_cap,key,now,opener=urlopen):
  day=now.date().isoformat()
  if state.get("day")!=day:state.update(day=day,used=0)
  self.state,self.maximum,self.daily_cap,self.key,self.now=state,max_requests,daily_cap,key,now
  self.calls=0;self.stopped=None;self.errors=[];self.opener=opener;self.started=time.monotonic()
 def get(self,endpoint,**params):
  if self.opener is urlopen:
   today=datetime.now(timezone.utc).date().isoformat()
   if self.state.get("day")!=today:self.state.update(day=today,used=0)
  if self.stopped:return None
  if time.monotonic()-self.started>=24*60:
   self.stopped="player-time-budget";return None
  if self.calls>=self.maximum or self.state["used"]>=self.daily_cap:
   self.stopped="player-budget";return None
  self.calls+=1;self.state["used"]+=1
  if self.opener is urlopen:time.sleep(.35)
  request=Request(BASE+endpoint+'?'+urlencode(params),headers={"x-apisports-key":self.key,"User-Agent":"StatMaker-Players/1"})
  try:
   with self.opener(request,timeout=35)as response:doc=json.loads(response.read())
  except BaseException as exc:
   if type(exc).__name__=="BudgetStop":
    self.calls-=1;self.state["used"]-=1;self.stopped="shared-budget";return None
   if isinstance(exc,(HTTPError,URLError,TimeoutError,ValueError)):
    self.errors.append({"endpoint":endpoint,"error":str(exc)[:160]});self.stopped="provider-retry-later";return None
   raise
  if not isinstance(doc.get("response"),list)or doc.get("errors"):
   self.errors.append({"endpoint":endpoint,"errors":doc.get("errors")or"invalid-response"})
   return {"response":[],"errors":doc.get("errors")or{"invalid":"response"}}
  return doc


def pending_fixture(raw,league_id,season):
 league=raw.get("league")or{};f=raw.get("fixture")or{};teams=raw.get("teams")or{}
 if league.get("id")!=league_id or league.get("season")!=season or(f.get("status")or{}).get("short")not in FINISHED:return None
 home,away=teams.get("home")or{},teams.get("away")or{}
 if not all(isinstance(v,int)and v>0 for v in(f.get("id"),home.get("id"),away.get("id"))):return None
 if not isinstance(f.get("date"),str) or len(f["date"])<19:return None
 return {"id":f["id"],"kickoff":f.get("date"),"homeId":home["id"],"awayId":away["id"],"homeName":home.get("name"),
     "awayName":away.get("name"),"round":league.get("round"),"status":f["status"]["short"]}


def refresh(root=ROOT,max_requests=1200,now=None,opener=urlopen):
 now=now or datetime.now(timezone.utc);stamp=now.isoformat()
 base=root/"data/statmaker/players";state=load(base/"state.json",{})
 policy=load(root/"config/api_football_refresh_policy.json",{});rows=policy["leagueIds"]
 state.setdefault("competitions",{});state.setdefault("coverage",{})
 initial=not state.get("initialSeasonsComplete",False)
 daily_cap=1800 if initial else 800
 if not initial:max_requests=min(max_requests,200)
 client=Client(state,max_requests,daily_cap,os.environ.get("API_FOOTBALL_KEY",""),now,opener)
 if not client.key:raise ValueError("API_FOOTBALL_KEY required")
 entries=[];documents={};tasks=[]
 ordered=sorted(rows.items(),key=lambda kv:(PRIORITY.index(kv[1]["code"])if kv[1]["code"]in PRIORITY else 100,kv[1]["country"],kv[1]["code"]))
 for lid,meta in ordered:
  key=f'{meta["code"]}-{meta["season"]}';documents[key]=load(base/"store"/(key+".json"),{"players":[],"fixtures":[],"seasonComplete":False})
  s=state["competitions"].setdefault(key,{})
  # A provider page cannot be beyond the advertised last page. Repair earlier imports
  # without discarding the visible last-good data while pagination is retried.
  if s.get("pagesTotal")is not None and s.get("pagesCollected",0)>s["pagesTotal"]:
   documents[key]["seasonComplete"]=False;documents[key].pop("seasonUpdatedAt",None)
   s["nextPage"]=1;s["pendingPlayers"]={}
  tasks.append((int(lid),meta,key,s,documents[key]))
 # Coverage is one response per season, not one charge per league.
 for year in sorted({m["season"]for _,m,_,_,_ in tasks}):
  coverage=state["coverage"].get(str(year),{})
  if coverage.get("updatedAt","")>=(now-timedelta(hours=24)).isoformat():continue
  response=client.get("leagues",season=year)
  if response and not response.get("errors"):
   available={}
   for league in response["response"]:
    lid=str((league.get("league")or{}).get("id"))
    if lid not in rows:continue
    selected=next((x for x in league.get("seasons",[])if x.get("year")==year),{})
    available[lid]=selected.get("coverage")or{}
   state["coverage"][str(year)]={"updatedAt":stamp,"leagues":available}
 # Complete unfinished imports first. A refresh never replaces a complete snapshot with partial pages.
 remaining=max(0,min(max_requests,daily_cap-state.get("used",0)))
 season_allowance=max(1,int(remaining*.60))
 for lid,meta,key,s,doc in sorted(tasks,key=lambda x:(x[4].get("seasonComplete",False),
     x[4].get("seasonUpdatedAt","") if not initial else "",ordered.index((str(x[0]),x[1])))):
  year_coverage=state["coverage"].get(str(meta["season"]))
  coverage=year_coverage.get("leagues",{}).get(str(lid),{}) if year_coverage else None
  s["coverage"]=coverage
  if not coverage or not coverage.get("players"):continue
  if doc.get("seasonUpdatedAt","")>(now-timedelta(hours=36)).isoformat()and not s.get("nextPage"):continue
  s.setdefault("nextPage",1);s.setdefault("pendingPlayers",{})
  while client.calls<season_allowance and not client.stopped:
   page=s["nextPage"];result=client.get("players",league=lid,season=meta["season"],page=page)
   if not result or result.get("errors"):break
   paging=result.get("paging")or{};total=paging.get("total")
   if paging.get("current")!=page or not isinstance(total,int)or not page<=total<=250:
    client.errors.append({"league":lid,"error":"Invalid player pagination"})
    if not doc.get("seasonComplete")and s.get("pendingPlayers"):doc["players"]=list(s["pendingPlayers"].values())
    s["nextPage"]=1;s["pendingPlayers"]={};break
   try:page_players=season_players(result["response"],lid,meta["season"])
   except ValueError as exc:
    client.errors.append({"league":lid,"error":str(exc)});break
   for player in page_players:s["pendingPlayers"][str(player["id"])]=player
   s["pagesTotal"]=total;s["pagesCollected"]=page
   if page>=total:
    doc.update(players=list(s.pop("pendingPlayers").values()),seasonComplete=True,seasonUpdatedAt=stamp)
    s.pop("nextPage",None);break
   s["nextPage"]=page+1
  if not doc.get("seasonComplete")and s.get("pendingPlayers"):doc["players"]=list(s["pendingPlayers"].values())
 # Completed fixture IDs are stable; fetch schedules periodically and backfill newest missing matches.
 queues={}
 for lid,meta,key,s,doc in tasks:
  c=s.get("coverage")or{}
  if not(c.get("fixtures")or{}).get("statistics_players"):continue
  if s.get("fixturesUpdatedAt","")<(now-timedelta(hours=12)).isoformat():
   result=client.get("fixtures",league=lid,season=meta["season"])
   if result and not result.get("errors"):
    s["fixtures"]=[f for raw in result["response"]if(f:=pending_fixture(raw,lid,meta["season"]))]
    s["fixturesUpdatedAt"]=stamp
  existing={f["id"]:f for f in doc["fixtures"]}
  deferred=s.setdefault("deferredFixtures",{})
  queues[key]=sorted((f for f in s.get("fixtures",[])if (f["id"]not in existing or (f["kickoff"]>=(now-timedelta(days=2)).isoformat() and existing[f["id"]].get("updatedAt","")<(now-timedelta(hours=6)).isoformat())) and deferred.get(str(f["id"]),"")<(now-timedelta(hours=24)).isoformat()),key=lambda f:f["kickoff"],reverse=True)
 # Batch calls return all players for up to 20 fixtures. Verify support, identities and both teams.
 for _round in range(1000):
  progressed=False
  for lid,meta,key,s,doc in tasks:
   queue=queues.get(key,[])
   if not queue or client.stopped:continue
   if s.get("batchCheckedAt","")<(now-timedelta(days=7)).isoformat():s.pop("batchSupported",None)
   batch=queue[:(20 if s.get("batchSupported")is True else 2 if s.get("batchSupported")is None else 1)]
   result=None
   if s.get("batchSupported")is not False:
    result=client.get("fixtures",ids='-'.join(str(f["id"])for f in batch))
    if result and not result.get("errors"):
     by_id={(r.get("fixture")or{}).get("id"):r for r in result["response"]}
     s["batchSupported"]=all(fid in by_id for fid in(f["id"]for f in batch)) and any(bool(r.get("players"))for r in by_id.values())
     s["batchCheckedAt"]=stamp
    elif result:s["batchSupported"]=False;s["batchCheckedAt"]=stamp
   if client.stopped:break
   if s.get("batchSupported")is not True:
    batch=batch[:1];result=client.get("fixtures/players",fixture=batch[0]["id"])
    by_id={batch[0]["id"]:{"players":result["response"]}}if result and not result.get("errors")else{}
   for fixture in batch:
    raw=by_id.get(fixture["id"],{})
    if raw.get("league")and(raw["league"].get("id")!=lid or raw["league"].get("season")!=meta["season"]):raise ValueError("Bulk fixture competition mismatch")
    try:players=fixture_players(raw.get("players")or[],fixture)
    except ValueError:
     s["deferredFixtures"][str(fixture["id"])]=stamp;continue
    doc["fixtures"]=[f for f in doc["fixtures"]if f["id"]!=fixture["id"]]+[{**fixture,"players":players,"updatedAt":stamp}]
   del queue[:len(batch)];progressed=True
  if not progressed or client.stopped:break
 state["initialSeasonsComplete"]=all(s.get("coverage") is not None and (d.get("seasonComplete")or not s["coverage"].get("players"))for _,_,_,s,d in tasks)
 state["batchSupported"]=any(s.get("batchSupported")is True for _,_,_,s,_ in tasks)
 for lid,meta,key,s,doc in tasks:
  coverage=s.get("coverage");supported=bool(coverage and(coverage.get("players")or(coverage.get("fixtures")or{}).get("statistics_players")))
  metadata={"key":key,"leagueId":lid,"code":meta["code"],"country":meta["country"],"name":meta["competition"],"season":meta["season"],"displaySeason":meta.get("displaySeason",str(meta["season"]))}
  doc.update(schemaVersion=1,fields=FIELD_KEYS,**metadata)
  doc["fixtures"].sort(key=lambda f:(f["kickoff"],f["id"]))
  write(base/"store"/(key+".json"),doc)
  raw=gzip.compress(json.dumps(doc,ensure_ascii=False,separators=(",",":")).encode(),mtime=0);digest=hashlib.sha256(raw).hexdigest()
  asset=base/"assets"/(key+'-'+digest+'.json.gz');asset.parent.mkdir(parents=True,exist_ok=True);asset.write_bytes(raw)
  team_ids={b["teamId"]for p in doc["players"]for b in p["statistics"]}|{p["teamId"]for f in doc["fixtures"]for p in f["players"]}
  entries.append({**metadata,"status":"unknown"if coverage is None else"unsupported"if not supported else"ready"if doc["seasonComplete"]else"collecting",
      "playerCount":len({p["id"]for p in doc["players"]}|{p["id"]for f in doc["fixtures"]for p in f["players"]}),
      "seasonComplete":doc["seasonComplete"],"updatedAt":doc.get("seasonUpdatedAt"),"pagesCollected":s.get("pagesCollected",0),"pagesTotal":s.get("pagesTotal"),
      "matchesCollected":len(doc["fixtures"]),"matchesTotal":len(s.get("fixtures",[])),"teamIds":sorted(team_ids),
      "path":str(asset.relative_to(root)),"url":"https://raw.githubusercontent.com/Velliouras/StatMaker-Data/main/"+str(asset.relative_to(root)),"sha256":digest,"bytes":len(raw)})
 # Keep the new immutable asset and its previously published version for in-flight readers.
 previous=load(base/"index.json",{});keep={Path(e["path"]).name for e in entries}|{Path(e["path"]).name for e in previous.get("competitions",[])}
 for p in(base/"assets").glob('*.json.gz'):
  if p.name not in keep:p.unlink()
 report={"generatedAt":stamp,"apiCalls":client.calls,"dailyCalls":state["used"],"dailyCap":daily_cap,"stopped":client.stopped,"batchSupported":state.get("batchSupported"),
     "competitions":len(entries),"ready":sum(e["seasonComplete"]for e in entries),"players":sum(e["playerCount"]for e in entries),"matches":sum(e["matchesCollected"]for e in entries),"errors":client.errors}
 write(base/"state.json",state);write(base/"index.json",{"schemaVersion":1,"generatedAt":stamp,"competitions":entries,"collection":report})
 write(root/"reports/player_stats.json",report)
 print('PLAYER_STATS_REFRESH',json.dumps(report),flush=True)
 return report


if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--max-requests',type=int,default=1200);a=p.parse_args()
 refresh(max_requests=max(0,min(a.max_requests,1200)))
