# ADR 0006 — Identity owns signing keys and revocable PostgreSQL sessions

Status: accepted for M5 local migration, 02/11/2026. Refines [ADR 0002](0002-private-auth-and-service-template.md).

Move users/RBAC into a separate DB. Use the existing HS256 stack with a `kid` key ring, explicit issuer/audience, type and required timing/session claims; only Identity gets the new signing keys. Consumers continue to use authenticated, uncached introspection so account locking, logout and permission updates do not wait for access expiry. Private profile/context APIs replace user-table joins without sharing ORM models.

Store sessions and refresh digests in PostgreSQL alongside Identity rather than retaining Redis authentication dependencies. This gives one durable revocation authority and avoids migrating unversioned Redis keys or retaining legacy signing credentials. Legacy JWT/refresh sessions are invalidated at cutover, with controlled sign-in again; existing user IDs and bcrypt hashes are copied unchanged. Refresh returns only a new access token, preserving frontend compatibility and a fixed session deadline.

The target design's Redis auth cache and `UserAccessChanged` invalidation event are unnecessary for this uncached implementation. No cache consumer or invalidation event is claimed at M5. If a later latency decision adds caching, it must define bounded staleness/invalidation and introduce the producer/outbox/consumer contract before relying on cached access decisions. PostgreSQL is now the session store in the implemented structure.

Keep contact snapshots on bookings; remove legacy user FKs and reverse ORM links, including AI/Review archives. Source Identity tables get transactional DB write guards and an audited terminal ownership fence. Runtime callers cannot fall back to those archive tables once transferred. Identity access failure denies protected work; anonymous film/menu browsing and provider callbacks using existing booking snapshots are independent.

Key overlap/retirement, session expiry/logout and API details are in [Identity v1](../../contracts/internal/identity.v1.md). Production TLS/mTLS, distributed availability/load thresholds and hard-delete/purge workflows remain separate deliverables. No asymmetric JWT/public-key verification is introduced in this phase.

## Login rate limiting via dedicated `identity-redis` (Issue #82)

`POST /auth/login` enforces per-username and per-client-IP failure rate limits using a dedicated Redis container (`identity-redis`, separate from `ai-redis` to preserve service store boundaries). Redis holds expiring failure counters and in-flight reservations. One Lua script reserves capacity for both buckets before bcrypt, and a second settles the reservation after the outcome. A successful login clears username failures while preserving other in-flight reservations and IP failures. PostgreSQL `login_sessions` remains the sole durable authority for sessions, refresh digests and revocation. If `identity-redis` is unavailable, `/auth/login` and `/health/ready` fail closed with `503`, while read-only verification (`/auth/me`, `/internal/v1/auth/introspect`) remains unaffected.

## Trade-off analysis & measured latency of uncached introspection (Issue #82)

Every authenticated request in downstream services calls `POST /internal/v1/auth/introspect` over internal HTTP (`AuthClient.introspect`, timeout 5s, fail-closed `503`), which queries PostgreSQL `login_sessions`, `users` and `role_permissions` with no consumer-side cache.

### Comparison of options

| Approach | Revocation latency | Extra latency per request | SPOF / Failure behavior | Complexity |
| --- | --- | --- | --- | --- |
| **Uncached HTTP Introspect (current)** | **Immediate** (next request after commit) | ~11–18 ms (p50–p95 sequential) | `identity-service` + `identity-db` are SPOF for protected routes (fail-closed `503`); public catalog browsing & payment callbacks using booking snapshots stay independent | Lowest (no cache invalidation or key distribution) |
| **Short-TTL Redis cache + invalidation event** | Bounded staleness (TTL, e.g., 30–60s) or near-immediate with outbox/event | ~1–3 ms on cache hit | Protected routes still degrade on cache miss during Identity outage | Medium (needs `UserAccessChanged` outbox/consumer + bounded staleness contract) |
| **Stateless asymmetric JWT (RS256/ES256 + JWKS)** | Delayed until access token expiry (up to 15 min) unless paired with a revocation list | ~0.1–0.5 ms local verify | Downstream services survive Identity outage for unexpired tokens | Medium-High (asymmetric key rotation + revocation list for immediate lock/logout) |

### Measured latency (`docs/migration/introspect-latency.json`)

Measured via `python scripts/dev/benchmark_introspect.py --output docs/migration/introspect-latency.json` against real `uvicorn` `identity-service` (1 worker) backed by PostgreSQL 15 (`identity-db-test`, isolated schema, 5 role permissions, warm SQLAlchemy connection pool):

| Scenario | Requests | Min (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Mean (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Local HS256 JWT decode (baseline, no network/DB) | 200 | 0.051 | 0.093 | 0.259 | 0.605 | 0.121 |
| HTTP `POST /internal/v1/auth/introspect` (sequential, keep-alive) | 200 | 7.152 | 11.408 | 18.069 | 23.996 | 12.180 |
| HTTP `POST /internal/v1/auth/introspect` (concurrency=10, fresh client per call, 1 worker) | 60 | 49.120 | 131.562 | 199.841 | 209.328 | 133.069 |

### Decision & upgrade trigger

- **Keep uncached introspection** for the current system scope: ~11.4 ms median overhead (p95 ~18.1 ms) is acceptable relative to booking/payment response budgets while guaranteeing immediate revocation on logout, account lock, and RBAC updates.
- **Observed bottleneck under concurrency:** with a single `uvicorn` worker and synchronous DB queries, p95 climbs to ~200 ms at 10 concurrent callers (note the concurrent benchmark also opens a new HTTP client per request rather than sharing a persistent pool).
- **When to upgrade:** once sustained authenticated traffic pushes introspect p95 above 50 ms on production hardware or availability targets require surviving `identity-service` restarts without `503` on protected routes, (1) scale `identity-service` horizontally behind connection pooling, and (2) introduce either a short-TTL (30–60s) introspect cache with `UserAccessChanged` invalidation or RS256/JWKS verification paired with a Redis revocation set.
