import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import Mock

from sqlalchemy import insert, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from catalog_service import main, quote_cleanup
from catalog_service.models import FoodQuote, utcnow


def add_quotes(engine, expiries):
    with Session(engine) as db, db.begin():
        db.execute(insert(FoodQuote), [
            {"id": quote_id, "expires_at": expires_at, "lines": [], "total": 0}
            for quote_id, expires_at in expiries.items()
        ])


def remaining_quotes(engine):
    with Session(engine) as db:
        return set(db.scalars(select(FoodQuote.id)))


def test_cleanup_keeps_live_and_recently_expired_quotes(catalog_store, catalog_settings, monkeypatch):
    now = utcnow()
    cutoff = now - timedelta(days=7)
    monkeypatch.setattr(quote_cleanup, "utcnow", lambda: now)
    expiries = {
        "old": cutoff - timedelta(seconds=1),
        "at-cutoff": cutoff,
        "recent": cutoff + timedelta(microseconds=1),
        "live": now + timedelta(seconds=1),
    }
    add_quotes(catalog_store, expiries)

    catalog_settings.writes_enabled = False
    assert quote_cleanup.purge_expired_quotes(catalog_store, catalog_settings) == 0
    assert remaining_quotes(catalog_store) == set(expiries)

    catalog_settings.writes_enabled = True
    assert quote_cleanup.purge_expired_quotes(catalog_store, catalog_settings) == 2
    assert remaining_quotes(catalog_store) == {"recent", "live"}
    assert quote_cleanup.purge_expired_quotes(catalog_store, catalog_settings) == 0


def test_cleanup_caps_each_batch_and_deletes_oldest_first(catalog_store, catalog_settings):
    cutoff = utcnow() - timedelta(days=8)
    add_quotes(catalog_store, {str(i): cutoff + timedelta(seconds=i) for i in range(1001)})

    assert quote_cleanup.purge_expired_quotes(catalog_store, catalog_settings) == 1000
    assert remaining_quotes(catalog_store) == {"1000"}
    assert quote_cleanup.purge_expired_quotes(catalog_store, catalog_settings) == 1
    assert not remaining_quotes(catalog_store)


def test_cleanup_skips_a_locked_quote_and_retries_it_later(catalog_store, catalog_settings):
    now = utcnow()
    add_quotes(catalog_store, {"locked": now - timedelta(days=9), "free": now - timedelta(days=8)})

    with ThreadPoolExecutor(max_workers=1) as pool, Session(catalog_store) as blocker:
        blocker.execute(select(FoodQuote.id).where(FoodQuote.id == "locked").with_for_update())
        deletion = pool.submit(quote_cleanup.purge_expired_quotes, catalog_store, catalog_settings)
        assert deletion.result(timeout=5) == 1
        assert remaining_quotes(catalog_store) == {"locked"}

    assert quote_cleanup.purge_expired_quotes(catalog_store, catalog_settings) == 1


def test_cleanup_lifespan_retries_and_waits_for_batch_before_disposal(catalog_settings, monkeypatch):
    engine = Mock()
    monkeypatch.setattr(main, "create_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(quote_cleanup, "_INTERVAL_SECONDS", 0.01)
    release = Event()
    finished = Event()
    attempts = 0

    async def exercise():
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def purge(engine, settings):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise SQLAlchemyError("transient failure")
            loop.call_soon_threadsafe(started.set)
            assert release.wait(timeout=5)
            finished.set()
            return 1

        monkeypatch.setattr(quote_cleanup, "purge_expired_quotes", purge)
        app = main.create_app(catalog_settings)
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
        finally:
            shutdown = asyncio.create_task(lifespan.__aexit__(None, None, None))
            try:
                await asyncio.sleep(0)
                engine.dispose.assert_not_called()
                assert not shutdown.done()
            finally:
                release.set()
                await shutdown

        assert finished.is_set()
        engine.dispose.assert_called_once_with()

    asyncio.run(exercise())
    assert attempts == 2


def test_frozen_lifespan_does_not_start_cleanup(catalog_settings, monkeypatch):
    cleanup = Mock()
    monkeypatch.setattr(main, "run_quote_cleanup", cleanup)
    catalog_settings.writes_enabled = False
    engine = Mock()
    app = main.create_app(catalog_settings, engine=engine)

    async def exercise():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(exercise())
    cleanup.assert_not_called()
    engine.dispose.assert_not_called()
