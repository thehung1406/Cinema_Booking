"""Drop reservation_id from payment_checkouts and update immutability trigger."""

from alembic import op

revision = "payment_005"
down_revision = "payment_004"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE OR REPLACE FUNCTION payment_checkout_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE'
             OR (NEW.booking_id, NEW.booking_version, NEW.user_id, NEW.amount, NEW.currency,
                 NEW.deadline, NEW.digest, NEW.payment_method, NEW.booking_date)
                IS DISTINCT FROM
                (OLD.booking_id, OLD.booking_version, OLD.user_id, OLD.amount, OLD.currency,
                 OLD.deadline, OLD.digest, OLD.payment_method, OLD.booking_date)
             OR (OLD.primary_payment_id IS NOT NULL AND NEW.primary_payment_id IS DISTINCT FROM OLD.primary_payment_id) THEN
            RAISE EXCEPTION 'Checkout facts are immutable';
          END IF;
          RETURN NEW;
        END $$;

        ALTER TABLE payment_checkouts DROP COLUMN reservation_id;
        """
    )


def downgrade():
    raise RuntimeError("Do not restore reservation_id on payment_checkouts")
