"""Refresh domestic Match Simulation goals from cached facts only.

Writes only the explorer summary/goal evidence/goal-half distributions. Betting
prepared_simulations, league tables, non-goal metrics and UEFA remain protected.
"""
from __future__ import annotations
import argparse,collections,hashlib,json,random,sqlite3,time
from pathlib import Path
import match_goal_model as model
import materialize_prepared_simulations as legacy
from simulation_precision import MATCH_SIMULATION_RUNS
from simulation_priority_inputs import overlay

UEFA=('champions_league','europa_league','conference_league')
WIRE_MODEL='match-monte-carlo-v2-elo'  # Existing APKs validate this serialized contract.

def protected_digest(con):
    out=hashlib.sha256()
    exclusions={
        'prepared_match_simulations':"competition_id IN ('champions_league','europa_league','conference_league')",
        'prepared_match_explorer_simulations':"competition_id IN ('champions_league','europa_league','conference_league') OR metric_key!='goals'",
        'prepared_match_metric_simulations':"competition_id IN ('champions_league','europa_league','conference_league') OR metric_key NOT IN ('goals_1h','goals_2h')"}
    for name,schema in con.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        quoted='"'+name.replace('"','""')+'"';out.update(repr((name,schema)).encode())
        query='SELECT * FROM '+quoted
        if name in exclusions:query+=' WHERE '+exclusions[name]
        pk=[r[1]for r in sorted(con.execute('PRAGMA table_info('+quoted+')'),key=lambda r:r[5])if r[5]]
        query+=' ORDER BY '+(','.join('"'+k.replace('"','""')+'"'for k in pk)if pk else 'rowid')
        for row in con.execute(query):out.update(repr(tuple(row)).encode());out.update(b'\n')
    return out.hexdigest()


def refresh(con,root,runs=MATCH_SIMULATION_RUNS,state=None):
    state=state if state is not None else {}
    con.row_factory=sqlite3.Row
    before=protected_digest(con);index=json.loads((root/'data/statmaker/domestic_enriched/index.json').read_text())
    matches=list(con.execute("""SELECT m.*,f.league_code,f.season,f.home_team,f.away_team,f.local_date,f.kickoff
        FROM prepared_match_simulations m JOIN prepared_fixture_matches f
        USING(competition_id,snapshot_version,match_key)
        WHERE m.competition_id NOT IN ('champions_league','europa_league','conference_league')"""))
    payloads={};models={};updated=0;unchanged=0;unavailable=[];examples=[]
    try:
        con.execute('BEGIN')
        for match in matches:
            scope=(match['competition_id'],match['snapshot_version'],match['match_key'])
            entries=[e for e in index.get('leagues',[])if e.get('league_code')==match['league_code']
                and (str(e.get('app_season'))==str(match['season'])or str(e.get('api_football_season'))==str(match['season']))
                and (root/str(e.get('cache_path')or'')).is_file()]
            entry=max(entries,key=lambda e:int(e.get('completed_fixtures')or 0))if entries else None
            if entry is None:unavailable.append(match['match_key']);continue
            path=str(entry.get('cache_path')or'')
            if not path or not (root/path).is_file():unavailable.append(match['match_key']);continue
            if path not in payloads:
                raw=json.loads((root/path).read_text());league_id=entry.get('api_football_league_id')
                if raw.get('league_id')and str(raw['league_id'])!=str(league_id):raise ValueError('Match model league identity mismatch')
                if raw.get('season')and entry.get('api_football_season')and str(raw['season'])!=str(entry['api_football_season']):raise ValueError('Match model season identity mismatch')
                payloads[path]=overlay(root,entry,raw)
            cutoff=match['local_date']or match['kickoff'][:10];cache_key=(path,cutoff)
            if cache_key not in models:
                games=model.training_games(payloads[path].get('fixtures',[]),cutoff)
                models[cache_key]=(model.fit(games,cutoff),games)
            fitted,games=models[cache_key];h,a=model.norm(match['home_team']),model.norm(match['away_team'])
            elo=legacy.load_match_elo(con,match['league_code'],match['season'],h,a)
            elo_values=(elo[0],elo[2],elo[4],elo[5])if elo else None
            # Historical rows cannot borrow today's ratings. Reconstruct only from their prefix.
            if str(cutoff)<time.strftime('%Y-%m-%d',time.gmtime()):elo_values=None
            expected=model.expected(fitted,h,a,elo_values,match['expected_home_goals']+match['expected_away_goals'])
            if expected is None:unavailable.append(match['match_key']);continue
            hm,am,weight,hs,ass,ls=expected
            fingerprint=hashlib.sha256(json.dumps(dict(games=games,means=(hm,am),version=model.VERSION,runs=runs),sort_keys=True,separators=(',',':')).encode()).hexdigest()[:20]
            version=model.VERSION+':'+fingerprint
            state_key='|'.join(scope)
            def result_hash(hm,am,count,cells):return hashlib.sha256(repr((hm,am,count,cells)).encode()).hexdigest()
            previous=state.get(state_key,{})
            if (previous.get('input')==fingerprint and match['simulation_model']==WIRE_MODEL and
                previous.get('result')==result_hash(match['expected_home_goals'],match['expected_away_goals'],match['simulation_runs'],match['score_distribution_json'])):
                unchanged+=1;continue
            rng=random.Random(int(hashlib.sha256(('|'.join(scope)+'|'+version).encode()).hexdigest()[:16],16))
            hd=legacy.simulate_counts(rng,legacy.distribution_cdf(hm,None,24),runs);ad=legacy.simulate_counts(rng,legacy.distribution_cdf(am,None,24),runs)
            counts=collections.Counter(zip(hd,ad));cells=[dict(homeGoals=h,awayGoals=a,probability=n/runs)for(h,a),n in sorted(counts.items())]
            hp=sum(n for(h,a),n in counts.items()if h>a)/runs;dp=sum(n for(h,a),n in counts.items()if h==a)/runs;ap=sum(n for(h,a),n in counts.items()if h<a)/runs
            now=int(time.time()*1000)
            con.execute("""UPDATE prepared_match_simulations SET simulation_model=?,simulation_runs=?,
                expected_home_goals=?,expected_away_goals=?,home_win_probability=?,draw_probability=?,away_win_probability=?,
                score_distribution_json=?,history_home_sample=?,history_away_sample=?,history_league_sample=?,elo_weight=?,generated_at_ms=?
                WHERE competition_id=? AND snapshot_version=? AND match_key=?""",
                (WIRE_MODEL,runs,hm,am,hp,dp,ap,json.dumps(cells,separators=(',',':')),hs,ass,ls,weight,now,*scope))
            selected=list(con.execute('SELECT * FROM prepared_selections WHERE competition_id=? AND snapshot_version=? AND match_key=?',scope))
            con.execute("DELETE FROM prepared_match_explorer_simulations WHERE competition_id=? AND snapshot_version=? AND match_key=? AND metric_key='goals'",scope)
            for row in selected:
                if legacy.metric_for_submarket(row['identity_sub_market_key']or'')!='goals':continue
                result=legacy.evaluate_selection(row,dict(homeTeam=match['home_team'],awayTeam=match['away_team']),hd,ad)
                if result is None:continue
                con.execute("""INSERT OR REPLACE INTO prepared_match_explorer_simulations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (scope[0],scope[1],row['selection_key'],scope[2],*result,runs,WIRE_MODEL,'goals',hm,am,match['elo_model_version'],match['home_elo_rating'],match['away_elo_rating'],weight,now))
            history=legacy.LeagueHistory([f for f in payloads[path].get('fixtures',[])if str(f.get('date')or f.get('date_utc')or'')[:10]<cutoff])
            halves=legacy.simulate_goal_halves(history,h,a,hd,ad,rng)
            con.execute("DELETE FROM prepared_match_metric_simulations WHERE competition_id=? AND snapshot_version=? AND match_key=? AND metric_key IN ('goals_1h','goals_2h')",scope)
            for metric,(first,second,exp,outcomes)in halves.items():
                def histogram(values):return json.dumps([[n,c/runs]for n,c in sorted(collections.Counter(values).items())],separators=(',',':'))
                con.execute("""INSERT INTO prepared_match_metric_simulations
                    (competition_id,snapshot_version,match_key,metric_key,simulation_runs,simulation_model,expected_home_count,expected_away_count,
                     history_home_sample,history_away_sample,history_league_sample,home_histogram_json,away_histogram_json,total_histogram_json,period_outcomes_json,generated_at_ms)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (*scope,metric,runs,version,*exp,histogram(first),histogram(second),histogram([x+y for x,y in zip(first,second)]),json.dumps(outcomes),now))
            state[state_key]=dict(input=fingerprint,result=result_hash(hm,am,runs,json.dumps(cells,separators=(',',':'))))
            updated+=1
            if len(examples)<30:examples.append(dict(league=match['league_code'],home=match['home_team'],away=match['away_team'],means=[hm,am],probabilities=[hp,dp,ap],xgCoverage=fitted.xg_coverage if fitted else 0))
        if protected_digest(con)!=before:raise ValueError('Match goal refresh changed protected data')
        if con.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('Match goal refresh database integrity failed')
        con.commit()
    except BaseException:
        con.rollback();raise
    return dict(model=model.VERSION,updated=updated,unchanged=unchanged,unavailable=len(unavailable),protectedTablesUnchanged=True,examples=examples)


def refresh_file(db,root,runs=MATCH_SIMULATION_RUNS):
    manifest_path=db.parent.parent/'bundle_manifest.json'
    manifest=json.loads(manifest_path.read_text())if manifest_path.is_file()else {}
    state=manifest.setdefault('matchGoalModelFingerprints',{})
    with sqlite3.connect(db)as con:report=refresh(con,root,runs=runs,state=state)
    if manifest_path.is_file():
        manifest['matchGoalModel']=model.VERSION
        manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    return report


def main():
    parser=argparse.ArgumentParser();parser.add_argument('db',type=Path);args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    print('MATCH_GOAL_MODEL_REFRESH',json.dumps(refresh_file(args.db,root)),flush=True)

if __name__=='__main__':main()
