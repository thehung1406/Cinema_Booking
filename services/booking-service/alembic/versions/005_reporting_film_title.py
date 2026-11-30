from alembic import op

revision = "booking_005"
down_revision = "booking_004"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(r"""
CREATE OR REPLACE VIEW reporting_export AS
SELECT 'booking'::text kind, b.id::text key,
       jsonb_build_object(
           'id', b.id, 'showtime_id', b.showtime_id, 'sales_version', b.sales_version,
           'total_amount', b.total_amount::text,
           'booking_status', b.booking_status, 'payment_status', b.payment_status,
           'accepted_checkout_version', (
               SELECT p.booking_version FROM booking_payment_receipts p
               WHERE p.booking_id = b.id AND p.outcome = 'CONFIRMED' LIMIT 1
           ),
           'accepted_payment_id', (
               SELECT p.payment_id FROM booking_payment_receipts p
               WHERE p.booking_id = b.id AND p.outcome = 'CONFIRMED' LIMIT 1
           ),
           'seats', COALESCE((
               SELECT jsonb_agg(jsonb_build_object('seat_id', d.seat_id, 'valid_ticket', EXISTS (
                   SELECT 1 FROM tickets t
                   WHERE t.booking_detail_id = d.id AND t.status IN ('ISSUED', 'USED')
               ))) FROM booking_details d WHERE d.booking_id = b.id
           ), '[]'::jsonb)
       ) || jsonb_strip_nulls(jsonb_build_object('film_title', COALESCE(
           CASE WHEN json_typeof(b.catalog_film_snapshot->'title') = 'string'
               THEN NULLIF(btrim(b.catalog_film_snapshot->>'title', E' \t\n\r'), '') END,
           CASE WHEN jsonb_typeof(c.snapshot->'film'->'title') = 'string'
               THEN NULLIF(btrim(c.snapshot->'film'->>'title', E' \t\n\r'), '') END
       ))) payload
FROM bookings b
LEFT JOIN booking_sales_configurations c
  ON c.showtime_id = b.showtime_id AND c.sales_version = b.sales_version
UNION ALL
SELECT 'config', c.showtime_id::text || ':' || c.sales_version::text,
       jsonb_build_object('showtime_id', c.showtime_id, 'sales_version', c.sales_version,
           'film_id', c.film_id, 'theater_id', c.theater_id, 'show_date', c.show_date,
           'status', c.status, 'active_seat_ids', COALESCE((
               SELECT jsonb_agg((s->>'id')::int ORDER BY (s->>'id')::int)
               FROM jsonb_array_elements(c.snapshot::jsonb->'seats') s
               WHERE s->>'status' = 'ACTIVE'
           ), '[]'::jsonb)) FROM booking_sales_configurations c
UNION ALL
SELECT 'gate', showtime_id::text, jsonb_build_object('showtime_id', showtime_id,
    'sales_version', sales_version) FROM booking_sales_gates
UNION ALL
SELECT 'booked_seats', showtime_id::text, jsonb_build_object('showtime_id', showtime_id,
    'seat_ids', jsonb_agg(seat_id ORDER BY seat_id))
FROM seat_status WHERE status = 'BOOKED' GROUP BY showtime_id
""")
    op.execute("""
SELECT report_touch(kind, key) FROM reporting_export
WHERE kind = 'booking' AND payload ? 'film_title'
""")


def downgrade():
    raise RuntimeError("Retain report generations and revisions; repair forward")
