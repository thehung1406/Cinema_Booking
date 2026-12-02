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

- [ ] Migration 010_consolidate_booking_tables.py from booking_009. Test pending/confirmed/cancelled/expired, issued/used tickets, food and confirmed/rejected receipts. Test corrupt history and transaction rollback.
- [ ] Add bookings film_id, theater_id, theater_name, room_name, show_date, start_time, checkout_digest VARCHAR(64), idempotency_key VARCHAR(128), request_hash VARCHAR(64), accepted_payment_id INTEGER; tickets seat_name VARCHAR(10), seat_type VARCHAR(30).
- [ ] Backfill from each order's historical sales snapshot; copy original digest/key/hash; confirmed receipt determines accepted payment. Unique (user_id,idempotency_key), unique non-null accepted_payment_id.
- [ ] Replay from Booking with original creation statuses; retain fallback hold key. History/checkouts/events read stored Booking/Ticket facts only.
- [ ] Saga uses row locks, immutable accepted_payment_id and deterministic PaymentBookingResult.v1 outbox records; synthesize missing historical receipt results as PUBLISHED without dispatch.
- [ ] Validate complete mapping before dropping payments, payment_ownership, checkout_snapshots, booking_payment_receipts, booking_idempotency, booking_sales_configurations and dependent triggers/FKs. Remove Booking/SeatStatus sales_version.
- [ ] Preserve snapshot immutability, ticket deletion/status guards, booked-seat protection, payment uniqueness and permanent immutable result-event payloads. Run focused tests GREEN and commit.

### Task 3: Remove publication protocol

- [ ] Test both hold/mutation interleavings, Redis outages and existing #117 deadline cases.
- [ ] Booking availability/hold/create/discovery use Task 1. Redis stores configuration digest instead of sales_version.
- [ ] Hold: read → Lua → re-read → PG booked check. Reject changed/closed/unavailable configuration and release only newly added seats with matching owner/deadline.
- [ ] Never perform remote reads while owning Booking write locks. Booking GET sales/{id}/state reads only PG/Redis, scanning that show's hold prefix.
- [ ] Cinema mutation: room lock → Booking state → validate → one local transaction. Conflict 409, dependency failure 503.
- [ ] cinema_009 removes sales_version/control_epoch/sales_acknowledged, safely closes unfinished states. Remove internal close/import/open; public publish aliases open. UI shows only open/close.
- [ ] Payment fulfillment uses stored order and matching Redis owner/deadline, never current Cinema price. Run tests GREEN and commit.

### Task 4: Reporting

- [ ] Cinema migration replaces reporting_export with current config facts keyed by showtime_id plus existing required show facts; include filters and active_seat_ids. Dirty affected shows on theater/room/seat/type/show edits.
- [ ] Booking exports immutable filter facts and accepted payment directly. Tombstone old config keys and refresh booking facts.
- [ ] Reporting capacity comes from Cinema, revenue from Booking snapshot fields with existing paid amount/version checks.
- [ ] reporting_084 replaces old source='booking' config indexes with Cinema indexes and replaces version-join index with Booking filter indexes.
- [ ] Test price changes, duplicate payments, inactive seats, legacy facts, index migration and source capture; run GREEN and commit.

### Task 5: AI and read callers

- [ ] AI reads shows/prices from Cinema, seat availability and writes from Booking. Remove sales_version from validated cards.
- [ ] Booking discovery combines paginated Cinema snapshots with live Booking seats; apply budget/party constraints before result pagination and avoid refetching each configuration.
- [ ] Verified purchase uses Booking film_id and paid/confirmed status. Preserve action links/tool limits.
- [ ] Test changes, closures, full shows, outages, options and AI lookup/chat; run GREEN and commit.

### Task 6: Cleanup and acceptance

- [ ] Move required release/cancel helpers before removing legacy payment router/module/models.
- [ ] Offline import writes final schema and preserves checksums/refusal to overwrite; Payment importer no longer calls removed ownership endpoint.
- [ ] Add BOOKING_CINEMA_ORIGIN and Booking caller authorization at Cinema; remove obsolete Booking VNPay/ownership settings. Update Compose, fixtures, manifests and contracts.
- [ ] Old names only in historical migrations/offline input adapters. Replay event v1 may ignore only the known historical sales_version field; reject all other unknown fields.
- [ ] Update operational/architecture docs; run full service-tests on actual isolated PG/Redis, web npm test/lint/build, smoke booking/payment/history/AI/reports/CSV and schema inventory. Commit only verified changes.

## Cutover

Backup related DBs and verify Payment transfer; stop new holds/orders/Cinema mutations; drain holds/pending orders/events; stop writers/report-source; migrate Booking, Cinema, Reporting; start new versions; wait for reporting convergence; smoke-test and reopen writes. Failed uncommitted migration rolls back transactionally; recovery after committed drops requires coordinated backup restore, not fabricated downgrade.
