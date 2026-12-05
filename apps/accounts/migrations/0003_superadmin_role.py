"""SPEC §33: the Superadmin role. Every active owner (Ega, SPEC §24) becomes the Superadmin,
so whoever already manages users keeps doing it; nothing else changes."""

from django.db import migrations, models


def owners_become_superadmins(apps, schema_editor):
    from apps.core import audit

    User = apps.get_model("accounts", "User")
    owners = list(User.objects.filter(is_owner=True, is_active=True, role="director"))
    for user in owners:
        User.objects.filter(pk=user.pk).update(role="superadmin")
    if owners:
        audit.record(
            None,
            "accounts.user.superadmin_from_owner",
            entity_type="accounts.user",
            after={"users": [u.pk for u in owners]},
        )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_user_is_owner"),
    ]

    operations = [
        migrations.AlterField(
            model_name="user",
            name="role",
            field=models.CharField(
                choices=[
                    ("superadmin", "Superadmin"),
                    ("director", "Director"),
                    ("branch_admin", "Branch administrator"),
                    ("sales_manager", "Sales manager"),
                    ("teacher", "Teacher"),
                ],
                max_length=20,
                verbose_name="Role",
            ),
        ),
        migrations.RunPython(owners_become_superadmins, migrations.RunPython.noop),
    ]
