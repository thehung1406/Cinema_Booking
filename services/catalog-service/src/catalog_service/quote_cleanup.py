import asyncio
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .models import FoodQuote, utcnow


_RETENTION = timedelta(days=7)
_BATCH_SIZE = 1000
_INTERVAL_SECONDS = 60


def purge_expired_quotes(engine, settings):
    if not settings.writes_enabled:
        return 0

    cutoff = utcnow() - _RETENTION
    with Session(engine) as db, db.begin():
        quote_ids = db.scalars(
            select(FoodQuote.id)
            .where(FoodQuote.expires_at <= cutoff)
            .order_by(FoodQuote.expires_at, FoodQuote.id)
            .limit(_BATCH_SIZE)
            .with_for_update(skip_locked=True)
        ).all()
        if quote_ids:
            db.execute(delete(FoodQuote.__table__).where(FoodQuote.id.in_(quote_ids)))
    return len(quote_ids)


async def run_quote_cleanup(engine, settings, stop, logger):
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=_INTERVAL_SECONDS)
        except TimeoutError:
            pass
        if stop.is_set():
            return

        try:
            deleted = await run_in_threadpool(purge_expired_quotes, engine, settings)
        except SQLAlchemyError as exc:
            logger.warning("Quote cleanup deferred type=%s", type(exc).__name__)
        else:
            if deleted:
                logger.info("Expired quotes purged count=%d", deleted)
