"""Offline verified copy of an upgraded Booking store; no runtime foreign credentials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from datetime import date,datetime,time,timezone
from decimal import Decimal
from uuid import UUID
import httpx
from sqlalchemy import create_engine,select,text,inspect
from sqlalchemy.engine import make_url
from .config import Settings
from .models import Model
from cinema_platform.events import MessagingBase

TABLE_MAP={**Model.metadata.tables,**MessagingBase.metadata.tables}
TABLES=('bookings','tickets','booking_food_items','seat_status','outbox_events','inbox_events','message_replay_audits')


def canonical(value):
    if isinstance(value,datetime): return value.astimezone(timezone.utc).isoformat()
    if isinstance(value,(date,time,Decimal,UUID)): return str(value)
    raise TypeError(type(value).__name__)


def snapshot(connection):
    rows={name:[dict(row) for row in connection.execute(select(TABLE_MAP[name]).order_by(*TABLE_MAP[name].primary_key.columns)).mappings()] for name in TABLES}
    return rows,{name:dict(rows=len(items),sha256=hashlib.sha256(json.dumps(items,sort_keys=True,ensure_ascii=False,default=canonical,separators=(',',':')).encode()).hexdigest()) for name,items in rows.items()}


def validate_history(rows):
    orders={row['id']:row for row in rows['bookings']}
    booked={(row['showtime_id'],row['seat_id']) for row in rows['seat_status'] if row['status']=='BOOKED'}
    issued,owned=set(),set()
    for ticket in rows['tickets']:
        order=orders.get(ticket['booking_id'])
        if order is None: raise ValueError('Ticket references a missing booking')
        key=(order['showtime_id'],ticket['seat_id'])
        confirmed=order['booking_status']=='CONFIRMED' and order['payment_status']=='PAID' and order['accepted_payment_id'] is not None
        # Revoking an issued ticket preserves its sold seat and historical owner.
        if confirmed and key in booked: owned.add(key)
        if ticket['status'] in {'ISSUED','USED'}:
            if not confirmed or key not in booked or key in issued:
                raise ValueError('Ambiguous booked-seat ownership')
            issued.add(key)
    if owned!=booked: raise ValueError('Booked seat has no confirmed ticket')


def transfer(source,target,*,apply=False,frozen=False):
    if source.url==target.url: raise ValueError('Separate databases required')
    if apply and not frozen: raise ValueError('Freeze source and destination before copy')
    if 'checkout_digest' not in {c['name'] for c in inspect(source).get_columns('bookings')}:
        raise ValueError('Upgrade an isolated source backup through booking_010 before copying')
    with source.connect().execution_options(isolation_level='REPEATABLE READ') as src,src.begin():
        src.execute(text('SET TRANSACTION READ ONLY'))
        if apply and src.execute(text("SELECT EXISTS(SELECT 1 FROM bookings WHERE booking_status='PENDING')")).scalar_one():
            raise ValueError('Drain pending checkouts before copy')
        if apply and src.execute(text("SELECT EXISTS(SELECT 1 FROM seat_status WHERE status='HOLD' AND hold_expired_at>clock_timestamp())")).scalar_one():
            raise ValueError('Drain live holds before copy')
        rows,before=snapshot(src)
        validate_history(rows)
        with target.begin() as dst:
            dst.execute(text('SELECT pg_advisory_xact_lock(78433268)'))
            _,current=snapshot(dst)
            same=before==current
            if not same:
                if not apply: raise ValueError('Booking source/destination checksums differ')
                if any(item['rows'] for item in current.values()): raise ValueError('Nonempty destination differs; refusing overwrite')
                for name in TABLES: dst.execute(text(f'ALTER TABLE {name} DISABLE TRIGGER USER'))
                for name,items in rows.items():
                    if items: dst.execute(TABLE_MAP[name].insert(),items)
                for name in TABLES: dst.execute(text(f'ALTER TABLE {name} ENABLE TRIGGER USER'))
                if snapshot(dst)[1]!=before: raise ValueError('Post-copy checksum mismatch')
            if apply:
                for name in ('bookings','tickets','booking_food_items','seat_status'):
                    sequence=text("SELECT COALESCE(last_value,0) FROM pg_sequences WHERE schemaname=current_schema() AND sequencename=split_part(pg_get_serial_sequence(:name,'id'),'.',2)")
                    high=src.execute(sequence,{'name':name}).scalar_one_or_none() or 0
                    target_high=dst.execute(sequence,{'name':name}).scalar_one_or_none() or 0
                    maximum=max(high,target_high,max((row['id'] for row in rows[name]),default=0))
                    dst.execute(text("SELECT setval(pg_get_serial_sequence(:name,'id'),:value,:called)"),{'name':name,'value':max(1,maximum),'called':maximum>0})
    return dict(verified=True,copied=not same,tables=before)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--source-host", default="postgres")
    parser.add_argument("--source-port", type=int, default=5432)
    parser.add_argument("--source-origin", default="http://fastapi:8000")
    parser.add_argument("--destination-origin", default="http://booking-service:8087")
    parser.add_argument("--manifest", default="/tmp/booking-copy-manifest.json")
    args = parser.parse_args()
    settings = Settings()
    with httpx.Client(timeout=5, trust_env=False) as http:
        headers = {"X-Service-Key": settings.service_key}
        src_state = http.get(args.source_origin + "/internal/v1/migration/state", headers=headers)
        dst_state = http.get(args.destination_origin + "/internal/v1/migration/state", headers=headers)
        src_state.raise_for_status()
        dst_state.raise_for_status()
        frozen = not src_state.json()["writes_enabled"] and not dst_state.json()["writes_enabled"]
    source = create_engine(make_url(os.environ["DATABASE_URL"]).set(host=args.source_host, port=args.source_port))
    result = transfer(source, create_engine(settings.database_url), apply=args.apply, frozen=frozen)
    Path(args.manifest).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            dict(
                verified=result["verified"],
                copied=result["copied"],
                rows={name: row["rows"] for name, row in result["tables"].items()},
            )
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            "Booking migration failed; type="
            + type(exc).__name__
            + ("; " + str(exc)[:200] if isinstance(exc, ValueError) else "")
        )
        raise SystemExit(1)
