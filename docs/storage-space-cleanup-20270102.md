# Production storage cleanup — 2027-01-02

Completed on production Data/main. No UAT Data branches remain.

## Verified changes

- Growth prevention was deployed to main: untouched leagues, unchanged reconciliation receipts and verified zero-goal receipts no longer churn unnecessarily. Real scores, provider freshness and standings continue to update.
- Deleted merged temporary branches `uat/storage-growth-20270102` and `uat/storage-releases-20261229`.
- Deleted the empty migration release/tag `statmaker-data-uat` and its obsolete storage validation workflow/pin.
- Deleted three obsolete Release packages totaling 138182504 bytes (131.78 MiB). Active and previous packages and the two-hour download grace remain protected.
- The quota ledger branch now contains only its state file. Its byte identity, counter and outstanding reservations were verified unchanged at cutover.
- Compacted 2,704 generated snapshot commits, retaining 21 source changes and the exact current production tree, including historical match results inside JSON datasets.
- Publication uses GitHub's metadata API and atomic `updateRefs` with expected old object IDs. Concurrent producer changes cause a fresh retry instead of being overwritten. No provider data blobs need to be downloaded/re-uploaded for ref publication.
- Daily production cleanup runs at 02:07 UTC. Release retention, artifact removal, absolute-size checks and growth forecasting remain enabled.

## Evidence

Successful cleanup: https://github.com/Velliouras/StatMaker-Data/actions/runs/53304667047

- 60 cleanup/publication/integrity regression tests passed on GitHub.
- The separate API budget/cadence regression and artifact-policy validation passed.
- Production pre-cleanup head: `82be52a26b2ac444e1b409eacc32eff6a4fa6cd0`.
- Retained full tree: `0703f04af22c65d21727937349b10c61f48666b8`.
- Cleanup checkpoint: `d777f01626e413331dd6b8fdf9a6e106ef7f0ddb`, with exactly that full tree.
- The next Live publisher commit `0065e532d7662fbb9246a0c366b4a4883b157a07` is a direct child of the cleanup checkpoint: regular production updates resumed without replaying the old history.
- Production App-Ready manifest and uploaded asset size/SHA-256 metadata verified successfully.
- Post-cleanup Storage Health run 53304711680 and Actions Storage Policy run 53304709994 succeeded.
- Current branches: main, api-football-budget, build/uefa-qualifier-feed-20260720. The UEFA helper is still consumed by production and must not be deleted.

## Space accounting and limits

GitHub still reported 1,061,227 KiB (1,036.35 MiB) immediately after the rewrite. Removing reachable old snapshot history is verified; physical reclamation of Git storage / a lower GitHub size metric is NOT yet verified. Do not claim that metric fell or close its alert merely because the cleanup job succeeded. Release asset deletion (131.78 MiB) is a separate verified storage deletion.

The old private Archive-20261229 repository was not deleted as part of this cleanup. It retains original source history and the only stored ODDS_API_IO_KEY, which has not been restored to the active repository. Do not treat it as proven redundant or erase that unique credential silently.

The Android repository and APK distribution were not changed. No app installation or Android pull is required for this Data maintenance.
