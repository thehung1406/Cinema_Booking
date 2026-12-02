"""Cinema owns live sales configuration; Booking only reports seat/order state."""
from alembic import op

revision='cinema_009'
down_revision='cinema_008'
branch_labels=None
depends_on=None


def upgrade():
    op.execute("UPDATE showtimes SET sales_state='CLOSED' WHERE sales_state<>'OPEN' OR NOT sales_acknowledged")
    op.execute('''
    CREATE OR REPLACE VIEW reporting_export AS
    SELECT 'showtime'::text kind,s.id::text key,jsonb_build_object('id',s.id,'film_id',s.film_id,
      'room_id',s.room_id,'show_date',s.show_date,'status',s.status) payload
    FROM showtimes s WHERE s.deleted_at IS NULL
    UNION ALL
    SELECT 'config',s.id::text,jsonb_build_object('showtime_id',s.id,'film_id',s.film_id,
      'theater_id',r.theater_id,'show_date',s.show_date,'status',s.status,'is_current',true,
      'is_open',s.sales_state='OPEN','active_seat_ids',COALESCE((SELECT jsonb_agg(seat.id ORDER BY seat.id)
        FROM seats seat WHERE seat.room_id=s.room_id AND seat.status='ACTIVE' AND seat.deleted_at IS NULL),'[]'::jsonb))
    FROM showtimes s JOIN cinema_rooms r ON r.id=s.room_id JOIN theaters t ON t.id=r.theater_id
    WHERE s.deleted_at IS NULL AND r.deleted_at IS NULL AND t.deleted_at IS NULL AND r.status='ACTIVE';

    CREATE OR REPLACE FUNCTION report_touch_showtimes() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      PERFORM report_touch('showtime',COALESCE(NEW.id,OLD.id)::text);
      PERFORM report_touch('config',COALESCE(NEW.id,OLD.id)::text);
      RETURN COALESCE(NEW,OLD);
    END $$;

    CREATE FUNCTION report_touch_sales_rooms() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE rooms integer[]; affected record;
    BEGIN
      IF TG_TABLE_NAME='theaters' THEN
        SELECT array_agg(id) INTO rooms FROM cinema_rooms WHERE theater_id=COALESCE(NEW.id,OLD.id);
      ELSIF TG_TABLE_NAME='cinema_rooms' THEN
        rooms:=ARRAY[COALESCE(NEW.id,OLD.id)];
      ELSIF TG_TABLE_NAME='room_types' THEN
        SELECT array_agg(id) INTO rooms FROM cinema_rooms WHERE room_type_id=COALESCE(NEW.id,OLD.id);
      ELSE
        rooms:=ARRAY[NEW.room_id,OLD.room_id];
      END IF;
      FOR affected IN SELECT id FROM showtimes WHERE room_id=ANY(rooms) LOOP
        PERFORM report_touch('config',affected.id::text);
      END LOOP;
      RETURN COALESCE(NEW,OLD);
    END $$;
    SELECT report_touch(kind,key) FROM reporting_export;
    ''')
    for table in ('theaters','cinema_rooms','seats','seat_types','room_types'):
        op.execute(f'CREATE TRIGGER reporting_sales_dirty AFTER INSERT OR UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION report_touch_sales_rooms()')
    for column in ('sales_version','control_epoch','sales_acknowledged'):
        op.drop_column('showtimes',column)
    op.create_check_constraint('ck_showtime_sales_state','showtimes',"sales_state IN ('OPEN','CLOSED')")


def downgrade():
    raise RuntimeError('Removed publication control cannot be reconstructed; repair forward')
