"""Configuration of sign-ups from the public website (docs/modules/crm.md, "Website sign-ups").

Reads only. The values come from environment variables (config/settings/base.py):
the shared token, the website-branch -> CRM-branch mapping and the staff account recorded as
the creator of website leads.
"""

import hmac

from django.conf import settings
from django.contrib.auth import get_user_model

from apps.core import phone
from apps.settings.models import Branch


def enabled() -> bool:
    return bool(settings.WEBSITE_LEAD_TOKEN)


def token_ok(authorization: str) -> bool:
    """Constant-time check of an `Authorization: Bearer <token>` header."""
    token = settings.WEBSITE_LEAD_TOKEN
    prefix = "Bearer "
    if not token or not authorization.startswith(prefix):
        return False
    return hmac.compare_digest(authorization[len(prefix) :].encode(), token.encode())


def branch_map() -> dict[str, str]:
    """{"dagbetskiy": "Dagbetskiy", ...} from "dagbetskiy=Dagbetskiy;pavarot=Pavarot"."""
    result = {}
    for part in settings.WEBSITE_LEAD_BRANCHES.split(";"):
        key, sep, name = part.partition("=")
        if sep and key.strip() and name.strip():
            result[key.strip()] = name.strip()
    return result


def resolve_branch(key: str) -> Branch | None:
    name = branch_map().get(key)
    if not name:
        return None
    return Branch.objects.filter(name__iexact=name, is_active=True).first()


def creator():
    """The active staff account whose phone is WEBSITE_LEAD_USER_PHONE, or None."""
    number = phone.normalize_or_none(settings.WEBSITE_LEAD_USER_PHONE)
    if not number:
        return None
    return get_user_model().objects.filter(phone=number, is_active=True).first()
