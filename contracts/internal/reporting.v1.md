# Reporting export v1

Internal only. Header `X-Service-Key`; fixed owner origins, no arbitrary user URL. Sources: `booking`, `payment`, `catalog`, `cinema`, `review`. Neither payload nor manifest exports contact details, review text, token, merchant key or ticket QR.

| Endpoint at each source | Response |
| --- | --- |
| `POST /internal/v1/reporting/snapshots` | `snapshot_id`, `source`, `generation` UUID, aware `as_of`, `count`, `sha256` |
| `GET /internal/v1/reporting/snapshots/{uuid}?after=-1&limit=250` | frozen `items` and monotonic ordinal `next_cursor`, limit 1–500. Returns 404 if the snapshot is missing or expired. |
| `GET /internal/v1/reporting/state` | `generation`, pending dirty key count |

The manifest identifies a stable copy of materialized facts. Capture continues while pages are read. Streamed facts can overlap the snapshot, and source entity revisions and retained tombstones determine the winner. If a snapshot expires during paging, request a new manifest and restart paging. A matching streamed checkpoint or heartbeat proves current-source freshness.

`ReportFactChanged.v1` uses the platform envelope, producer `reporting-source:{source}`, aggregate ID `{source}:{kind}:{key}`, aggregate version equal to fact version. Data fields: `source`, `generation`, `kind` (lowercase/underscore, ≤30), `key` (≤100), positive `version`, aware `changed_at`, `deleted`, full `payload`. Tombstone uses empty payload and retained revision. Retry uses deterministic event UUID derived from generation/kind/key/revision.

`ReportCheckpoint.v1` producer is the same; aggregate ID `{source}:checkpoint`, monotonic checkpoint aggregate version. Data: `source`, `generation`, nonnegative `count`, 64-hex `sha256`, aware `as_of`. Canonical digest is SHA-256 of facts sorted lexicographically by `(kind,key)`, each serialized as sorted-key compact JSON plus newline, including deleted facts and versions. No max timestamp/ID cursor is supported.

`ReportHeartbeat.v1` uses the same producer and data fields. Its aggregate ID is `{source}:heartbeat` and its aggregate version, `count`, and `sha256` come from the owner's latest full checkpoint. The owner publishes it directly with a fresh `as_of` after confirming capture is caught up. Heartbeats bypass the outbox and inbox and ACK after local commit.

The public routing key is `{event_type}.reporting-source:{source}`. Per-source topic permissions restrict producer identity and grant heartbeat publication to the dedicated Reporting owner accounts. Durable `reporting.bootstrap.v1` binds all three Reporting event types for each of the five sources and receives `BookingConfirmed.v1`, `ReviewChanged.v1`, and `ReviewSentimentUpdated.v1`. The four payment saga event types route to their owning saga queues. Facts and full checkpoints use the `reporting.facts.v1` inbox and ACK after local commit. Known public business events, including older saga copies already in the Reporting queue, are retried until all five snapshots are bootstrapped and then ACKed without inbox writes. Rejected messages dead-letter into `reporting.dead.v1` and fact replay retains the event ID with operator audit.

Projection accepts strictly newer entity versions, ignores older versions and identical duplicates, and rejects same-version conflicting facts and source generation mismatches. Applied changes and bootstrap invalidate the cached local count and digest and clear verification. A newer matching checkpoint or heartbeat restores verification. For an established source, a heartbeat can verify the current revision before its full checkpoint arrives. Full checkpoints advance by version, and heartbeats advance by `(version, as_of)` with a stable count and digest for the revision. The `checkpoint_at` watermark records the latest checkpoint or heartbeat considered. `verified_at` records its producer timestamp when the local digest and count agree. Reporting API returns `as_of`, `stale`, and `watermarks` with a default stale threshold of 60 seconds. During a broker outage it serves the last projection with explicit staleness.

Booking facts may contain `film_title` from the immutable Booking film snapshot or its versioned sales configuration. JSON and CSV by-film revenue include both tickets and food for eligible paid bookings. The report prefers a Catalog title and falls back to the title from the eligible booking with the greatest ID among those with a title, or `Phim #<id>` when no title is available. Either fallback sets `stale` while keeping the sales totals and source watermarks available.
