# Match Simulation goal-model correction

The previous domestic model compressed attack and defence toward separate home/away league averages. It could favour Atromitos over AEK even with stronger AEK ratings. The new Data-only producer fits regularized attack and defensive vulnerability jointly across opponents, retains every pre-fixture observation with a 120-day half-life, and uses xG when available. Missing xG stays missing; Elo is available for the missing-xG and insufficient-history fallback. Bookmaker prices are never model inputs.

The attack/defence xG weight (0.65) and regularization precision (5.0) were selected on 374 chronological calibration games across Greece, England, Germany, Italy, Spain and France. A separate final chronological period contained 186 test games. Aggregate log loss improved from 1.05954 to 1.01383, and multiclass Brier score from 0.63920 to 0.60775. Greece, England and Spain improved; Germany, Italy and France did not improve on this small held-out set. This is limited validation, not evidence of betting profitability.

The Atromitos–AEK cached-data reproduction gives expected goals 0.92193–1.82148, with analytical probabilities approximately 18.73% / 22.72% / 58.55%. Actual published rows use 50,000 simulated games and may differ slightly. These probabilities were not fitted to the quoted bookmaker prices.

## Production integration

- Both the full materializer and existing non-season hot publisher invoke the offline correction. No new workflow is needed.
- Goal-related explorer evidence and half distributions use the same full-time draws as the 1X2 summary.
- The installed APK's existing serialized contract stays compatible; the actual model version and fingerprints are recorded in the bundle manifest.
- Fingerprints prevent repeated work, and re-materialized legacy rows invalidate the cached result.
- A content digest protects betting evidence, factual tables, season simulations, UEFA and non-goal metrics. Source competition/season identity and SQLite integrity are checked before commit.
- The change adds zero API-Football requests. It is activated when the existing automatic producer publishes its next App-Ready generation. No manually dispatched Action accompanies the code change.

Reproduce the backtest with cached API-Football fixture files named `G1.json`, `E0.json`, `D1.json`, `I1.json`, `SP1.json`, `F1.json`:

```sh
python scripts/backtest_match_goal_model.py --cache-directory CACHE_DIRECTORY --output reports/match_goal_model_validation.json
```

The JSON report records per-league errors and source-file SHA-256 values.
