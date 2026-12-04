from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI,Depends
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine,text
from sqlalchemy.exc import SQLAlchemyError,IntegrityError
from cinema_platform.auth import AuthClient
from .config import Settings,request_settings
from .dependencies import writes

def create_app(settings=None,*,engine=None,auth_transport=None):
    settings=settings or Settings(); owned=engine is None
    engine=engine or create_engine(settings.database_url,pool_pre_ping=True)
    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(trust_env=False,transport=auth_transport) as http:
            app.state.auth=AuthClient(http,settings.identity_origin,settings.service_key)
            yield
        if owned: engine.dispose()
    app=FastAPI(title='Booking Service',lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
    app.state.engine=engine; app.state.settings=settings
    from .seat_inventory import InventoryNotReadyError
    @app.exception_handler(InventoryNotReadyError)
    async def inventory_error(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=503)
    @app.middleware('http')
    async def context(request,call_next):
        token=request_settings.set(settings)
        try:
            response=await call_next(request); response.headers['X-Service-Name']='booking'; return response
        finally: request_settings.reset(token)
    @app.exception_handler(SQLAlchemyError)
    async def error(request,exc):
        if getattr(getattr(exc, 'orig', None), 'pgcode', None) in {'55P03', '40P01'}:
            return JSONResponse({'detail': {'code': 'SEAT_LOCK_BUSY', 'message': 'Ghế đang được xử lý. Vui lòng thử lại.'}}, status_code=409)
        return JSONResponse({'detail':'Dữ liệu thay đổi hoặc Booking store chưa sẵn sàng'},status_code=409 if isinstance(exc,IntegrityError) else 503)
    @app.get('/health/live')
    def live(): return dict(status='ok',service='booking')
    @app.get('/health/ready')
    def ready():
        try:
            with engine.connect() as conn:
                conn.execute(text('SELECT hold_token FROM bookings LIMIT 0'))
                conn.execute(text('SELECT hold_by_user_id,hold_token,hold_expired_at,hold_configuration_digest,hold_attempt_id FROM seat_status LIMIT 0'))
                constraints = set(conn.scalars(text("SELECT conname FROM pg_constraint WHERE conrelid='seat_status'::regclass AND convalidated")))
                token_guard = conn.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid='bookings'::regclass AND tgname='booking_hold_token' AND tgenabled IN ('O','A'))"))
                if not {'ck_seat_state', 'ck_seat_hold_metadata', 'uq_seat_showtime'} <= constraints or not token_guard:
                    return JSONResponse(dict(status='not_ready',service='booking'),status_code=503)
        except SQLAlchemyError:
            return JSONResponse(dict(status='not_ready',service='booking'),status_code=503)
        return dict(status='ready',service='booking')
    from .router import booking,seat,ticket,internal
    for router in (booking.router,seat.router,ticket.router): app.include_router(router,dependencies=[Depends(writes)])
    app.include_router(internal.router)
    return app

def application(): return create_app()
