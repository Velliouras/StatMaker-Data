# StatMaker data assets - UAT

Internal storage validation record. This is not an application release or a
user-facing changelog. This change has no What's New entry or feature bubble.

Content-addressed App-Ready assets are verified by SHA-256 and exact byte size
before use. The UAT preview uses the existing production manifest endpoint;
its nested Release manifest is accepted only by the updated UAT client and
only while its source generation still matches the current legacy feed.

Production clients keep their existing transport. Production cutover requires
successful UAT testing and explicit approval. Current and previous Release
generations plus a two-hour download grace are retained after cutover.
