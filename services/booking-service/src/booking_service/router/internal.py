from datetime import date
from fastapi import APIRouter,Depends,HTTPException,Query,Request
from pydantic import BaseModel,Field
from sqlalchemy import text
from ..dependencies import allow,writes,get_session
from .. import sales,facts
from ..schemas.options import BookingOptions

router=APIRouter(include_in_schema=False)


@router.put('/internal/v1/sales/{showtime_id}/seat-inventory', dependencies=[allow('cinema', 'operator')])
def seat_inventory(showtime_id: int, body: sales.SalesRead, db=Depends(get_session)):
    from ..seat_inventory import sync_inventory
    if body.showtime_id != showtime_id:
        raise HTTPException(422, 'Suất không khớp dữ liệu ghế')
    result = sync_inventory(db, body)
    db.commit()
    return result


@router.post('/internal/v1/booking-read/options',dependencies=[allow('ai')])
def booking_options(body:BookingOptions,db=Depends(get_session)):
    from ..options import discover
    return discover(db,body)

@router.get('/internal/v1/migration/state',dependencies=[allow('booking','payment','operator')])
def migration(request:Request): return dict(writes_enabled=request.app.state.settings.writes_enabled)

@router.get('/internal/v1/sales/{showtime_id}/state',dependencies=[allow('cinema')])
def state(showtime_id:int,seat_id:int|None=None,db=Depends(get_session)):
    from sqlalchemy import select
    from ..models import SeatStatus
    sales.set_lock_timeout(db)
    db.scalars(
        select(SeatStatus.id)
        .where(SeatStatus.showtime_id==showtime_id)
        .order_by(SeatStatus.seat_id)
        .with_for_update(read=True)
    ).all()
    result=sales.stats(db,showtime_id,seat_id=seat_id)
    db.commit()
    return result

class Verification(BaseModel): items:list[dict]=Field(max_length=100)

@router.post('/internal/v1/booking-read/verified',dependencies=[allow('review')])
def verified(body:Verification,db=Depends(get_session)):
    if any(set(i)!={'user_id','film_id'} or not all(isinstance(v,int) and v>0 for v in i.values()) for i in body.items): raise HTTPException(422,'Sai danh sách xác minh')
    return facts.verified(db,body.items)

@router.get('/internal/v1/booking-read/candidates',dependencies=[allow('ai','review')])
def candidates(theater_id:int|None=None,show_date:date|None=None,evening:bool=False,db=Depends(get_session)):
    result = sales._read('/candidates', theater_id=theater_id, show_date=show_date, evening=evening)
    if not isinstance(result, list) or any(type(identifier) is not int or identifier <= 0 for identifier in result):
        raise HTTPException(503, 'Danh sách phim Cinema không hợp lệ')
    return sorted(set(result))

class Context(BaseModel):
    film_id:int|None=Field(default=None,gt=0)
    theater_id:int|None=Field(default=None,gt=0)
    showtime_id:int|None=Field(default=None,gt=0)
    show_date:date|None=None

@router.post('/internal/v1/booking-read/context',dependencies=[allow('ai')])
def context(body:Context,db=Depends(get_session)):
    if body.showtime_id:
        item=sales.configuration(db,body.showtime_id)
        if (body.film_id and item.film_id!=body.film_id) or (body.theater_id and item.theater_id!=body.theater_id) or (body.show_date and item.show_date!=body.show_date): raise HTTPException(422,'Suất không khớp ngữ cảnh')
    return dict(valid=True)

class Invocation(BaseModel):
    call:dict
    evening:bool=False

@router.post('/internal/v1/booking-read/tool',dependencies=[allow('ai')])
def tool(body:Invocation,db=Depends(get_session)):
    context(Context.model_validate(body.call.get('context') or {}),db)
    return facts.tool(db,body.call,body.evening)

@router.get('/internal/v1/checkouts/{booking_id}',dependencies=[allow('payment')])
def checkout(booking_id:int,db=Depends(get_session)):
    from ..booking_repo import BookingRepository
    from ..checkout import require_checkout
    booking=BookingRepository.get_booking_by_id(db,booking_id)
    if booking is None: raise HTTPException(404,'Không có checkout')
    item=require_checkout(db,booking)
    # Payment boundary does not require PII, film metadata or food descriptions.
    return dict(user_id=booking.user_id,payment_method=booking.payment_method,booking_date=booking.booking_date,booking_id=booking.id,booking_version=item.booking_version,amount=str(item.amount),currency=item.currency,deadline=item.deadline,digest=item.digest,booking_status=booking.booking_status,payment_status=booking.payment_status)

class Bridge(BaseModel): booking_id:int=Field(gt=0)

@router.post('/internal/v1/booking-read/legacy-email',dependencies=[allow('operator'),Depends(writes)])
def legacy_email(body:Bridge,db=Depends(get_session)):
    from ..booking_repo import BookingRepository
    from ..events import booking_confirmed
    from cinema_platform.events import OutboxRecord
    from uuid import uuid5,NAMESPACE_URL
    booking=BookingRepository.get_booking_by_id(db,body.booking_id,for_update=True)
    if booking is None or booking.payment_status!='PAID' or booking.booking_status!='CONFIRMED': raise HTTPException(409,'Đơn chưa được xác nhận')
    event_id=str(uuid5(NAMESPACE_URL,f'cinema:booking:{booking.id}:BookingConfirmationEmailRequested.v1'))
    if db.get(OutboxRecord,event_id) is None: booking_confirmed(db,booking,None,include_public=False)
    db.commit(); return dict(migrated=True,sent=False)


@router.get('/internal/v1/payment-results/{payment_id}',dependencies=[allow('payment')])
def payment_result(payment_id:int,db=Depends(get_session)):
    from ..payment_saga import payment_result as find_result
    result=find_result(db,payment_id)
    if result is None: raise HTTPException(404,'Chưa có kết quả xác nhận')
    return result


@router.get('/internal/v1/reports/summary',dependencies=[allow('gateway','operator')])
def reports_summary(
    start_date:date,
    end_date:date,
    film_id:int|None=Query(default=None,gt=0),
    theater_id:int|None=Query(default=None,gt=0),
    db=Depends(get_session),
):
    if end_date<start_date or (end_date-start_date).days>366:
        raise HTTPException(422,'Khoảng báo cáo không quá 367 ngày')
    params={'start_date':start_date,'end_date':end_date}
    predicates=[]
    if film_id is not None:
        predicates.append('AND b.film_id = :film_id')
        params['film_id']=film_id
    if theater_id is not None:
        predicates.append('AND b.theater_id = :theater_id')
        params['theater_id']=theater_id
    extra=' '.join(predicates)
    db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'))
    film_rows=db.execute(text(f"""
        WITH eligible AS (
            SELECT b.id, b.film_id, b.total_amount,
                   CASE WHEN json_typeof(b.catalog_film_snapshot->'title') = 'string'
                        THEN NULLIF(btrim(b.catalog_film_snapshot->>'title', E' \\t\\n\\r'), '')
                   END AS film_title
            FROM bookings b
            WHERE b.booking_status = 'CONFIRMED'
              AND b.payment_status = 'PAID'
              AND b.accepted_payment_id IS NOT NULL
              AND b.currency = 'VND'
              AND b.show_date BETWEEN :start_date AND :end_date
              {extra}
        ),
        booking_agg AS (
            SELECT film_id,
                   SUM(total_amount) AS revenue,
                   COUNT(*) AS bookings,
                   (ARRAY_AGG(film_title ORDER BY id DESC) FILTER (WHERE film_title IS NOT NULL))[1] AS fallback_title
            FROM eligible
            GROUP BY film_id
        ),
        ticket_agg AS (
            SELECT e.film_id, COUNT(t.id) AS tickets
            FROM eligible e
            JOIN tickets t ON t.booking_id = e.id AND t.status IN ('ISSUED', 'USED')
            GROUP BY e.film_id
        )
        SELECT ba.film_id, ba.revenue, ba.bookings, COALESCE(ta.tickets, 0) AS tickets, ba.fallback_title
        FROM booking_agg ba
        LEFT JOIN ticket_agg ta ON ta.film_id = ba.film_id
        ORDER BY ba.film_id
    """),params).mappings().all()
    seat_rows=db.execute(text(f"""
        SELECT DISTINCT b.showtime_id, t.seat_id
        FROM bookings b
        JOIN tickets t ON t.booking_id = b.id
        JOIN seat_status s ON s.showtime_id = b.showtime_id AND s.seat_id = t.seat_id
        WHERE b.booking_status = 'CONFIRMED'
          AND b.payment_status = 'PAID'
          AND b.accepted_payment_id IS NOT NULL
          AND b.currency = 'VND'
          AND b.show_date BETWEEN :start_date AND :end_date
          {extra}
          AND t.status IN ('ISSUED', 'USED')
          AND s.status = 'BOOKED'
        ORDER BY b.showtime_id, t.seat_id
    """),params).all()
    occupied:dict[str,list[int]]={}
    for showtime_id,seat_id in seat_rows:
        occupied.setdefault(str(showtime_id),[]).append(int(seat_id))
    return {
        'by_film':[
            {
                'film_id':int(row['film_id']),
                'revenue':str(row['revenue']),
                'bookings':int(row['bookings']),
                'tickets':int(row['tickets']),
                'fallback_title':row['fallback_title'],
            }
            for row in film_rows
        ],
        'occupied_seats_by_showtime':occupied,
    }
