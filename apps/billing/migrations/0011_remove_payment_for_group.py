from django.db import migrations


class Migration(migrations.Migration):
    """The one-course field is now in billing_payment_part (0010). Separate migration, so the
    copied rows are committed before the payment table changes."""

    dependencies = [("billing", "0010_payment_part")]

    operations = [migrations.RemoveField(model_name="payment", name="for_group")]
