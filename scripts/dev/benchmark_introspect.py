"""Measure real HTTP /internal/v1/auth/introspect latency vs local HS256 JWT decode.

Usage (inside Docker test network with identity-db-test + identity-redis-test):
    python scripts/dev/benchmark_introspect.py --output docs/migration/introspect-latency.json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import statistics
import threading
import time
from uuid import uuid4

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
import uvicorn

from cinema_platform.auth import hash_service_key
from identity_service import tokens
from identity_service.config import Settings
from identity_service.main import create_app
from identity_service.models import Base, Permission, Role, RolePermission, User


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, int(round((pct / 100.0) * (len(sorted_values) - 1)))))
    return round(sorted_values[idx], 3)


def summarize(samples_ms: list[float]) -> dict[str, float | int]:
    ordered = sorted(samples_ms)
    return {
        "requests": len(ordered),
        "min_ms": round(ordered[0], 3),
        "p50_ms": percentile(ordered, 50),
        "p95_ms": percentile(ordered, 95),
        "p99_ms": percentile(ordered, 99),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.mean(ordered), 3),
    }


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def measure(db_url: str, redis_url: str, *, warmup: int, sequential: int, concurrent: int, workers: int) -> dict:
    root = create_engine(db_url)
    schema = f"bench_introspect_{uuid4().hex[:12]}"
    with root.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(root.url.update_query_dict({"options": f"-csearch_path={schema}"}), pool_pre_ping=True)

    service_key = "benchmark-booking-service-key-32-characters-only"
    settings = Settings(
        database_url=engine.url.render_as_string(hide_password=False),
        redis_url=redis_url,
        writes_enabled=True,
        current_kid="bench-key",
        signing_keys={"bench-key": "benchmark-signing-key-at-least-32-bytes-long"},
        caller_key_hashes={"booking": hash_service_key(service_key)},
        refresh_cookie_secure=False,
        refresh_cookie_path="/",
    )

    server = None
    thread = None
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add(Role(id=2, code="ADMIN", name="Admin"))
            codes = ["users.manage", "roles.manage", "films.manage", "rooms.manage", "reports.view"]
            db.add_all([Permission(id=i, code=c, name=c) for i, c in enumerate(codes, 1)])
            db.flush()
            db.add_all([RolePermission(role_id=2, permission_id=i) for i in range(1, len(codes) + 1)])
            user = User(
                username="bench_admin",
                email="bench@example.com",
                full_name="Bench Admin",
                role_id=2,
                password=tokens.passwords.hash("Benchmark-password-123"),
            )
            db.add(user)
            db.flush()
            access_token, _, _ = tokens.login(db, settings, user)
            db.commit()

        port = free_port()
        app = create_app(settings, engine=engine)
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        origin = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{origin}/health/ready", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Benchmark identity-service did not become ready")

        # Baseline: local HS256 JWT decode without network or DB lookup.
        for _ in range(warmup):
            tokens.decode(settings, access_token, "access")
        local_samples = []
        for _ in range(sequential):
            t0 = time.perf_counter()
            tokens.decode(settings, access_token, "access")
            local_samples.append((time.perf_counter() - t0) * 1000)

        headers = {"X-Service-Key": service_key}
        payload = {"token": access_token}

        with httpx.Client(base_url=origin, timeout=5) as client:
            for _ in range(warmup):
                r = client.post("/internal/v1/auth/introspect", headers=headers, json=payload)
                assert r.status_code == 200
            seq_samples = []
            for _ in range(sequential):
                t0 = time.perf_counter()
                r = client.post("/internal/v1/auth/introspect", headers=headers, json=payload)
                seq_samples.append((time.perf_counter() - t0) * 1000)
                assert r.status_code == 200

        def one_call(_):
            with httpx.Client(base_url=origin, timeout=5) as c:
                t0 = time.perf_counter()
                r = c.post("/internal/v1/auth/introspect", headers=headers, json=payload)
                elapsed = (time.perf_counter() - t0) * 1000
                assert r.status_code == 200
                return elapsed

        with ThreadPoolExecutor(max_workers=workers) as pool:
            conc_samples = list(pool.map(one_call, range(concurrent)))

        return {
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "scope": "Real HTTP POST /internal/v1/auth/introspect to uvicorn identity-service backed by PostgreSQL 15 (isolated schema, 5 role_permissions, warm connection pool).",
            "local_jwt_decode_baseline": summarize(local_samples),
            "http_introspect_sequential": summarize(seq_samples),
            "http_introspect_concurrent": {**summarize(conc_samples), "concurrency": workers},
        }
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5)
        engine.dispose()
        with root.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        root.dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-url", default=os.environ.get("IDENTITY_DATABASE_URL", ""))
    parser.add_argument("--redis-url", default=os.environ.get("IDENTITY_REDIS_URL", ""))
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--sequential", type=int, default=200)
    parser.add_argument("--concurrent", type=int, default=60)
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    if not args.db_url:
        raise SystemExit("Set --db-url or IDENTITY_DATABASE_URL")
    result = measure(
        args.db_url,
        args.redis_url,
        warmup=args.warmup,
        sequential=args.sequential,
        concurrent=args.concurrent,
        workers=args.workers,
    )
    rendered = json.dumps(result, indent=2)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
