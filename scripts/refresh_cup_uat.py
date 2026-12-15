"""Greek Cup UAT snapshots. Competition-scoped facts; cross-competition Elo is model input only.

Only this Data producer calls the provider. No production manifest or domestic stats are changed.
"""
from __future__ import annotations
import argparse, collections, hashlib, json, math, os, random, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode

ROOT=Path(__file__).resolve().parents[1]
DONE={'FT','AET','PEN'}
CODE='GRCUP'
RULES={
 'season':2026,'leaguePhaseTeams':16,'leaguePhaseGames':4,
 'playoffSeeds':[[5,12],[6,11],[7,10],[8,9]],'quarterPaths':[[1,3],[2,2],[3,1],[4,0]],
 'semiPaths':[[0,3],[1,2]],'singleTieExtraTime':False,'semiLegs':2,'finalExtraTime':True,
 'rulebook':'https://www.epo.gr/el/superbet-kypello-elladas',
 'sources':['https://www.epo.gr/el/arthra/i-agonistiki-anaptyxi-toy-superbet-kypelloy-elladas',
 'https://www.epo.gr/el/arthra/superbet-kypello-elladas-i-klirosi-tis-league-phase']}
METRICS={'Corner Kicks':'corners','Yellow Cards':'yellow','Red Cards':'red',
 'Total Shots':'shots','Shots on Goal':'sot','Fouls':'fouls','Offsides':'offsides',
 'Goalkeeper Saves':'saves','Ball Possession':'possession','Total passes':'passes',
 'Passes accurate':'accuratePasses','expected_goals':'xg','Shots off Goal':'shotsOff',
 'Blocked Shots':'blockedShots','Shots insidebox':'shotsInside','Shots outsidebox':'shotsOutside'}


def load(path,default):
 return json.loads(path.read_text()) if path.exists() else default


def save(path,doc):
 path.parent.mkdir(parents=True,exist_ok=True)
 tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(doc,ensure_ascii=False,separators=(',',':')));tmp.replace(path)


def number(v):
 if v is None or isinstance(v,bool):return None
 try:v=float(str(v).rstrip('%'))
 except (ValueError,TypeError):return None
 return v if math.isfinite(v) and v>=0 else None


def phase(raw):
 s=raw.lower()
 if 'league' in s or 'group' in s or s.startswith('greek cup -'):return 'league'
 if 'quarter' in s:return 'quarter'
 if 'semi' in s:return 'semi'
 if s in ('final','finals'):return 'final'
 if 'play' in s or 'round of 16' in s:return 'playoff'
 return 'qualifying'


def fixture(raw,league_id,season):
 league=raw.get('league')or{}
 if league.get('id')!=league_id or league.get('season')!=season:raise ValueError('Competition/season mismatch')
 f=raw['fixture'];h=raw['teams']['home'];a=raw['teams']['away'];score=raw.get('score')or{}
 if not all(isinstance(v,int)and v>0 for v in (f['id'],h['id'],a['id'])):raise ValueError('Invalid fixture identity')
 ft=score.get('fulltime')or{};ht=score.get('halftime')or{};et=score.get('extratime')or{};pen=score.get('penalty')or{}
 status=f['status']['short'];goals=raw.get('goals')or{}
 # AET/PEN must have explicit 90-minute scores. Shootout goals never enter statistics.
 if status=='FT':ft={side:ft.get(side) if ft.get(side)is not None else goals.get(side) for side in ('home','away')}
 winner=h['id'] if h.get('winner')is True else a['id'] if a.get('winner')is True else None
 return dict(id=f['id'],competitionCode=CODE,season=season,kickoff=f['date'],round=league.get('round',''),
  phase=phase(league.get('round','')),status=status,homeId=h['id'],awayId=a['id'],home=h['name'],away=a['name'],
  homeLogo=h.get('logo',''),awayLogo=a.get('logo',''),home90=ft.get('home'),away90=ft.get('away'),
  homeHT=ht.get('home'),awayHT=ht.get('away'),homeFinal=goals.get('home'),awayFinal=goals.get('away'),homeET=et.get('home'),awayET=et.get('away'),
  homePEN=pen.get('home'),awayPEN=pen.get('away'),winner=winner,stats={},events=[])


def normalize_stats(rows,f):
 sides={r.get('team',{}).get('id'):{METRICS[x['type']]:number(x.get('value')) for x in r.get('statistics',[]) if x.get('type')in METRICS} for r in rows}
 # Provider aggregate match statistics can include ET. Never relabel 120-minute totals as 90-minute facts.
 if f['status']=='AET' or (f['homeET'] is not None):return {}
 return {side:sides.get(f[side+'Id'],{}) for side in ('home','away')}


def build_model(history):
 ratings={};n=collections.Counter();gf=collections.defaultdict(list);ga=collections.defaultdict(list)
 for r in sorted(history,key=lambda r:r['fixture']['date']):
  if r['fixture']['status']['short']not in DONE:continue
  score=r.get('score',{}).get('fulltime')or{};h,a=score.get('home'),score.get('away')
  if h is None or a is None:continue
  hi=r['teams']['home']['id'];ai=r['teams']['away']['id']
  rh=ratings.setdefault(hi,1500.0);ra=ratings.setdefault(ai,1500.0)
  expected=1/(1+10**((ra-rh-55)/400));actual=1 if h>a else 0 if h<a else .5
  change=24*(actual-expected);ratings[hi]+=change;ratings[ai]-=change
  n[hi]+=1;n[ai]+=1;gf[hi].append(h);gf[ai].append(a);ga[hi].append(a);ga[ai].append(h)
 def means(h,a,neutral=False):
  shift=max(-1.1,min(1.1,(ratings.get(h,1500)+ (0 if neutral else 55)-ratings.get(a,1500))/600))
  def rate(values):return (sum(values[-15:])+8*1.25)/(len(values[-15:])+8)
  hm=math.sqrt(rate(gf[h])*rate(ga[a]))*math.exp(shift*.45)
  am=math.sqrt(rate(gf[a])*rate(ga[h]))*math.exp(-shift*.45)
  return max(.15,min(4.5,hm)),max(.15,min(4.5,am))
 return means,ratings,n


def poisson(rng,mean):
 limit=math.exp(-mean);p=1.;k=0
 while p>limit:k+=1;p*=rng.random()
 return k-1


def score_draw(rng,means,h,a,neutral=False,scale=1):
 x,y=means(h,a,neutral);return poisson(rng,x*scale),poisson(rng,y*scale)


def known_score(f):
 if f['status']not in DONE or f['home90']is None or f['away90']is None:return None
 return f['home90'],f['away90']


def one_winner(rng,means,h,a,actual=None,extra=False,neutral=False):
 if actual and known_score(actual)is not None:
  if actual['winner'] in (h,a):return actual['winner']
  x,y=known_score(actual)
 else:x,y=score_draw(rng,means,h,a,neutral)
 if x==y and extra:
  ex,ey=score_draw(rng,means,h,a,neutral,1/3);x+=ex;y+=ey
 return h if x>y else a if y>x else (h if rng.random()<.5 else a)


def find_fixture(fixtures,stage,h,a):
 rows=[f for f in fixtures if f['phase']==stage and f['homeId']==h and f['awayId']==a]
 if len(rows)>1:raise ValueError('Ambiguous cup tie')
 return rows[0] if rows else None


def two_winner(rng,means,h,a,fixtures):
 # First leg at a; return leg at h, matching EPO bracket paths.
 first=find_fixture(fixtures,'semi',a,h);second=find_fixture(fixtures,'semi',h,a)
 s1=known_score(first) if first else None;s2=known_score(second) if second else None
 x1,y1=s1 if s1 is not None else score_draw(rng,means,a,h)
 x2,y2=s2 if s2 is not None else score_draw(rng,means,h,a)
 x,y=y1+x2,x1+y2
 if x==y:
  if second and second['status']in DONE:
   finalx,finaly=second.get('homeFinal'),second.get('awayFinal')
   # Final match goals exclude the shootout. Do not assume the provider ET sub-score semantics.
   if finalx is not None and finaly is not None:x+=finalx-x2;y+=finaly-y2
   if x==y and second.get('homePEN')is not None and second.get('awayPEN')is not None:
    return h if second['homePEN']>second['awayPEN'] else a
  else:
   ex,ey=score_draw(rng,means,h,a,scale=1/3);x+=ex;y+=ey
 return h if x>y else a if y>x else h if rng.random()<.5 else a


def calculated_standings(fixtures):
 league=[f for f in fixtures if f['phase']=='league']
 if len(league)!=32 or any(known_score(f)is None for f in league):return []
 table={};names={}
 for f in league:
  x,y=known_score(f)
  for side,g,against,away in (('home',x,y,False),('away',y,x,True)):
   team=f[side+'Id'];names[team]=f[side];v=table.setdefault(team,[0]*7)
   v[0]+=3 if g>against else 1 if g==against else 0;v[1]+=g-against;v[2]+=g
   v[3]+=g if away else 0;v[4]+=int(g>against);v[5]+=int(away and g>against);v[6]+=1
 if len(table)!=16 or any(v[6]!=4 for v in table.values()):return []
 # The final tiebreaker is last-season rank. Never invent it when the first six criteria tie.
 if len({tuple(v[:6])for v in table.values()})!=16:return []
 ordered=sorted(table,key=lambda t:table[t][:6],reverse=True)
 return [dict(rank=i+1,team=dict(id=t,name=names[t]),points=table[t][0],source='calculated-from-cup-fixtures')for i,t in enumerate(ordered)]


def cup_simulation(fixtures,standings,means,runs=10000):
 league=[f for f in fixtures if f['phase']=='league'];teams={t for f in league for t in (f['homeId'],f['awayId'])}
 if len(teams)!=RULES['leaguePhaseTeams'] or len(league)!=32:
  return {'status':'unavailable','reason':'Incomplete verified league-phase fixture list','teams':[]}
 official={x['team']['id']:x['rank'] for x in standings if x.get('team',{}).get('id')in teams}
 completed=all(known_score(f)is not None for f in league)
 if completed and set(official.values())!=set(range(1,17)):
  return {'status':'unavailable','reason':'Final league-phase ranking not available','teams':[]}
 counts={t:collections.Counter()for t in teams};rng=random.Random(1962026)
 for _ in range(runs):
  table={t:[0,0,0,0,0,0]for t in teams}
  for f in league:
   h,a=f['homeId'],f['awayId'];x,y=known_score(f)or score_draw(rng,means,h,a)
   table[h][0]+=3 if x>y else 1 if x==y else 0;table[a][0]+=3 if y>x else 1 if x==y else 0
   for t,g,c,away in ((h,x,y,False),(a,y,x,True)):
    table[t][1]+=g-c;table[t][2]+=g;table[t][3]+=g if away else 0;table[t][4]+=int(g>c);table[t][5]+=int(away and g>c)
  rank=sorted(teams,key=lambda t:official[t]) if completed else sorted(teams,key=lambda t:(*[-v for v in table[t]],official.get(t,999),t))
  seed={i+1:t for i,t in enumerate(rank)}
  ps=[]
  for hi,ai in RULES['playoffSeeds']:
   h,a=seed[hi],seed[ai];counts[h]['playoff']+=1;counts[a]['playoff']+=1
   ps.append(one_winner(rng,means,h,a,find_fixture(fixtures,'playoff',h,a)))
  q=[]
  for hi,pi in RULES['quarterPaths']:
   h,a=seed[hi],ps[pi];counts[h]['quarter']+=1;counts[a]['quarter']+=1
   q.append(one_winner(rng,means,h,a,find_fixture(fixtures,'quarter',h,a)))
  sf=[]
  for hp,ap in RULES['semiPaths']:
   h,a=q[hp],q[ap];counts[h]['semi']+=1;counts[a]['semi']+=1
   sf.append(two_winner(rng,means,h,a,fixtures))
  h,a=sf;counts[h]['final']+=1;counts[a]['final']+=1
  actual=find_fixture(fixtures,'final',h,a)
  if actual is None:
   reversed_final=find_fixture(fixtures,'final',a,h)
   if reversed_final:h,a=a,h;actual=reversed_final
  counts[one_winner(rng,means,h,a,actual,True,True)]['winner']+=1
 return dict(status='ready',runs=runs,model='cup-elo-poisson-v1',
  teams=[dict(id=t,**{k:counts[t][k]/runs for k in ('playoff','quarter','semi','final','winner')})for t in sorted(teams)])


def match_simulation(f,means,ratings,samples,runs=10000,fixtures=None):
 rng=random.Random(f['id']);h,a=f['homeId'],f['awayId'];neutral=f['phase']=='final'
 dist=collections.Counter(score_draw(rng,means,h,a,neutral)for _ in range(runs))
 win=sum(n for (x,y),n in dist.items()if x>y)/runs;draw=sum(n for (x,y),n in dist.items()if x==y)/runs
 out=dict(runs=runs,homeWin=win,draw=draw,awayWin=1-win-draw,
  homeGoals=means(h,a,neutral)[0],awayGoals=means(h,a,neutral)[1],homeElo=ratings.get(h,1500),awayElo=ratings.get(a,1500),
  homeSample=samples[h],awaySample=samples[a],scores=[dict(home=x,away=y,p=n/runs)for (x,y),n in dist.most_common()],
  metrics=[])
 if f['phase'] in ('qualifying','playoff','quarter'):out['homeQualify']=win+draw*.5;out['awayQualify']=1-out['homeQualify']
 if f['phase']=='final':
  out['homeQualify']=sum(one_winner(rng,means,h,a,extra=True,neutral=True)==h for _ in range(runs))/runs
  out['awayQualify']=1-out['homeQualify']
 if f['phase']=='semi' and fixtures:
  ties=sorted([x for x in fixtures if x['phase']=='semi' and {x['homeId'],x['awayId']}=={h,a}],key=lambda x:x['kickoff'])
  if len(ties)==2 and ties[0]['kickoff']!=ties[1]['kickoff']:
   return_home=ties[-1]['homeId'];return_away=ties[-1]['awayId']
   out['homeQualify']=sum(two_winner(rng,means,return_home,return_away,fixtures)==h for _ in range(runs))/runs
   out['awayQualify']=1-out['homeQualify']
 return out


def refresh(root=ROOT,maximum=140):
 base=root/'data/statmaker/cups_uat';cache=base/'cache';cache.mkdir(parents=True,exist_ok=True)
 calls=0;pages_total=1;key=os.environ.get('API_FOOTBALL_KEY','');now=datetime.now(timezone.utc)
 def get(endpoint,**params):
  nonlocal calls,pages_total
  if calls>=maximum:raise RuntimeError('Cup request cap reached')
  calls+=1;time.sleep(.35)
  req=Request('https://v3.football.api-sports.io/'+endpoint+'?'+urlencode(params),headers={'x-apisports-key':key})
  with urlopen(req,timeout=40)as r:doc=json.loads(r.read())
  if doc.get('errors'):raise RuntimeError('Cup provider returned an error: '+str(doc['errors']))
  pages_total=(doc.get('paging')or{}).get('total',1)
  return doc['response']
 metadata=get('leagues',country='Greece',type='cup')
 candidates=[r for r in metadata if r.get('league',{}).get('name','').lower() in ('cup','greek cup') and r.get('country',{}).get('name')=='Greece']
 if len(candidates)!=1 or not any(s['year']==2026 for s in candidates[0]['seasons']):raise ValueError('Greek Cup 2026 not available')
 cup_id=candidates[0]['league']['id']
 print('CUP_PROVIDER_ID',cup_id,flush=True)
 rows=get('fixtures',league=cup_id,season=2026)
 fixtures=[fixture(x,cup_id,2026)for x in rows]
 if not fixtures:raise ValueError('Empty Greek Cup season')
 standings_doc=get('standings',league=cup_id,season=2026)
 standings=[x for r in standings_doc for group in r.get('league',{}).get('standings',[])for x in group]
 if not standings:standings=calculated_standings(fixtures)
 history=list(rows)
 for lid in (cup_id,197,494):
  for season in (2025,2026):
   if (lid,season)==(cup_id,2026):continue
   history.extend(get('fixtures',league=lid,season=season))
 for f in sorted(fixtures,key=lambda x:x['kickoff'],reverse=True):
  if f['status']not in DONE:continue
  p=cache/(str(f['id'])+'.json');old=load(p,{})
  if old and f['kickoff'][:10] < now.date().isoformat() and old.get('status')==f['status']:
   f['stats']=old.get('stats',{});f['events']=old.get('events',[]);continue
  if calls+2>maximum-20:break
  f['stats']=normalize_stats(get('fixtures/statistics',fixture=f['id']),f)
  f['events']=[dict(minute=e.get('time',{}).get('elapsed'),extra=e.get('time',{}).get('extra'),
    teamId=e.get('team',{}).get('id'),player=e.get('player',{}).get('name'),type=e.get('type'),detail=e.get('detail'))for e in get('fixtures/events',fixture=f['id'])]
  save(p,dict(status=f['status'],stats=f['stats'],events=f['events']))
 # Reuse the competition-filtered player normalizer; Cup snapshots never enter the league index.
 from refresh_player_stats import season_players,fixture_players,FIELD_KEYS
 player_state=load(cache/'players-state.json',{'pending':{},'next':1,'complete':False})
 if player_state.get('complete') and player_state.get('updatedAt','')[:10]!=now.date().isoformat():player_state={'pending':{},'next':1,'complete':False}
 for _ in range(35):
  if player_state['complete'] or calls>=maximum-10:break
  page=player_state['next'];response=get('players',league=cup_id,season=2026,page=page)
  for player in season_players(response,cup_id,2026):player_state['pending'][str(player['id'])]=player
  if page>=pages_total:player_state.update(complete=True,updatedAt=now.isoformat());break
  player_state['next']=page+1;player_state['updatedAt']=now.isoformat()
 save(cache/'players-state.json',player_state)
 player_fixtures=[]
 for f in sorted(fixtures,key=lambda x:x['kickoff'],reverse=True):
  if f['status']not in DONE:continue
  pp=cache/('players-'+str(f['id'])+'.json');saved=load(pp,None)
  if saved is None and calls<maximum-12:
   descriptor={**f,'homeName':f['home'],'awayName':f['away']}
   try:saved={**descriptor,'players':fixture_players(get('fixtures/players',fixture=f['id']),descriptor)}
   except ValueError:saved={'unsupported':True,'checkedAt':now.isoformat()}
   if saved:save(pp,saved)
  if saved and not saved.get('unsupported'):player_fixtures.append(saved)
 player_dataset=dict(schemaVersion=1,key='GRCUP-2026',code=CODE,leagueId=cup_id,season=2026,fields=FIELD_KEYS,
  seasonComplete=player_state['complete'],seasonUpdatedAt=player_state.get('updatedAt',''),players=list(player_state['pending'].values()),fixtures=player_fixtures)
 means,ratings,samples=build_model(history)
 for f in fixtures:
  if f['status']=='NS':
   f['simulation']=match_simulation(f,means,ratings,samples,fixtures=fixtures)
   metrics=[]
   for metric in ('corners','shots','sot','yellow','fouls'):
    def observed(team,against=False):
     result=[]
     for past in fixtures:
      if past['status']not in DONE:continue
      side='home' if past['homeId']==team else 'away' if past['awayId']==team else None
      if side is None:continue
      if against:side='away' if side=='home' else 'home'
      v=past.get('stats',{}).get(side,{}).get(metric)
      if v is not None:result.append(v)
     return result[-10:]
    hv,av,ha,aa=observed(f['homeId']),observed(f['awayId']),observed(f['homeId'],True),observed(f['awayId'],True)
    if min(map(len,(hv,av,ha,aa)))<3:continue
    hm=(sum(hv)/len(hv)+sum(aa)/len(aa))/2;am=(sum(av)/len(av)+sum(ha)/len(ha))/2
    rng=random.Random(f['id']+sum(map(ord,metric)));hs=[poisson(rng,hm)for _ in range(10000)];ass=[poisson(rng,am)for _ in range(10000)]
    hist=lambda values:[{'value':v,'probability':n/10000}for v,n in sorted(collections.Counter(values).items())]
    metrics.append(dict(key=metric,homeMean=hm,awayMean=am,home=hist(hs),away=hist(ass),total=hist([x+y for x,y in zip(hs,ass)])))
   f['simulation']['metrics']=metrics
   f['quotes']=[]
   if calls<maximum:
    quotes=get('odds',fixture=f['id'],bookmaker=8)
    for block in quotes:
     for bookmaker in block.get('bookmakers',[]):
      for bet in bookmaker.get('bets',[]):
       for value in bet.get('values',[]):
        odd=number(value.get('odd'))
        if odd is not None and odd>1:f['quotes'].append(dict(market=bet['name'],selection=value['value'],odd=odd,bookmaker=bookmaker['name'],quotedAt=block.get('update')))

 teams={}
 for f in fixtures:
  for side in ('home','away'):teams[f[side+'Id']]=dict(id=f[side+'Id'],name=f[side],logo=f[side+'Logo'])
 out=dict(schemaVersion=1,code=CODE,apiLeagueId=cup_id,season=2026,name='Greek Cup',country='Greece',
  updatedAt=now.isoformat(),rules=RULES,teams=list(teams.values()),fixtures=fixtures,standings=standings,
  playerDataset=player_dataset,tournament=cup_simulation(fixtures,standings,means),modelNote='Elo from league and cup results; displayed statistics are cup-only.',requests=calls)
 save(base/'GRCUP-2026.json',out)
 print(json.dumps({'fixtures':len(fixtures),'completed':sum(f['status']in DONE for f in fixtures),'requests':calls,'tournament':out['tournament']['status']}))

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--max-requests',type=int,default=140);args=p.parse_args();refresh(maximum=args.max_requests)
