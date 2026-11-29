import apps.core.model_fields
import django.db.models.deletion
from django.db import migrations, models

# A payment can be split between courses (SPEC §27). The one-course field of §26.2 moves into
# the new table: every payment that named a course gets one part with its whole amount.


def copy_for_group(apps, schema_editor):
    Payment = apps.get_model("billing", "Payment")
    PaymentPart = apps.get_model("billing", "PaymentPart")
    PaymentPart.objects.bulk_create(
        PaymentPart(payment_id=pk, group_id=gid, amount=amount)
        for pk, gid, amount in Payment.objects.filter(for_group__isnull=False).values_list(
            "pk", "for_group_id", "amount"
        )
    )


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0009_adjustment_kind_discount"),
        ("students", "0005_default_leave_reasons"),
    ]

    operations = [
        migrations.CreateModel(
            name="PaymentPart",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("amount", apps.core.model_fields.MoneyField(verbose_name="Amount")),
                (
                    "group",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="students.group",
                        verbose_name="For the course",
                    ),
                ),
                (
                    "payment",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="parts",
                        to="billing.payment",
                    ),
                ),
            ],
            options={
                "verbose_name": "Payment part",
                "verbose_name_plural": "Payment parts",
                "db_table": "billing_payment_part",
                "ordering": ["id"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("amount__gt", 0)),
                        name="payment_part_amount_positive",
                    ),
                    models.UniqueConstraint(
                        fields=("payment", "group"),
                        name="uniq_payment_part_group",
                        nulls_distinct=False,
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            "CREATE TRIGGER billing_payment_part_append_only BEFORE UPDATE OR DELETE ON "
            "billing_payment_part FOR EACH ROW EXECUTE FUNCTION mm_forbid_update_delete();",
            "DROP TRIGGER IF EXISTS billing_payment_part_append_only ON billing_payment_part;",
        ),
        migrations.RunPython(copy_for_group, migrations.RunPython.noop),
    ]
