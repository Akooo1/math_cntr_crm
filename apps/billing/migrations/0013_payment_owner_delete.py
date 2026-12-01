import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# The owner (Ega) may delete a payment, storno or refund (SPEC §30): status 'deleted' with
# who/when/why. The append-only guard now also allows exactly that one change, and only when
# the payment's cash day is open (or its method is outside the cash report).
GUARD = """
CREATE OR REPLACE FUNCTION billing_payment_guard() RETURNS trigger AS $$
DECLARE
    keep text[] := ARRAY['status', 'deleted_at', 'deleted_by_id', 'delete_reason'];
BEGIN
    IF TG_OP = 'UPDATE'
       AND OLD.status = 'pending' AND NEW.status = 'confirmed'
       AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status') THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE'
       AND OLD.status = 'confirmed' AND NEW.status = 'deleted'
       AND NEW.deleted_at IS NOT NULL AND NEW.deleted_by_id IS NOT NULL
       AND btrim(NEW.delete_reason) <> ''
       AND (to_jsonb(NEW) - keep) = (to_jsonb(OLD) - keep) THEN
        IF EXISTS (SELECT 1 FROM billing_cash_day_close c
                   WHERE c.branch_id = OLD.branch_id AND c.date = OLD.paid_on
                     AND NOT EXISTS (SELECT 1 FROM billing_cash_day_reopen r
                                     WHERE r.close_id = c.id))
           AND (SELECT m.included_in_cash_close FROM billing_payment_method m
                WHERE m.id = OLD.method_id) THEN
            RAISE EXCEPTION 'Cash day % is closed for branch %', OLD.paid_on, OLD.branch_id
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Table billing_payment is append-only: % is not allowed', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;
"""

OLD_GUARD = """
CREATE OR REPLACE FUNCTION billing_payment_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND OLD.status = 'pending' AND NEW.status = 'confirmed'
       AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Table billing_payment is append-only: % is not allowed', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0012_discount_cancel_and_link"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="delete_reason",
            field=models.TextField(blank=True, verbose_name="Reason for deleting"),
        ),
        migrations.AddField(
            model_name="payment",
            name="deleted_at",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="Deleted at"
            ),
        ),
        migrations.AddField(
            model_name="payment",
            name="deleted_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Deleted by",
            ),
        ),
        migrations.AlterField(
            model_name="payment",
            name="status",
            field=models.CharField(
                choices=[
                    ("confirmed", "Confirmed"),
                    ("pending", "Pending"),
                    ("deleted", "Deleted"),
                ],
                default="confirmed",
                max_length=10,
                verbose_name="Status",
            ),
        ),
        migrations.RunSQL(GUARD, OLD_GUARD),
]
