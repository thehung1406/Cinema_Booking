# Issue #118 — Four Booking Tables Implementation Plan

> For agentic workers: use superpowers:executing-plans. Execute sequentially, test RED → GREEN, and commit each task independently. The user approved the complete plan in the chat; this file records its implementation contracts and acceptance gates.

**Goal:** Booking owns only bookings, tickets, booking_food_items and seat_status as business tables; retain messaging/reporting infrastructure and complete historical facts.

**Architecture:** Cinema serves current sales configuration over internal HTTP. Booking owns immutable order and ticket snapshots, checkout digests and accepted payment IDs. Historical reads and payment fulfillment never depend on Cinema availability.

**Tech stack:** FastAPI, SQLModel/SQLAlchemy, PostgreSQL/Alembic, Redis Lua, RabbitMQ, React/Vite.

**Spec:** https://github.com/thehung1406/Cinema_Booking/issues/118

## Global constraints

- Base: origin/main f193b05, after #114, #115, #116, #117 and #119. Preserve all original D:/Cinema_Booking edits.
- One coordinated maintenance-window cutover; no mixed old/new deployments or dual writes.
- Add booking_010, cinema_009, reporting_084. Never rewrite released migrations.
- Keep Reporting running; its removal belongs to #120.
- No new dependency, auxiliary business table or distributed-lock framework.
- Preserve public booking/history/ticket/payment contracts except obsolete sales-control fields.

## Review focus

1. Cinema mutations racing Redis holds must never return a successful stale hold.
2. Cinema outages must not break historical reads, stored checkouts or payment fulfillment.
3. Idempotent retries after confirmation/expiry return the original creation response.
4. Duplicate, second and late payments never issue duplicate tickets or take another owner's hold.
5. Legacy reporting projections must not double-count capacity or revenue.

## Tasks

### Task 1: Cinema live reads

- [x] Add test_sales_read.py: authoritative snapshot, caller authorization, closed/deleted shows, filters/pagination and room-lock concurrency; observe RED before implementation.
- [x] GET /internal/v1/sales/{showtime_id} returns SalesRead (existing snapshot facts minus sales_version, plus is_open).
- [x] GET /internal/v1/sales supports film_id, theater_id, show_date, evening, start_after/start_before, offset/limit; order by date/time/ID and return items/has_more/next_offset.
- [x] Only booking/ai callers; prices decimal strings. SHA256 canonical digest sorts seats, normalizes prices to two decimals and excludes is_open.
- [x] Take a shared lock in existing Cinema room namespace. Never call Booking from these reads. Bound lock waiting and reject a concurrent room move.
- [x] Run Cinema tests GREEN; commit feat(cinema): expose live sales configuration reads.

### Task 2: Consolidate Booking

- [x] Migration 010_consolidate_booking_tables.py from booking_009. Test pending/confirmed/cancelled/expired, issued/used tickets, food and confirmed/rejected receipts. Test corrupt history and transaction rollback.
- [x] Add bookings film_id, theater_id, theater_name, room_name, show_date, start_time, checkout_digest VARCHAR(64), idempotency_key VARCHAR(128), request_hash VARCHAR(64), accepted_payment_id INTEGER; tickets seat_name VARCHAR(10), seat_type VARCHAR(30).
- [x] Backfill from each order's historical sales snapshot; copy original digest/key/hash; confirmed receipt determines accepted payment. Unique (user_id,idempotency_key), unique non-null accepted_payment_id.
- [x] Replay from Booking with original creation statuses; retain fallback hold key. History/checkouts/events read stored Booking/Ticket facts only.
- [x] Saga uses row locks, immutable accepted_payment_id and deterministic PaymentBookingResult.v1 outbox records; synthesize missing historical receipt results as PUBLISHED without dispatch.
- [x] Validate complete mapping before dropping payments, payment_ownership, checkout_snapshots, booking_payment_receipts, booking_idempotency, booking_sales_configurations and dependent triggers/FKs. Remove Booking/SeatStatus sales_version.
- [x] Preserve snapshot immutability, ticket deletion/status guards, booked-seat protection, payment uniqueness and permanent immutable result-event payloads. Run focused tests GREEN and commit.

### Task 3: Remove publication protocol

- [x] Test both hold/mutation interleavings, Redis outages and existing #117 deadline cases.
- [x] Booking availability/hold/create/discovery use Task 1. Redis stores configuration digest instead of sales_version.
- [x] Hold: read → Lua → re-read → PG booked check. Reject changed/closed/unavailable configuration and release only newly added seats with matching owner/deadline.
- [x] Never perform remote reads while owning Booking write locks. Booking GET sales/{id}/state reads only PG/Redis, scanning that show's hold prefix.
- [x] Cinema mutation: room lock → Booking state → validate → one local transaction. Conflict 409, dependency failure 503.
- [x] cinema_009 removes sales_version/control_epoch/sales_acknowledged, safely closes unfinished states. Remove internal close/import/open; public publish aliases open. UI shows only open/close.
- [x] Payment fulfillment uses stored order and matching Redis owner/deadline, never current Cinema price. Run tests GREEN and commit.

### Task 4: Reporting

- [x] Cinema migration replaces reporting_export with current config facts keyed by showtime_id plus existing required show facts; include filters and active_seat_ids. Dirty affected shows on theater/room/seat/type/show edits.
- [x] Booking exports immutable filter facts and accepted payment directly. Tombstone old config keys and refresh booking facts.
- [x] Reporting capacity comes from Cinema, revenue from Booking snapshot fields with existing paid amount/version checks.
- [x] reporting_084 replaces old source='booking' config indexes with Cinema indexes and replaces version-join index with Booking filter indexes.
- [x] Test price changes, duplicate payments, inactive seats, legacy facts, index migration and source capture; run GREEN and commit.

### Task 5: AI and read callers

- [x] AI reads shows/prices from Cinema, seat availability and writes from Booking. Remove sales_version from validated cards.
- [x] Booking discovery combines paginated Cinema snapshots with live Booking seats; apply budget/party constraints before result pagination and avoid refetching each configuration.
- [x] Verified purchase uses Booking film_id and paid/confirmed status. Preserve action links/tool limits.
- [x] Test changes, closures, full shows, outages, options and AI lookup/chat; run GREEN and commit.

### Task 6: Cleanup and acceptance

- [x] Move required release/cancel helpers before removing legacy payment router/module/models.
- [x] Offline import writes final schema and preserves checksums/refusal to overwrite; Payment importer no longer calls removed ownership endpoint.
- [x] Add BOOKING_CINEMA_ORIGIN and Booking caller authorization at Cinema; remove obsolete Booking VNPay/ownership settings. Update Compose, fixtures, manifests and contracts.
- [x] Old names only in historical migrations/offline input adapters. Replay event v1 may ignore only the known historical sales_version field; reject all other unknown fields.
- [x] Update operational/architecture docs; run full service-tests on actual isolated PG/Redis, web npm test/lint/build, smoke booking/payment/history/AI/reports/CSV and schema inventory. Commit only verified changes.

## Cutover

Backup related DBs and verify Payment transfer; stop new holds/orders/Cinema mutations; drain holds/pending orders/events; stop writers/report-source; migrate Booking, Cinema, Reporting; start new versions; wait for reporting convergence; smoke-test and reopen writes. Failed uncommitted migration rolls back transactionally; recovery after committed drops requires coordinated backup restore, not fabricated downgrade.


## Implementation decisions

- Task 1 retained the old SalesSnapshot shape temporarily while introducing SalesRead through a shared validation base. It is now confined to offline historical fixture input. Cost if wrong: old fixture/import validation requires correction; no live publication protocol remains.
- Cinema list reads release the room lock after each snapshot, preventing lock-order inversion with multi-room edits. Page-wide consistency is not promised; snapshots are individually consistent and filters are rechecked. Concurrent changes may move items between pages.
- Task 2 included Booking live reads/digest holds and options/facts rewiring from Tasks 3/5 because the four-table runtime cannot use the deleted local configuration. Intermediate commits must be deployed together.
- New checkout digests cover immutable pre-insert facts without the generated booking ID. Payment checks booking ID/version separately, and historical digests remain unchanged. Cost if wrong: future payment changes must retain those independent identity checks.
- Canonical SalesRead lives in the existing cinema-platform package and is re-exported by service boundaries. This avoids three divergent validators and adds no dependency; changes to the contract require coordinated participant versions.
- Offline Booking copy requires an isolated source backup upgraded through booking_010. This reuses the validated migration rather than maintaining a second legacy conversion. Old direct M8 copy workflows must upgrade their backup first.
- The single fresh whole-branch review ran alongside the slow final image build, including all uncommitted Task 6 code. Completion remains gated by the final full suite; subsequent fixes have regression coverage instead of another reviewer pass.
- The unused private Booking report facade was retired. No runtime caller remained; public Reporting is authoritative for historical capacity/revenue. Untracked private consumers must switch to Reporting and otherwise receive 404.
- Valid legacy NULL expires_at values become their verified checkout deadline (original booking_date + ten minutes). New NULL deadlines are forbidden. The effective deadline is unchanged; raw-row comparisons must account for the normalized timestamp.

The fresh review found one critical hold/capture race and five important issues.
All enter the same fix pass: post-read Booking lock and Redis revalidation;
receipt/outbox identity checks; private report retirement; destination sequence
high-water; Cinema list filter revalidation; historical NULL deadline normalization.
No minor findings or declined judgments were reported. All six findings were fixed in one pass; the focused regression suite passed 50/50 and the final full suite passed 799/799 with zero skips.


## Verification — 2026-12-02

- Latest origin/main re-fetched and confirmed at f193b05; original working tree was not edited.
- Fresh dedicated test stack; PostgreSQL, Redis, RabbitMQ and Mailpit actually exercised. Final command: `docker compose -p cinema-issue118-tests -f infra/compose/compose.migration-tests.yml run --build --rm service-tests` → **799 passed, 6 subtests passed, zero failures/errors/skips**, 368.65 seconds. Installed packages from the final image were used, with no source PYTHONPATH overrides.
- `npm --prefix apps/web test` → **35 passed, zero skipped**; `npm --prefix apps/web run lint` and `npm --prefix apps/web run build` passed. Headless Chrome admin, AI, food and payment flows passed, including retry after lost create response with fixed hold deadline/key.
- PostgreSQL inventory at booking_010: bookings, tickets, booking_food_items, seat_status only, alongside Alembic/messaging/reporting. Runtime trigger/view checks contain no removed tables. expires_at is NOT NULL after verified legacy deadline normalization.
- Fresh whole-branch review completed; all critical/important findings fixed and covered by regression tests. No deferred minor findings.
- No production migrations or application cutover performed. Keep this branch/worktree for review; release all service changes together through the maintenance-window runbook.
