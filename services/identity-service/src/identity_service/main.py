from contextlib import asynccontextmanager

from uuid import uuid4

from fastapi import FastAPI

from fastapi.responses import JSONResponse

import redis as redis_module

from sqlalchemy import create_engine

from sqlalchemy.exc import SQLAlchemyError

from cinema_platform.logging import service_logger

from .config import Settings

from .router.api import create_router, MANAGEMENT, profile, employee, permissions


def create_app(settings=None, *, engine=None, cache=None):
    settings = settings or Settings()
    own_engine = engine is None
    engine = engine or create_engine(settings.database_url, pool_pre_ping=True)
    own_cache = cache is None and bool(settings.redis_url)
    if own_cache:
        cache = redis_module.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=3,
            socket_connect_timeout=3,
        )
    logger = service_logger("identity")

    @asynccontextmanager
    async def lifespan(app):
        yield
        if own_cache and cache is not None:
            cache.close()
        if own_engine:
            engine.dispose()

    app = FastAPI(
        title="Cinema Identity",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def context(request, call_next):
        request_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Service-Name"] = "identity"
        logger.info(
            "method=%s status=%s request_id=%s",
            request.method,
            response.status_code,
            request_id,
        )
        return response

    @app.exception_handler(SQLAlchemyError)
    async def storage_error(request, exc):
        return JSONResponse({"detail": "Identity storage unavailable"}, status_code=503)

    app.include_router(create_router(app, engine, settings, logger, cache=cache))
    return app


def application():
    return create_app()
