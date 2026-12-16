"""Bounded national-cup snapshots for the existing cup refresh cadence.

No league results become cup statistics. No bracket is invented for undrawn rounds.
Each snapshot retains all published fixtures; absent metrics stay unavailable.
"""
from __future__ import annotations
import collections, json, os, re, unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
import refresh_cup_uat as greek
from refresh_player_stats import season_players, fixture_players, FIELD_KEYS

CUPS = [
    dict(code='FACUP',country='England',name='FA Cup',id=45,league=39,names=['FA Cup']),
    dict(code='ESPCUP',country='Spain',name='Copa del Rey',id=143,league=140,names=['Copa del Rey']),
    dict(code='ITACUP',country='Italy',name='Coppa Italia',id=137,league=135,names=['Coppa Italia']),
    dict(code='GERCUP',country='Germany',name='DFB Pokal',id=81,league=78,names=['DFB Pokal','DFB-Pokal']),
    dict(code='FRACUP',country='France',name='Coupe de France',id=66,league=61,names=['Coupe de France']),
    dict(code='PORCUP',country='Portugal',name='Taça de Portugal',id=96,league=94,names=['Taça de Portugal']),
    dict(code='NEDCUP',country='Netherlands',name='KNVB Beker',id=90,league=88,names=['KNVB Beker']),
    dict(code='BELCUP',country='Belgium',name='Belgian Cup',id=147,league=144,names=['Cup','Belgian Cup']),
    dict(code='TURCUP',country='Turkey',name='Türkiye Kupası',id=206,league=203,names=['Cup','Turkish Cup','Türkiye Kupası'])
]
SEASON=2026
DONE=greek.DONE

def norm(value):
    return ''.join(x for x in unicodedata.normalize('NFKD',value).casefold() if x.isalnum())

def verified_metadata(rows,cup):
    matches=[r for r in rows if r.get('league',{}).get('id')==cup['id']
        and r.get('league',{}).get('type')=='Cup' and r.get('country',{}).get('name')==cup['country']
        and norm(r.get('league',{}).get('name','')) in {norm(n) for n in cup['names']}
        and any(s.get('year')==SEASON for s in r.get('seasons',[]))]
    if len(matches)!=1:raise ValueError('Unverified cup identity: '+cup['code'])
    return matches[0]


def normalized_quotes(blocks,fixtures,now):
    # Reuse the production ID + exact market-name validator, never fuzzy market guesses.
    from refresh_primary_odds import normalize_bet
    targets={f['id']:f for f in fixtures};out=collections.defaultdict(list)
    for block in blocks:
        f=targets.get(block.get('fixture',{}).get('id'))
        if f is None:continue
        league=block.get('league',{})
        if league.get('id')!=f.get('apiLeagueId') or league.get('season')!=SEASON:continue
        for book in block.get('bookmakers',[]):
            if book.get('id')!=8 or book.get('name')!='Bet365':continue
            for bet in book.get('bets',[]):
                match={'homeTeam':f['home'],'awayTeam':f['away']}
                for q in normalize_bet(bet,book['name'],match,{'id':f['id']},now.isoformat(),block.get('update')):
                    out[f['id']].append(dict(market=q['market'],selection=q['selection'],team=q.get('team'),line=q.get('line'),
                        odd=q['odds'],bookmaker=q['bookmaker'],quotedAt=q.get('oddsUpdatedAt') or q['oddsObservedAt'],
                        oddsProvider='api-football',providerMarketId=q['providerMarketId'],apiFootballFixtureId=str(f['id'])))
    return out


def metrics_for(f,fixtures):
    result=[]
    for metric in ('corners','shots','sot','yellow','fouls'):
        def observed(team,against=False):
            values=[]
            for past in sorted(fixtures,key=lambda x:x['kickoff']):
                if past['status']not in DONE:continue
                side='home' if past['homeId']==team else 'away' if past['awayId']==team else None
                if side is None:continue
                if against:side='away' if side=='home' else 'home'
                value=past.get('stats',{}).get(side,{}).get(metric)
                if value is not None:values.append(value)
            return values[-10:]
        h,a,ha,aa=observed(f['homeId']),observed(f['awayId']),observed(f['homeId'],True),observed(f['awayId'],True)
        if min(map(len,(h,a,ha,aa)))<3:continue
        hm=(sum(h)/len(h)+sum(aa)/len(aa))/2;am=(sum(a)/len(a)+sum(ha)/len(ha))/2
        rng=greek.random.Random(f['id']+sum(map(ord,metric)))
        hs=[greek.poisson(rng,hm) for _ in range(10000)];ass=[greek.poisson(rng,am)for _ in range(10000)]
        def hist(vs):return [dict(value=v,probability=n/10000)for v,n in sorted(collections.Counter(vs).items())]
        result.append(dict(key=metric,homeMean=hm,awayMean=am,home=hist(hs),away=hist(ass),total=hist([x+y for x,y in zip(hs,ass)])))
    return result


def refresh_one(root,cup,get,limit=10,now=None):
    now=now or datetime.now(timezone.utc);base=root/'data/statmaker/cups_uat';cache=base/'cache'/cup['code']
    cache.mkdir(parents=True,exist_ok=True);used=0
    def request(endpoint,**params):
        nonlocal used
        if used>=limit:raise RuntimeError('National cup request cap reached')
        used+=1
        return get(endpoint,**params)
    def cached(key,endpoint,**params):
        path=cache/(key+'.json');old=greek.load(path,{})
        if old.get('day')==now.date().isoformat():return old['response']
        rows=request(endpoint,**params);greek.save(path,dict(day=now.date().isoformat(),response=rows));return rows
    metadata=verified_metadata(cached('metadata','leagues',id=cup['id']),cup)
    rows=request('fixtures',league=cup['id'],season=SEASON)
    fixtures=[greek.fixture(row,cup['id'],SEASON,cup['code']) for row in rows]
    if not fixtures:raise ValueError('No verified season fixtures for '+cup['code'])
    for f in fixtures:f['apiLeagueId']=cup['id']
    history=list(rows)
    for league,season in [(cup['id'],SEASON-1),(cup['league'],SEASON-1),(cup['league'],SEASON)]:
        if used>=limit-3:break
        history.extend(cached(f'history-{league}-{season}','fixtures',league=league,season=season))
    previous=greek.load(base/(cup['code']+f'-{SEASON}.json'),{})
    old_by_id={f['id']:f for f in previous.get('fixtures',[])}
    coverage=next(s.get('coverage',{})for s in metadata['seasons']if s.get('year')==SEASON)
    completed=sorted([f for f in fixtures if f['status']in DONE],key=lambda x:x['kickoff'],reverse=True)
    for f in completed:
        path=cache/(str(f['id'])+'.json');old=greek.load(path,{})
        if old.get('status')==f['status']:
            f.update(stats=old.get('stats',{}),events=old.get('events',[]));continue
        if used>=limit-5:continue
        stats=request('fixtures/statistics',fixture=f['id']) if coverage.get('fixtures',{}).get('statistics_fixtures') else []
        events=request('fixtures/events',fixture=f['id']) if coverage.get('fixtures',{}).get('events') else []
        f['stats']=greek.normalize_stats(stats,f)
        f['events']=[dict(minute=e.get('time',{}).get('elapsed'),extra=e.get('time',{}).get('extra'),
            teamId=e.get('team',{}).get('id'),playerId=e.get('player',{}).get('id'),player=e.get('player',{}).get('name'),
            type=e.get('type'),detail=e.get('detail'))for e in events]
        greek.save(path,dict(status=f['status'],stats=f['stats'],events=f['events']))
    standings=[]
    if any(f['phase']=='league' for f in fixtures) and used<limit-2:
        standings=[x for r in request('standings',league=cup['id'],season=SEASON) for group in r.get('league',{}).get('standings',[]) for x in group]
    state=greek.load(cache/'players-state.json',{'pending':{},'next':1,'complete':False})
    if state.get('complete') and state.get('day')!=now.date().isoformat():state={'pending':{},'next':1,'complete':False}
    for _ in range(3):
        if not coverage.get('players') or used>=limit-1 or state['complete']:break
        page=state['next'];response=request('players',league=cup['id'],season=SEASON,page=page)
        for p in season_players(response,cup['id'],SEASON):state['pending'][str(p['id'])]=p
        total=getattr(get,'pages_total',None)
        if (total is not None and page>=total) or not response or (total is None and len(response)<20):
            state.update(complete=True,day=now.date().isoformat())
        else:state['next']=page+1
        state['updatedAt']=now.isoformat();greek.save(cache/'players-state.json',state)
    player_fixtures=[]
    for f in completed:
        pp=cache/('players-'+str(f['id'])+'.json');saved=greek.load(pp,None)
        if saved is None and coverage.get('fixtures',{}).get('statistics_players') and used<limit-1:
            descriptor={**f,'homeName':f['home'],'awayName':f['away']}
            try:saved={**descriptor,'players':fixture_players(request('fixtures/players',fixture=f['id']),descriptor)}
            except ValueError:saved={'unsupported':True}
            greek.save(pp,saved)
        if saved and not saved.get('unsupported'):player_fixtures.append(saved)
    means,ratings,samples=greek.build_model(history,{cup['league']:1500.0},asof=now)
    upcoming=[f for f in fixtures if f['status']=='NS' and now<datetime.fromisoformat(f['kickoff'].replace('Z','+00:00'))<=now+timedelta(days=14)]
    for f in fixtures:
        if f['status']!='NS':continue
        if min(samples[f['homeId']],samples[f['awayId']])>=3:
            f['simulation']=greek.match_simulation(f,means,ratings,samples)
            # Foreign cup tie formats and future draws are not the Greek bracket.
            f['simulation'].pop('homeQualify',None);f['simulation'].pop('awayQualify',None)
            f['simulation']['metrics']=metrics_for(f,fixtures)
        old=old_by_id.get(f['id'],{});f['quotes']=[]
        for q in old.get('quotes',[]):
            try:age=now-datetime.fromisoformat(q['quotedAt'].replace('Z','+00:00'))
            except (ValueError,TypeError,KeyError):continue
            if timedelta(0)<=age<=timedelta(hours=24):f['quotes'].append(q)
    if coverage.get('odds') and upcoming and used<limit:
        days=sorted({f['kickoff'][:10]for f in upcoming});quote_state=greek.load(cache/'quote-cursor.json',{'cursor':0})
        day=days[quote_state['cursor']%len(days)]
        blocks=request('odds',league=cup['id'],season=SEASON,date=day,bookmaker=8,page=1)
        fresh=normalized_quotes(blocks,fixtures,now)
        greek.save(cache/'quote-cursor.json',dict(cursor=quote_state['cursor']+1))
        for f in upcoming:
            if f['kickoff'][:10]==day:f['quotes']=fresh.get(f['id'],[])
    teams={}
    for f in fixtures:
        for side in ('home','away'):teams[f[side+'Id']]=dict(id=f[side+'Id'],name=f[side],logo=f[side+'Logo'])
    player_dataset=dict(schemaVersion=1,key=f"{cup['code']}-{SEASON}",code=cup['code'],leagueId=cup['id'],season=SEASON,fields=FIELD_KEYS,
        seasonComplete=state['complete'],seasonUpdatedAt=state.get('updatedAt',''),players=list(state['pending'].values()),fixtures=player_fixtures)
    out=dict(schemaVersion=1,code=cup['code'],apiLeagueId=cup['id'],season=SEASON,name=cup['name'],country=cup['country'],
        updatedAt=now.isoformat(),rules={'format':'provider-rounds','bracketVerified':False},teams=list(teams.values()),fixtures=fixtures,
        standings=standings,playerDataset=player_dataset,tournament=dict(status='unavailable',reason='No verified complete future bracket',teams=[]),
        modelNote='Elo from actual cup and domestic league results; displayed statistics are cup-only.',requests=used)
    greek.save(base/f"{cup['code']}-{SEASON}.json",out)
    return out


def refresh_all(root=greek.ROOT,maximum=140):
    from urllib.request import Request,urlopen
    from urllib.parse import urlencode
    import time
    if not os.environ.get('API_FOOTBALL_KEY'):raise RuntimeError('API_FOOTBALL_KEY is required')
    maximum=max(1,maximum);greek_budget=min(50,maximum)
    greek.refresh(root,greek_budget)
    remaining=maximum-greek_budget;calls=0
    def get(endpoint,**params):
        nonlocal calls
        if calls>=remaining:raise RuntimeError('Shared national-cup request cap reached')
        calls+=1;time.sleep(.35)
        req=Request('https://v3.football.api-sports.io/'+endpoint+'?'+urlencode(params),headers={'x-apisports-key':os.environ['API_FOOTBALL_KEY']})
        with urlopen(req,timeout=35)as response:doc=json.loads(response.read())
        if doc.get('errors'):raise RuntimeError('Cup provider rejected the request')
        get.pages_total=(doc.get('paging')or{}).get('total',1)
        return doc['response']
    base=root/'data/statmaker/cups_uat';state=greek.load(base/'refresh-state.json',{'cursor':0})
    cursor=state.get('cursor',0)%len(CUPS);ordered=CUPS[cursor:]+CUPS[:cursor];report=[]
    for cup in ordered:
        limit=min(10,remaining-calls)
        if limit<5:break
        try:
            out=refresh_one(root,cup,get,limit);report.append(dict(code=cup['code'],fixtures=len(out['fixtures']),requests=out['requests']))
        except Exception as error:
            report.append(dict(code=cup['code'],error=type(error).__name__))
            if getattr(error,'code',None)in (401,403,429):break
    index=[]
    for cup in [dict(code='GRCUP',country='Greece',name='Greek Cup',id=199)]+CUPS:
        doc=greek.load(base/f"{cup['code']}-{SEASON}.json",{})
        ready=(doc.get('code')==cup['code'] and doc.get('apiLeagueId')==cup['id'] and doc.get('season')==SEASON and bool(doc.get('fixtures')))
        index.append(dict(code=cup['code'],country=cup['country'],name=cup['name'],apiLeagueId=cup['id'],available=ready))
    greek.save(base/'index.json',dict(schemaVersion=1,cups=index))
    greek.save(base/'refresh-state.json',dict(cursor=(cursor+1)%len(CUPS),updatedAt=datetime.now(timezone.utc).isoformat(),report=report))
    print('NATIONAL_CUPS',json.dumps(dict(requestCap=maximum,nationalRequests=calls,cups=report)),flush=True)
