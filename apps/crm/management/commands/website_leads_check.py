"""Check the website sign-up setup (docs/modules/crm.md, "Website sign-ups").

python manage.py website_leads_check
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.crm import website
from apps.settings.models import Branch


class Command(BaseCommand):
    help = "Check WEBSITE_LEAD_TOKEN, WEBSITE_LEAD_BRANCHES and WEBSITE_LEAD_USER_PHONE."

    def ok(self, text):
        self.stdout.write(self.style.SUCCESS(f"OK    {text}"))

    def bad(self, text):
        self.stdout.write(self.style.ERROR(f"FAIL  {text}"))

    def handle(self, *args, **options):
        failed = False
        if website.enabled():
            self.ok(f"WEBSITE_LEAD_TOKEN is set ({len(settings.WEBSITE_LEAD_TOKEN)} characters).")
        else:
            failed = True
            self.bad("WEBSITE_LEAD_TOKEN is empty: the endpoint /api/veb-sayt/lid/ is off (404).")

        mapping = website.branch_map()
        if not mapping:
            failed = True
            self.bad(
                'WEBSITE_LEAD_BRANCHES is empty. Example: "dagbetskiy=Dagbetskiy;pavarot=Pavarot".'
            )
        for key, name in mapping.items():
            if website.resolve_branch(key):
                self.ok(f"{key} -> branch {name!r}")
            else:
                failed = True
                known = ", ".join(repr(b.name) for b in Branch.objects.filter(is_active=True))
                self.bad(f"{key} -> no active branch named {name!r}. Active branches: {known}")

        user = website.creator()
        if user:
            self.ok(f"Website leads are created as {user.full_name} ({user.phone}).")
        else:
            failed = True
            self.bad(
                "WEBSITE_LEAD_USER_PHONE does not match an active staff account "
                f"(value: {settings.WEBSITE_LEAD_USER_PHONE!r})."
            )

        if failed:
            self.stdout.write("Website sign-ups will be refused (HTTP 503) until this is fixed.")
        else:
            self.stdout.write("Website sign-ups are ready.")
