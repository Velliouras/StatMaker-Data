"""Offline rolling-date validation. Uses cached fixtures and never contacts a provider."""
import argparse,json,math,sys,hashlib
from pathlib import Path
import match_goal_model as model
import materialize_prepared_simulations as old
import materialize_prepared_team_elo as elo

CODES=['G1','E0','D1','I1','SP1','F1']

def probabilities(h,a):
    hp=[math.exp(-h)*h**i/math.factorial(i)for i in range(25)];ap=[math.exp(-a)*a**i/math.factorial(i)for i in range(25)]
    result=[0.,0.,0.]
    for i,x in enumerate(hp):
        for j,y in enumerate(ap):result[0 if i>j else 1 if i==j else 2]+=x*y
    return result

def score(rows,part,xg_weight,penalty,code):
    days=sorted({f['date'][:10]for f in rows});chosen=days[max(4,len(days)//3):];split=max(1,len(chosen)*2//3)
    chosen=chosen[:split]if part=='calibration'else chosen[split:];out=[]
    for date in chosen:
        train=[f for f in rows if f['date'][:10]<date];test=[f for f in rows if f['date'][:10]==date]
        if len(train)<30:continue
        fitted=model.fit(model.training_games(train,date),date,xg_weight,penalty);history=old.LeagueHistory(train)
        previous=elo.load_payload
        try:
            elo.load_payload=lambda entry:{'fixtures':train}
            ratings=elo.run_entry({'league_code':code,'app_season':'2026-2027'},{},18,False)
        finally:elo.load_payload=previous
        for f in test:
            h,a=model.norm(f['home_team']),model.norm(f['away_team'])
            means=fitted.means(h,a)if fitted else None
            if means is None or h not in ratings or a not in ratings:continue
            expected=history.expected(h,a,'goals')
            if expected is None:continue
            oh,oa,_=old.elo_blended_goal_means(expected[0],expected[1],history.mean(history.league_home['goals']),history.mean(history.league_away['goals']),ratings[h].rating,ratings[h].matches,ratings[a].rating,ratings[a].matches,400,65)
            true=0 if f['home_goals']>f['away_goals']else 1 if f['home_goals']==f['away_goals']else 2
            ps,prior=probabilities(*means),probabilities(oh,oa)
            out.append([-math.log(max(1e-12,ps[true])),-math.log(max(1e-12,prior[true])),sum((p-(i==true))**2 for i,p in enumerate(ps)),sum((p-(i==true))**2 for i,p in enumerate(prior))])
    return out

def summarize(data):return dict(n=len(data),**dict(zip(['newLogLoss','oldLogLoss','newBrier','oldBrier'],[sum(r[i]for r in data)/len(data)for i in range(4)])))

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--cache-directory',type=Path,required=True,help='Directory containing G1.json/E0.json/etc API-Football fixture caches');parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    allrows={code:sorted([f for f in json.loads((args.cache_directory/(code+'.json')).read_text())['fixtures']if f.get('status')=='FT'and f.get('home_goals')is not None and f.get('away_goals')is not None],key=lambda f:(f['date'],f['fixture_id']))for code in CODES}
    candidates=[]
    for xg in [.4,.65,.8]:
        for penalty in [2.,5.,9.]:
            data=[r for code,rows in allrows.items()for r in score(rows,'calibration',xg,penalty,code)]
            candidates.append((summarize(data)['newLogLoss'],xg,penalty))
    _,xg,penalty=min(candidates)
    report=dict(model=model.VERSION,configuration=dict(xgWeight=xg,penalty=penalty),calibrationGames=len(data),leagues={})
    heldout=[]
    for code,rows in allrows.items():
        data=score(rows,'heldout',xg,penalty,code);heldout+=data;report['leagues'][code]=summarize(data)
    report['heldOut']=summarize(heldout)
    report['inputs']={code:dict(sha256=hashlib.sha256((args.cache_directory/(code+'.json')).read_bytes()).hexdigest(),fixtures=len(rows))for code,rows in allrows.items()}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2))

if __name__=='__main__':main()
