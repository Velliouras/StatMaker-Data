# Player statistics

`scripts/refresh_player_stats.py` is the only player-data provider client. Android
downloads `data/statmaker/players/index.json` and one checksummed compressed
competition/season snapshot at a time. There are no provider keys or provider
requests on phones, and these files do not replace the existing App-Ready feed.

The collector runs at minute 43 every six hours. It shares the enforced background
API guard with other data jobs: background cap 4,500/day, overall cap 6,000/day,
with a 1,500-call priority reserve inside the configured provider allowance.
Its additional bounds are 1,200 requests/run, 1,800/day during initial imports,
800/day after initial season snapshots finish, and 24 minutes/run. Maintenance
runs use at most 200 requests, leaving room for all four scheduled daily runs.
Season pagination gets at most 60% of the remaining run/day allowance, reserving
capacity for match updates and backfill even as the day cap approaches. Collection
resumes at saved pages and missing fixtures. A shared guard stop is publishable,
not an uncaught job failure. The runner has 35 minutes to allow safe publication.

Season snapshots become eligible for refresh after 36 hours, league coverage after 24 hours, and
finished-fixture lists after 12 hours. Fixtures are backfilled newest first and
round-robin across covered competitions. Corrections for collected fixtures in
the last two days are checked after six hours. Full historical match coverage
is gradual, within these bounds. Eligible season refreshes are processed oldest
first after bootstrap; the 36-hour age is not a guaranteed refresh deadline when
the shared or player budget is exhausted. Each published index includes actual collection
counts and completion flags. Provider-declared unsupported leagues are explicit.

Season players are paginated 20/page and restricted to the exact league/season.
Player IDs are stable; transfer team blocks stay separate. Fixture IDs, both
teams and unique player/team identities are validated. Bulk fixtures are probed
per competition, with a retry after seven days; unsupported bulk player responses
fall back to `/fixtures/players` for that competition, preserving bulk efficiency
elsewhere. The initial real run published without errors and stopped
at its 1,200-request budget. Partial imports never replace a complete season
snapshot. Invalid provider pagination is retried rather than certified complete.

Missing values stay null, zero stays zero. Field positions come from the schema's
`fields` array. Provider season pass accuracy is a percentage; fixture accuracy
is an accurate-pass count and is converted using that fixture's total passes.
Android sums only fully known counts, weights combined ratings by minutes and
season pass percentages by passes, and uses exact accurate/total passes for
fixture samples when available. Ratings and percentages are never divided by 90.
Last 5/10 means the last collected positive-minute appearances, not team fixtures
or unused substitutions. UEFA season totals include qualifying rounds; the
league-phase filter uses the collected fixtures' round labels.

Run checks with `python -m unittest discover -s tests -p test_player_stats.py`.
No provider key is needed for tests. The workflow publishes only the player
directory and its report, rebasing publication on the latest data branch head
and retrying push races. Published commits skip CI to prevent recursive jobs.
