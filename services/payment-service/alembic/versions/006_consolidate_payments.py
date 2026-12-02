"""Consolidate payment tables into single payments table."""

from alembic import op


revision = "payment_006"
down_revision = "payment_005"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        ALTER TABLE payments
            ADD COLUMN user_id INTEGER,
            ADD COLUMN checkout_digest VARCHAR(64),
            ADD COLUMN deadline TIMESTAMPTZ,
            ADD COLUMN booking_date TIMESTAMPTZ,
            ADD COLUMN fulfillment_outcome VARCHAR(20),
            ADD COLUMN fulfillment_reason VARCHAR(100),
            ADD COLUMN fulfillment_updated_at TIMESTAMPTZ,
            ADD COLUMN reconciliation_status VARCHAR(20),
            ADD COLUMN reconciliation_reason VARCHAR(100),
            ADD COLUMN reconciliation_detail JSON;

        UPDATE payments p
        SET user_id = c.user_id,
            checkout_digest = c.digest,
            deadline = c.deadline,
            booking_date = c.booking_date
        FROM payment_checkouts c
        WHERE c.booking_id = p.booking_id
          AND c.booking_version = p.checkout_version;

        UPDATE payments p
        SET fulfillment_outcome = f.outcome,
            fulfillment_reason = f.reason,
            fulfillment_updated_at = f.updated_at
        FROM payment_fulfillments f
        WHERE f.payment_id = p.id;

        WITH ranked AS (
            SELECT
                id,
                payment_id,
                reason,
                reference,
                status,
                COALESCE(detail::jsonb, '{}'::jsonb) AS detail_jb,
                ROW_NUMBER() OVER (
                    PARTITION BY payment_id
                    ORDER BY
                        CASE WHEN status = 'OPEN' THEN 0 ELSE 1 END,
                        CASE reason
                            WHEN 'AMOUNT_MISMATCH' THEN 1
                            WHEN 'DUPLICATE_PAYMENT' THEN 2
                            WHEN 'ADDITIONAL_COLLECTION' THEN 3
                            WHEN 'PROVIDER_REFERENCE_CONFLICT' THEN 4
                            WHEN 'LEGACY_RECONCILIATION_REQUIRED' THEN 5
                            WHEN 'BOOKING_REJECTED' THEN 6
                            WHEN 'EVENT_BLOCKED' THEN 7
                            WHEN 'PAID_UNCONFIRMED' THEN 8
                            ELSE 9
                        END,
                        updated_at DESC,
                        id
                ) AS rn,
                CASE reason
                    WHEN 'AMOUNT_MISMATCH' THEN 1
                    WHEN 'DUPLICATE_PAYMENT' THEN 2
                    WHEN 'ADDITIONAL_COLLECTION' THEN 3
                    WHEN 'PROVIDER_REFERENCE_CONFLICT' THEN 4
                    WHEN 'LEGACY_RECONCILIATION_REQUIRED' THEN 5
                    WHEN 'BOOKING_REJECTED' THEN 6
                    WHEN 'EVENT_BLOCKED' THEN 7
                    WHEN 'PAID_UNCONFIRMED' THEN 8
                    ELSE 9
                END AS reason_prio
            FROM payment_reconciliation
        ),
        merged_kv AS (
            SELECT
                r.payment_id,
                COALESCE(jsonb_object_agg(kv.key, kv.value ORDER BY r.rn DESC), '{}'::jsonb) AS detail_jb
            FROM ranked r
            LEFT JOIN LATERAL jsonb_each(r.detail_jb) kv ON TRUE
            WHERE kv.key IS NOT NULL
            GROUP BY r.payment_id
        ),
        other_open AS (
            SELECT
                r.payment_id,
                jsonb_agg(r.reason ORDER BY r.min_prio) AS reasons
            FROM (
                SELECT
                    r2.payment_id,
                    r2.reason,
                    MIN(r2.reason_prio) AS min_prio
                FROM ranked r2
                JOIN ranked p1 ON p1.payment_id = r2.payment_id AND p1.rn = 1
                WHERE r2.status = 'OPEN' AND r2.reason <> p1.reason
                GROUP BY r2.payment_id, r2.reason
            ) r
            GROUP BY r.payment_id
        ),
        agg AS (
            SELECT
                p1.payment_id,
                p1.status,
                p1.reason,
                (
                    COALESCE(mk.detail_jb, '{}'::jsonb)
                    || CASE
                        WHEN max_retries.val IS NOT NULL
                        THEN jsonb_build_object('auto_capture_retries', max_retries.val)
                        ELSE '{}'::jsonb
                    END
                    || CASE
                        WHEN COALESCE(NULLIF(p1.reference, ''), first_ref.ref) IS NOT NULL
                        THEN jsonb_build_object('reference', COALESCE(NULLIF(p1.reference, ''), first_ref.ref))
                        ELSE '{}'::jsonb
                    END
                    || CASE
                        WHEN oo.reasons IS NOT NULL
                        THEN jsonb_build_object('other_reasons', oo.reasons)
                        ELSE '{}'::jsonb
                    END
                )::json AS detail
            FROM ranked p1
            LEFT JOIN merged_kv mk ON mk.payment_id = p1.payment_id
            LEFT JOIN other_open oo ON oo.payment_id = p1.payment_id
            LEFT JOIN LATERAL (
                SELECT MAX((r3.detail_jb->>'auto_capture_retries')::int) AS val
                FROM ranked r3
                WHERE r3.payment_id = p1.payment_id
                  AND (r3.detail_jb->>'auto_capture_retries') ~ '^[0-9]+$'
            ) max_retries ON TRUE
            LEFT JOIN LATERAL (
                SELECT r4.reference AS ref
                FROM ranked r4
                WHERE r4.payment_id = p1.payment_id AND r4.reference <> ''
                ORDER BY r4.rn
                LIMIT 1
            ) first_ref ON TRUE
            WHERE p1.rn = 1
        )
        UPDATE payments p
        SET reconciliation_status = agg.status,
            reconciliation_reason = agg.reason,
            reconciliation_detail = agg.detail
        FROM agg
        WHERE agg.payment_id = p.id;

        ALTER TABLE payments
            ALTER COLUMN user_id SET NOT NULL,
            ALTER COLUMN checkout_digest SET NOT NULL,
            ALTER COLUMN deadline SET NOT NULL,
            ALTER COLUMN booking_date SET NOT NULL,
            ADD CONSTRAINT ck_payment_fulfillment_outcome
                CHECK (fulfillment_outcome IS NULL OR fulfillment_outcome IN ('PENDING', 'CONFIRMED', 'REJECTED')),
            ADD CONSTRAINT ck_payment_reconciliation_status
                CHECK (reconciliation_status IS NULL OR reconciliation_status IN ('OPEN', 'RESOLVED'));

        CREATE INDEX ix_payments_user_id ON payments (user_id);
        CREATE INDEX ix_payments_reconciliation_status ON payments (reconciliation_status);

        DO $$
        DECLARE r record;
        BEGIN
            FOR r IN (
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'payments'::regclass AND contype = 'f'
            ) LOOP
                EXECUTE format('ALTER TABLE payments DROP CONSTRAINT %I', r.conname);
            END LOOP;
        END $$;

        DROP TABLE payment_fulfillments;
        DROP TABLE payment_reconciliation;
        DROP TABLE provider_results;
        DROP TABLE payment_checkouts;

        DROP FUNCTION IF EXISTS payment_immutable();
        DROP FUNCTION IF EXISTS payment_checkout_immutable();

        CREATE OR REPLACE FUNCTION payment_ledger_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Cannot delete payment ledger rows';
            END IF;
            IF (NEW.booking_id, NEW.provider, NEW.payment_method, NEW.merchant_ref,
                NEW.amount, NEW.currency, NEW.checkout_version,
                NEW.user_id, NEW.checkout_digest, NEW.deadline, NEW.booking_date)
               IS DISTINCT FROM
               (OLD.booking_id, OLD.provider, OLD.payment_method, OLD.merchant_ref,
                OLD.amount, OLD.currency, OLD.checkout_version,
                OLD.user_id, OLD.checkout_digest, OLD.deadline, OLD.booking_date)
               OR (OLD.status = 'PAID' AND (
                   NEW.status <> 'PAID'
                   OR NEW.transaction_ref IS DISTINCT FROM OLD.transaction_ref
                   OR NEW.paid_at IS DISTINCT FROM OLD.paid_at
               )) THEN
                RAISE EXCEPTION 'Cannot rewrite payment financial facts or collected result';
            END IF;
            RETURN NEW;
        END $$;

        DROP TRIGGER IF EXISTS payment_ledger ON payments;
        CREATE TRIGGER payment_ledger BEFORE UPDATE OR DELETE ON payments
            FOR EACH ROW EXECUTE FUNCTION payment_ledger_guard();
        """
    )


def downgrade():
    raise RuntimeError("Reconcile payment history before rollback")
