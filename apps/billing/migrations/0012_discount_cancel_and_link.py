import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# Link the "discount" adjustments made since §26.1 to their discount. They were written in the
# same transaction as the discount, so they belong to the discount of the same enrollment
# created closest before them. Only this new column is filled; the append-only trigger is
# paused for this one statement and switched back on right after.


def link_existing(apps, schema_editor):
    Adjustment = apps.get_model("billing", "ChargeAdjustment")
    Assignment = apps.get_model("billing", "DiscountAssignment")
    links = []
    for adj in Adjustment.objects.filter(kind="discount", discount__isnull=True).select_related(
        "charge"
    ):
        found = (
            Assignment.objects.filter(
                enrollment_id=adj.charge.enrollment_id, created_at__lte=adj.created_at
            )
            .order_by("-created_at", "-id")
            .first()
        )
        if found is not None:
            links.append((adj.pk, found.pk))
    if not links:
        return
    with schema_editor.connection.cursor() as cur:
        cur.execute(
            "ALTER TABLE billing_charge_adjustment "
            "DISABLE TRIGGER billing_charge_adjustment_append_only"
        )
        cur.executemany(
            "UPDATE billing_charge_adjustment SET discount_id = %s WHERE id = %s",
            [(a, pk) for pk, a in links],
        )
        cur.execute(
            "ALTER TABLE billing_charge_adjustment "
            "ENABLE TRIGGER billing_charge_adjustment_append_only"
        )


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0011_remove_payment_for_group"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="chargeadjustment",
            name="discount",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="adjustments",
                to="billing.discountassignment",
                verbose_name="Discount",
            ),
        ),
        migrations.AddField(
            model_name="discountassignment",
            name="cancel_reason",
            field=models.TextField(blank=True, verbose_name="Reason for cancelling"),
        ),
        migrations.AddField(
            model_name="discountassignment",
            name="cancelled_at",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="Cancelled at"
            ),
        ),
        migrations.AddField(
            model_name="discountassignment",
            name="cancelled_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Cancelled by",
            ),
        ),
        migrations.RunPython(link_existing, migrations.RunPython.noop),
]
