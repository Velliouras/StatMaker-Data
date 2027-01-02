# Storage growth follow-up — 2027-01-02

Status: prevention fixes deployed to Data/main by the commit containing this revision. Existing-history cleanup is a separate operation. No Android release or app-facing release notes.

## Observed production state

- GitHub repository metadata: 1,061,227 KiB (1,036.35 MiB); migration baseline 886,041 KiB (865.27 MiB). Increase: 171.08 MiB over approximately four days.
- The 1 GiB warning in issue #2 is an internal early warning. The 2 GiB critical threshold is our safety ceiling, not a reported GitHub account quota.
- Current Actions artifacts: zero.
- App-Ready transport policy remains `releases`. No new App-Ready ZIP history was introduced in the inspected main range. The three original compatibility ZIPs remain pinned.
- Audit main snapshot: `ff4dcdd2042b10dde025948c93e22ae2b47c47c8`. Changes prepared against main `66bf8ffc6720c7bf72d75daa27f9dc3d2ec32acd`; no overlapping source changes were present.

## Measured incremental history

The audit enumerated main changes after `9bf9a744629478c98ecd777428c0da5a5ef070cf` and budget-ledger changes after `3f6f433f58f5aa96fa700b0fdc95e63c6b71f8fd`. Only newly introduced blobs were downloaded; the old 100 GiB archive was not cloned.

Main contained 2,577 commits in that range, including 1,417 Live snapshots and 362 Priority updates. The separate quota ledger contained 3,402 commits. There were 35,540 distinct introduced blobs across these ranges.

Approximate compressed object sizes in the incremental audit pack:

| Path group | MiB |
| --- | ---: |
| Priority league snapshots | 66.96 |
| Player statistics, including raw stores and compressed assets | 44.18 |
| Domestic enriched statistics | 19.29 |
| Cup datasets | 12.88 |
| Schedule scorers | 4.35 |
| Monitoring including the quota ledger | 0.36 |

These are local packed-object attribution measurements, not GitHub billing or an exact accounting of GitHub's repository metric. Delta bases, other refs and server packing can change the representation. Frequent quota commits are not the dominant byte source in this measurement.

## Corrections

1. Keep a league file byte-identical when another league refreshes. Successful league-specific freshness receipts, new results, changed standings and season metadata still publish normally.
2. Keep reconciliation timestamps when the resulting table, source and report are unchanged. Reconciliation still runs and reacts to newly completed matches.
3. Keep verified zero-goal event receipts until the score or status changes. Previously, completed 0–0 matches acquired new timestamps repeatedly, including old matches. No provider request is removed from a needed score transition.
4. Add growth warnings alongside absolute-size checks: 32 MiB/day or a projection within 30 days of the configured ceiling; critical when the projection is within seven days. The rate uses observations at least a day apart and is explicitly a projection.
5. Keep at most 57 six-hour observations over 14 days in the existing bot-owned size issue. Measurements do not generate commits or Actions artifacts. Same-level updates do not add notification comments. Closed size alerts retain measurements for subsequent growth checks.

## Validation and limits

87 offline regression tests passed: storage alerts/guard, Priority updates and reconciliation, historical match details, and Live cadence. The artifact policy check and whitespace check passed. The same regression suite passed on GitHub (run 53301863759) before deployment, without provider requests or an Android build. Data production uses main; the temporary validation branch is no longer needed.

This change does not reclaim existing Git objects, rewrite history, remove valid past results, alter Live cadence, or migrate player asset URLs. Player statistics include useful newly collected data and compressed snapshot history; their long-term growth still needs monitoring. Existing Android clients restrict player URLs to the raw GitHub asset directory, so relocating those assets requires a coordinated compatibility change, not a silent server-only switch.

Do not raise the warning threshold, close the incident to hide growth, or delete the archive as a substitute for controlling new history. Verify production growth after deployment before declaring the storage problem resolved.
