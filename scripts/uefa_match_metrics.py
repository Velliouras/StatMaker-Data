"""Publish real cached UEFA metric distributions for each upcoming fixture."""
import hashlib
import json
import random
from collections import Counter
try:
    from . import materialize_prepared_simulations as counts
except ImportError:
    import materialize_prepared_simulations as counts

CODES = {"champions_league": "CL", "europa_league": "EL", "conference_league": "CONF"}


def materialize(con, competition, version, key, home, away, kickoff, draws, runs, stamp):
    history = counts.load_uefa_team_history(CODES[competition], kickoff, {})
    con.execute("""CREATE TABLE IF NOT EXISTS prepared_match_metric_simulations(
        competition_id TEXT NOT NULL,snapshot_version TEXT NOT NULL,match_key TEXT NOT NULL,
        metric_key TEXT NOT NULL,simulation_runs INTEGER NOT NULL,simulation_model TEXT NOT NULL,
        expected_home_count REAL NOT NULL,expected_away_count REAL NOT NULL,
        history_home_sample INTEGER NOT NULL,history_away_sample INTEGER NOT NULL,history_league_sample INTEGER NOT NULL,
        home_histogram_json TEXT NOT NULL,away_histogram_json TEXT NOT NULL,total_histogram_json TEXT NOT NULL,
        period_outcomes_json TEXT,generated_at_ms INTEGER NOT NULL,
        PRIMARY KEY(competition_id,snapshot_version,match_key,metric_key))""")
    columns = {r[1] for r in con.execute("PRAGMA table_info(prepared_match_metric_simulations)")}
    if "period_outcomes_json" not in columns:
        con.execute("ALTER TABLE prepared_match_metric_simulations ADD COLUMN period_outcomes_json TEXT")
    con.execute("DELETE FROM prepared_match_metric_simulations WHERE competition_id=? AND snapshot_version=? AND match_key=?",
                (competition,version,key))
    if history is None:
        return 0
    seed = f"{competition}|{version}|{key}|{runs}|uefa-metrics-v1"
    def rng(metric):
        return random.Random(int(hashlib.sha256((seed+"|"+metric).encode()).hexdigest()[:16],16))
    simulated = {}
    home, away = counts.norm(home), counts.norm(away)
    full_home, full_away = [h for h,a in draws], [a for h,a in draws]
    for metric in counts.METRICS:
        if metric in {"goals","goals_1h","goals_2h"}:
            continue
        expected = history.expected(home,away,metric)
        if expected is None or min(expected[2:4]) < 3 or expected[4] < 20:
            continue
        size = history.dispersion_size(metric)
        maximum = {"shots":60,"sot":30,"corners":35,"cards":25,"yellow_cards":25}.get(metric)
        if maximum is None:
            maximum = counts.EXTRA_STAT_FIELDS[metric][3]
        generator = rng(metric)
        def sample(mean):
            cdf = [1.0] if mean == 0 else counts.distribution_cdf(mean,size,maximum)
            return counts.simulate_counts(generator,cdf,runs)
        h, a = sample(expected[0]), sample(expected[1])
        outcomes = {
            "homeWin":sum(x>y for x,y in zip(h,a))/runs,
            "draw":sum(x==y for x,y in zip(h,a))/runs,
            "awayWin":sum(x<y for x,y in zip(h,a))/runs,
        }
        simulated[metric] = (h,a,expected,outcomes)
    simulated.update(counts.simulate_goal_halves(history,home,away,full_home,full_away,rng("halves")))
    def histogram(values):
        return json.dumps([[n,count/runs] for n,count in sorted(Counter(values).items())],separators=(",",":"))
    for metric,(h,a,expected,outcomes) in simulated.items():
        con.execute("""INSERT OR REPLACE INTO prepared_match_metric_simulations(
            competition_id,snapshot_version,match_key,metric_key,simulation_runs,simulation_model,
            expected_home_count,expected_away_count,history_home_sample,history_away_sample,history_league_sample,
            home_histogram_json,away_histogram_json,total_histogram_json,period_outcomes_json,generated_at_ms)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (competition,version,key,metric,runs,"uefa-count-monte-carlo-v1",*expected,
             histogram(h),histogram(a),histogram([x+y for x,y in zip(h,a)]),json.dumps(outcomes),stamp))
    return len(simulated)
