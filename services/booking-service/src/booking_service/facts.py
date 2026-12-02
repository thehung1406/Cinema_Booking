from datetime import date, time
from decimal import Decimal
from sqlalchemy import select
from .models import Booking,Ticket,SeatStatus
from .sales import future_configs
from .reservations import availability


def report(db,start_date,end_date,film_id=None,theater_id=None):
    configs=[c for c in future_configs(film_id=film_id,theater_id=theater_id) if start_date<=c.show_date<=end_date]
    criteria=[Booking.show_date>=start_date,Booking.show_date<=end_date,Booking.payment_status=='PAID',
              Booking.booking_status=='CONFIRMED',Booking.accepted_payment_id.is_not(None)]
    if film_id: criteria.append(Booking.film_id==film_id)
    if theater_id: criteria.append(Booking.theater_id==theater_id)
    orders=list(db.scalars(select(Booking).where(*criteria)))
    by_booking={b.id:b for b in orders}
    tickets=list(db.scalars(select(Ticket).where(Ticket.booking_id.in_(by_booking),Ticket.status.in_(['ISSUED','USED']))))
    slots={(c.showtime_id,s.id) for c in configs for s in c.seats if s.status=='ACTIVE'}
    booked=set(db.execute(select(SeatStatus.showtime_id,SeatStatus.seat_id).where(SeatStatus.status=='BOOKED')).all())
    occupied={(by_booking[t.booking_id].showtime_id,t.seat_id) for t in tickets}&slots&booked
    sales={}
    for b in orders:
        item=sales.setdefault(b.film_id,dict(film_id=b.film_id,revenue=Decimal('0'),bookings=0,tickets=0))
        item['revenue']+=b.total_amount; item['bookings']+=1
    for t in tickets: sales[by_booking[t.booking_id].film_id]['tickets']+=1
    return dict(revenue=sum((b.total_amount for b in orders),Decimal('0')),booking_count=len(orders),
        ticket_count=len(tickets),seat_slots=len(slots),occupied_seats=len(occupied),
        occupancy=round(100*len(occupied)/len(slots),2) if slots else 0,
        by_film=[sales[i] for i in sorted(sales)],screened_film_ids=sorted({c.film_id for c in configs}))


def verified(db,items):
    return [{**i,'verified_purchase':db.scalar(select(Booking.id).where(Booking.user_id==i['user_id'],
        Booking.film_id==i['film_id'],Booking.payment_status=='PAID',Booking.booking_status=='CONFIRMED',
        Booking.accepted_payment_id.is_not(None)).limit(1)) is not None} for i in items]

def tool(db,call,evening=False):
    from fastapi import HTTPException
    from .sales import configuration
    name=call.get('name'); context=call.get('context') or {}
    if name=='get_showtimes':
        if not all(context.get(k) for k in ('film_id','theater_id','show_date')): raise HTTPException(422,'Thiếu tham số công cụ')
        cutoff = context.get("start_after")
        start_after = None
        if cutoff is not None:
            try:
                start_after = time.fromisoformat(cutoff)
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, "Giờ xem không hợp lệ") from exc
            if start_after.tzinfo is not None:
                raise HTTPException(422, "Giờ xem phải dùng giờ địa phương")
        shows = future_configs(context["film_id"], context["theater_id"],
                             date.fromisoformat(context["show_date"]), evening, start_after=start_after)
        from itertools import islice
        shows = list(islice(shows,20))
        return [dict(id=f'showtime:{s.id}',title=f'Suất {s.start_time:%H:%M}',text=f'{s.show_date:%d/%m/%Y}, {s.start_time:%H:%M}, định dạng {s.format}, mã suất {s.id}.',url=f'/seat-selection/{s.id}',kind='live') for s in shows]
    if name not in {'get_ticket_prices','get_seat_availability'} or not context.get('showtime_id'): raise HTTPException(422,'Công cụ không được phép hoặc thiếu tham số')
    show=configuration(db,context['showtime_id'])
    if not show.is_open or show.status != 'ACTIVE': return []
    url=f'/seat-selection/{show.id}'
    if name=='get_ticket_prices':
        prices={s['seat_type_id']:s for s in show.snapshot['seats'] if s['status']=='ACTIVE'}
        return [dict(id=f'price:{i}',title=p['seat_type'],text=f"Suất {show.id}, ghế {p['seat_type']}: {Decimal(p['price']):,.0f} VND.",url=url,kind='live') for i,p in sorted(prices.items())]
    seats=availability(db,show.id)
    count=sum(s['status']=='AVAILABLE' for s in seats)
    return [dict(id=f'seats:{show.id}',title='Ghế trống',text=f'Suất {show.id}: {count}/{len(seats)} ghế đang trống. Cần kiểm tra lại khi chọn ghế.',url=url,kind='live')]
