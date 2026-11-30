# Reporting export v1

Internal only. Header `X-Service-Key`; fixed owner origins, no arbitrary user URL. Sources: `booking`, `payment`, `catalog`, `cinema`, `review`. Neither payload nor manifest exports contact details, review text, token, merchant key or ticket QR.

| Endpoint at each source | Response |
| --- | --- |
| `POST /internal/v1/reporting/snapshots` | `snapshot_id`, `source`, `generation` UUID, aware `as_of`, `count`, `sha256` |
| `GET /internal/v1/reporting/snapshots/{uuid}?after=-1&limit=250` | frozen `items`, monotonic ordinal `next_cursor`; limit 1–500 |
| `GET /internal/v1/reporting/state` | `generation`, pending dirty key count |

Manifest identifies a stable copy of materialized facts. Capture continues while pages are read. Full facts can overlap the snapshot; source entity revisions and retained tombstones determine the winner. The manifest timestamp alone is not proof of current-source freshness; only matching streamed checkpoints provide that proof.

`ReportFactChanged.v1` uses the platform envelope, producer `reporting-source:{source}`, aggregate ID `{source}:{kind}:{key}`, aggregate version equal to fact version. Data fields: `source`, `generation`, `kind` (lowercase/underscore, ≤30), `key` (≤100), positive `version`, aware `changed_at`, `deleted`, full `payload`. Tombstone uses empty payload and retained revision. Retry uses deterministic event UUID derived from generation/kind/key/revision.

`ReportCheckpoint.v1` producer is the same; aggregate ID `{source}:checkpoint`, monotonic checkpoint aggregate version. Data: `source`, `generation`, nonnegative `count`, 64-hex `sha256`, aware `as_of`. Canonical digest is SHA-256 of facts sorted lexicographically by `(kind,key)`, each serialized as sorted-key compact JSON plus newline, including deleted facts and versions. No max timestamp/ID cursor is supported.

Public routing key is `{event_type}.reporting-source:{source}`. Per-source topic permissions restrict producer identity. Durable `reporting.bootstrap.v1` binds both reporting event types for each of the five sources and receives `BookingConfirmed.v1`, `ReviewChanged.v1`, and `ReviewSentimentUpdated.v1` to keep those mandatory publications routable. The four payment saga event types route to their owning saga queues. Facts and checkpoints use the `reporting.facts.v1` inbox and ACK after local commit. Known public business events, including older saga copies already in the Reporting queue, are retried until all five snapshots are bootstrapped and then ACKed without inbox writes. Rejected messages dead-letter into `reporting.dead.v1` and fact replay retains the event ID with operator audit.

Projection accepts strictly newer entity versions, ignores older versions/identical duplicates, rejects same-version different content and source generation mismatch. Every applied change invalidates source verification until a full digest/count checkpoint agrees. Reporting API returns conservative `as_of`, `stale` and `watermarks`; default stale threshold is 60 seconds. During unavailable broker it serves the last projection with explicit staleness.

Booking facts may contain `film_title` from the immutable Booking film snapshot or its versioned sales configuration. JSON and CSV by-film revenue include both tickets and food for eligible paid bookings. The report prefers a Catalog title and falls back to the title from the eligible booking with the greatest ID among those with a title, or `Phim #<id>` when no title is available. Either fallback sets `stale` while keeping the sales totals and source watermarks available.
