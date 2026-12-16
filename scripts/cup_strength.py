"""Cross-division cup strengths, using the existing league Elo/goal scale.

Training goals are neutralised against the opponent's pre-match rating. A strong
record against lower-division opposition therefore is not a top-flight scoring
rate. No named-team rules or output/rank caps are used.
"""
from __future__ import annotations
import collections
import math
from datetime import datetime, timezone
from materialize_prepared_simulations import ELO_GOAL_LOG_COEFF, match_elo_weight
from materialize_prepared_team_elo import RATING_SCALE, SEASON_RETENTION

MODEL_VERSION = 'cup-elo-opponent-adjusted-v2'
HOME_ADVANTAGE = 55.0
REFERENCE = 1500.0
DONE = {'FT', 'AET', 'PEN'}


def _time(row):
    value = datetime.fromisoformat(row['fixture']['date'].replace('Z', '+00:00'))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _score(row):
    if row['fixture']['status']['short'] not in DONE:
        return None
    score = row.get('score', {}).get('fulltime') or {}
    values = score.get('home'), score.get('away')
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in values):
        return None
    return values


def build_model(history, league_baselines=None, asof=None):
    baselines = dict(league_baselines or {})
    # Conservative prior for cup entrants outside the verified supplied divisions.
    fallback = min([REFERENCE - 100.0] + list(baselines.values())) if baselines else REFERENCE
    rows = {}
    for row in history:
        try:
            h, a = row['teams']['home']['id'], row['teams']['away']['id']
            date = _time(row)
            if not all(isinstance(t, int) and not isinstance(t, bool) and t > 0 for t in (h, a)) or h == a:
                continue
            key = row['fixture'].get('id') or (date.isoformat(), h, a)
            previous = rows.get(key)
            if previous is not None and (_score(previous) != _score(row) or previous['teams'] != row['teams']):
                raise ValueError('Conflicting cup training fixture identity')
            rows[key] = row
        except (KeyError, TypeError):
            continue
    ordered = sorted(rows.values(), key=_time)
    membership = {}
    for row in ordered:
        league = row.get('league') or {}
        baseline = baselines.get(league.get('id'))
        season = league.get('season')
        if baseline is None or not isinstance(season, int):
            continue
        for side in ('home', 'away'):
            key = row['teams'][side]['id'], season
            membership[key] = max(membership.get(key, baseline), baseline)
    training = [r for r in ordered if _score(r) is not None and (asof is None or _time(r) <= asof)]
    top = [_score(r) for r in training if baselines.get((r.get('league') or {}).get('id')) == REFERENCE]
    mean = (sum(sum(s) for s in top) + 16 * 1.25) / (2 * len(top) + 16)
    ratings, samples, last_season = {}, collections.Counter(), {}
    gf, ga = collections.defaultdict(list), collections.defaultdict(list)

    def factor(diff):
        return math.exp(max(-.85, min(.85, ELO_GOAL_LOG_COEFF * diff / RATING_SCALE)))

    for row in training:
        h, a = row['teams']['home']['id'], row['teams']['away']['id']
        season = (row.get('league') or {}).get('season', _time(row).year)
        for team in (h, a):
            baseline = membership.get((team, season), fallback)
            if team not in ratings:
                ratings[team] = baseline
            elif season > last_season[team]:
                ratings[team] = SEASON_RETENTION * ratings[team] + (1-SEASON_RETENTION) * baseline
            last_season[team] = max(season, last_season.get(team, season))
        rh, ra = ratings[h], ratings[a]
        x, y = _score(row)
        # Put observed attack/defence on a neutral, 1500-opponent scale.
        gf[h].append(x * factor(ra - REFERENCE - HOME_ADVANTAGE))
        gf[a].append(y * factor(rh - REFERENCE + HOME_ADVANTAGE))
        ga[h].append(y * factor(REFERENCE - ra + HOME_ADVANTAGE))
        ga[a].append(x * factor(REFERENCE - rh - HOME_ADVANTAGE))
        expected = 1 / (1 + 10 ** ((ra-rh-HOME_ADVANTAGE) / RATING_SCALE))
        actual = 1.0 if x > y else 0.0 if x < y else .5
        change = 24 * (actual-expected)
        ratings[h] += change
        ratings[a] -= change
        samples[h] += 1
        samples[a] += 1

    latest_membership = {}
    for (team, season), baseline in membership.items():
        if season >= latest_membership.get(team, (-1, fallback))[0]:
            latest_membership[team] = season, baseline
    for team, (_, baseline) in latest_membership.items():
        ratings.setdefault(team, baseline)

    def rate(values):
        recent = values[-15:]
        return (sum(recent) + 8 * mean) / (len(recent) + 8)

    def means(h, a, neutral=False):
        advantage = 0.0 if neutral else HOME_ADVANTAGE
        form_h = math.sqrt(rate(gf[h]) * rate(ga[a])) * factor(advantage)
        form_a = math.sqrt(rate(gf[a]) * rate(ga[h])) / factor(advantage)
        shift = factor(ratings.get(h, fallback) + advantage - ratings.get(a, fallback))
        elo_h, elo_a = mean * shift, mean / shift
        weight = match_elo_weight(samples[h], samples[a])
        home = math.exp((1-weight)*math.log(max(.05, form_h)) + weight*math.log(elo_h))
        away = math.exp((1-weight)*math.log(max(.05, form_a)) + weight*math.log(elo_a))
        return max(.15, min(4.5, home)), max(.15, min(4.5, away))

    means.model_info = dict(version=MODEL_VERSION, trainingFixtures=len(training),
                            leagueBaselines=baselines, opponentAdjusted=True, neutralGoalMean=mean)
    return means, ratings, samples
