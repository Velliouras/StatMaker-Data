# StatMaker data assets

Internal storage validation record. This is data infrastructure, not an app
feature announcement or public changelog.

App-Ready packages use content-addressed Release assets verified by SHA-256
and exact byte size. The updated production client supports this transport.
The legacy flat manifest and its pinned Git ZIPs stay available for older
installations. New updates are delivered through the nested active manifest.

Only the current and previous Release generations are retained, with a
two-hour grace for downloads. Unrelated assets are excluded from cleanup.
