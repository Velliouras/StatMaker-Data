"""Opponent-adjusted, recency-weighted attack/defence model for Match Simulation.

No prices are inputs. Inputs are finished pre-fixture games; missing xG stays missing.
The stdlib coordinate solver avoids new runner dependencies. Parameters were selected on
374 chronological calibration games; the final 186-game period was held out.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
import math
import unicodedata

VERSION='match-goals-v3'
XG_WEIGHT=.65
PENALTY=5.0


def norm(value):
    return ''.join(c.lower()for c in unicodedata.normalize('NFKD',str(value or ''))if c.isalnum())


def number(value):
    if isinstance(value,bool):return None
    try:value=float(value)
    except (ValueError,TypeError):return None
    return value if math.isfinite(value)else None


def day(value):
    return datetime.fromisoformat(str(value).replace('Z','+00:00')).date().toordinal()


def training_games(fixtures,cutoff):
    cutoff=day(cutoff) if isinstance(cutoff,str)else cutoff
    games={}
    for f in fixtures:
        if f.get('status')!='FT':continue
        try:d=day(f.get('date')or f.get('date_utc'))
        except (ValueError,TypeError):continue
        if d>=cutoff:continue
        hg,ag=number(f.get('home_goals')),number(f.get('away_goals'))
        h,a=norm(f.get('home_team')),norm(f.get('away_team'))
        if not h or not a or h==a or hg is None or ag is None or min(hg,ag)<0 or not hg.is_integer()or not ag.is_integer():continue
        stats=f.get('normalized_stats')or{}
        hx,ax=number(stats.get('HxG')),number(stats.get('AxG'))
        if hx is None or ax is None:
            raw={norm(s.get('team',{}).get('name')):{x.get('type'):number(x.get('value'))for x in s.get('statistics',[])}for s in f.get('raw_statistics',[])}
            hx=raw.get(h,{}).get('expected_goals',hx);ax=raw.get(a,{}).get('expected_goals',ax)
        if hx is None or ax is None or not 0<=hx<=12 or not 0<=ax<=12:hx=ax=None
        identity=str(f.get('fixture_id')or f'{d}|{h}|{a}')
        row=dict(key=identity,day=d,home=h,away=a,hg=hg,ag=ag,hx=hx,ax=ax,
            hh=number(f.get('hthg')),ah=number(f.get('htag')))
        if identity in games and games[identity]!=row:raise ValueError('Conflicting simulation fixture identity: '+identity)
        games[identity]=row
    return sorted(games.values(),key=lambda g:(g['day'],g['key']))


@dataclass
class GoalFit:
    teams:list
    parameters:list
    games:list
    xg_coverage:float

    def means(self,home,away,neutral=False):
        home,away=norm(home),norm(away)
        if home not in self.teams or away not in self.teams or home==away:return None
        h,a=self.teams.index(home),self.teams.index(away);n=len(self.teams);p=self.parameters
        return (min(5.5,max(.12,math.exp(p[0]+(0 if neutral else p[1])+p[2+h]+p[2+n+a]))),
                min(5.5,max(.12,math.exp(p[0]+p[2+a]+p[2+n+h]))))


def fit(games,cutoff,xg_weight=XG_WEIGHT,penalty=PENALTY):
    """All pre-fixture observations are retained, with a 120-day half-life."""
    cutoff=day(cutoff) if isinstance(cutoff,str)else cutoff
    games=[g for g in games if g['day']<cutoff]
    if len(games)<20:return None
    teams=sorted({g[k]for g in games for k in ('home','away')});ids={t:i for i,t in enumerate(teams)};n=len(teams)
    if n<3:return None
    exposures=[[]for _ in range(2*n+2)];y=[];weights=[];xg_count=0
    for i,g in enumerate(games):
        h,a=ids[g['home']],ids[g['away']];xg=g['hx']is not None and g['ax']is not None
        xg_count+=xg
        y.extend([(1-xg_weight)*g['hg']+xg_weight*g['hx']if xg else g['hg'],(1-xg_weight)*g['ag']+xg_weight*g['ax']if xg else g['ag']])
        weights.extend([2**(-(cutoff-g['day'])/120)]*2)
        for j in (0,1,2+h,2+n+a):exposures[j].append(2*i)
        for j in (0,2+a,2+n+h):exposures[j].append(2*i+1)
    hm=sum(y[::2])/len(games);am=sum(y[1::2])/len(games)
    p=[0.]*(2*n+2);p[0]=math.log(max(.25,am));p[1]=math.log(max(.25,hm)/max(.25,am))
    rates=[math.exp(p[0]+(p[1]if i%2==0 else 0))for i in range(len(y))]
    converged=False
    for iteration in range(400):
        largest=0.
        for j,indices in enumerate(exposures):
            ridge=0. if j==0 else 1. if j==1 else penalty
            gradient=-ridge*p[j];curvature=ridge
            for i in indices:gradient+=weights[i]*(y[i]-rates[i]);curvature+=weights[i]*rates[i]
            if curvature<=0:continue
            delta=max(-.35,min(.35,gradient/curvature))*.8;p[j]+=delta;largest=max(largest,abs(delta));factor=math.exp(delta)
            for i in indices:rates[i]*=factor
        if largest<1e-7:converged=True;break
    if not converged and largest>1e-4:raise ValueError('Goal model failed to converge')
    return GoalFit(teams,p,games,xg_count/len(games))


def expected(model,home,away,elo=None,baseline_total=2.6,neutral=False):
    home,away=norm(home),norm(away)
    if not home or not away or home==away:return None
    hs=sum(home in (g['home'],g['away'])for g in model.games)if model else 0
    ass=sum(away in (g['home'],g['away'])for g in model.games)if model else 0
    means=model.means(home,away,neutral)if model and min(hs,ass)>=3 else None
    weight=1. if means is None else .15 if model.xg_coverage==0 and elo else 0.
    if weight:
        if not elo or any(number(v)is None for v in elo):return None
        rh,ra,scale,advantage=elo
        # A neutral total with one home term, rather than a second home-biased league baseline.
        shift=max(-1.7,min(1.7,(rh-ra+(0 if neutral else advantage))/max(1.,scale)*math.log(10)*.55))
        total=max(.8,min(6.,sum(means)if means else baseline_total));eh=total/(1+math.exp(-shift));ea=total-eh
        means=(eh,ea)if means is None else tuple(math.exp((1-weight)*math.log(m)+weight*math.log(e))for m,e in zip(means,(eh,ea)))
    if means is None:return None
    return (*means,weight,hs,ass,len(model.games)if model else 0)
