# PR 129 review fixes

Goal: fix the five confirmed review regressions on the existing PR branch.

Design: retain four Booking business tables. Run Alembic directly from the initializer; use a separately supplied Booking/operator credential for legacy-source migration checks; persist a canonical captured amount/currency fingerprint in the existing inbox, including migrated receipts; hide started shows in both tool adapters; query distinct future film IDs in Cinema without seat snapshots.

- Add and run failing regression tests for each behavior.
- Implement minimal fixes and document migration credential and result metadata.
- Run the isolated PostgreSQL/Redis/RabbitMQ service regression suite.
- Commit the fixes on the PR branch; report validation and remaining limits.

Ruling: preserve published result envelopes exactly. Store amount/currency fingerprints in existing inbox records keyed by payment ID; Booking has no inbox retention job and offline copy includes the inbox.

Validation: the regression tests reproduced the original defects before changes.
The full isolated service regression command passed: 806 tests, 6 subtests,
0 failures, 0 skipped (510.60 seconds). The 10,201-showtime candidate test passed
with non-overlapping schedules. Existing result envelopes are preserved during
migration. No production migration, GitHub posting, push or merge was performed.
