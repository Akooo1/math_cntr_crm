"""Settings shared by every environment. See docs/SPEC.md section 3 for conventions."""

import os
from pathlib import Path

from django.utils.translation import gettext_lazy as _

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Local runs: values Compose couldn't pass are read from the project's .env (config/dotenv.py).
if not os.environ.get("MM_IGNORE_DOTENV"):
    from config import dotenv

    dotenv.load(BASE_DIR / ".env")


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"Environment variable {name} is required")
    return value


def env_bool(name: str, default: bool = False) -> bool:
    return env(name, "1" if default else "0").lower() in {"1", "true", "yes", "on"}


SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-insecure-key-change-me")
DEBUG = False
ALLOWED_HOSTS = [h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")]
CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in env("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]

# Railway (phase 9) injects RAILWAY_PUBLIC_DOMAIN; its health checks come from
# healthcheck.railway.app. Trust both without extra configuration.
if env("RAILWAY_PUBLIC_DOMAIN", ""):
    ALLOWED_HOSTS += [env("RAILWAY_PUBLIC_DOMAIN"), "healthcheck.railway.app"]
    CSRF_TRUSTED_ORIGINS.append(f"https://{env('RAILWAY_PUBLIC_DOMAIN')}")
# A domain generated after the service started isn't in RAILWAY_PUBLIC_DOMAIN until the
# next deploy, which gave "400 Bad Request". On Railway, accept its own subdomains.
if env("RAILWAY_PROJECT_ID", "") or env("RAILWAY_ENVIRONMENT_NAME", ""):
    ALLOWED_HOSTS += [".up.railway.app", "healthcheck.railway.app"]
    CSRF_TRUSTED_ORIGINS.append("https://*.up.railway.app")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Business modules, lowest layer first (see .importlinter)
    "apps.core",
    "apps.accounts",
    "apps.settings",
    "apps.students",
    "apps.crm",
    "apps.billing",
    "apps.staff",
    "apps.alerts",
    "apps.reports",
    "apps.salaries",
    "apps.telegram",
    "apps.store",
    "apps.expenses",
    "apps.demo",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.middleware.RequestContextMiddleware",
    "apps.core.middleware.BranchFilterMiddleware",
    "apps.accounts.middleware.ForcePasswordChangeMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.core.context_processors.layout",
            ],
            "builtins": ["django.templatetags.i18n", "apps.core.templatetags.mm"],
        },
    }
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", "matematika"),
        "USER": env("POSTGRES_USER", "mm"),
        "PASSWORD": env("POSTGRES_PASSWORD", "mm"),
        "HOST": env("POSTGRES_HOST", "localhost"),
        "PORT": env("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
    }
}
# Hosted Postgres (Railway) gives one DATABASE_URL instead of separate variables.
if env("DATABASE_URL", ""):
    from urllib.parse import unquote, urlsplit

    _db = urlsplit(env("DATABASE_URL"))
    DATABASES["default"].update(
        NAME=unquote(_db.path.lstrip("/")),
        USER=unquote(_db.username or ""),
        PASSWORD=unquote(_db.password or ""),
        HOST=_db.hostname or "",
        PORT=str(_db.port or 5432),
    )
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Login rate limiting uses Django's database cache (table created by `createcachetable`).
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "core_cache",
    }
}

AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.PhoneBackend"]
AUTH_PASSWORD_VALIDATORS = [{"NAME": "apps.accounts.validators.SimplePasswordValidator"}]
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:home"
LOGOUT_REDIRECT_URL = "accounts:login"

SESSION_COOKIE_AGE = 12 * 3600
SESSION_COOKIE_HTTPONLY = True
SESSION_SAVE_EVERY_REQUEST = True  # timeout counts from the last activity
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "apps.core.views.csrf_failure"

# Language and formats: Uzbek (Latin) only in module 1. Russian / Uzbek Cyrillic can be
# added here later together with locale/<code>/LC_MESSAGES/django.po.
LANGUAGE_CODE = "uz"
LANGUAGES = [("uz", _("Uzbek"))]
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_I18N = True
USE_TZ = True
TIME_ZONE = "Asia/Tashkent"
FORMAT_MODULE_PATH = ["config.formats"]

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "/media/"

MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}

# Center name shown before the director edits it in Sozlamalar.
CENTER_NAME_DEFAULT = "Matematika Markazi"

# Telegram bot (phase 8). Empty: the bot is off. Never commit the token.
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")

# Sign-ups from the public website (docs/modules/crm.md, "Website sign-ups").
# Empty token: the endpoint is off (404). Never commit the token.
WEBSITE_LEAD_TOKEN = os.environ.get("WEBSITE_LEAD_TOKEN", "")
# Website branch id -> CRM branch name, e.g. "dagbetskiy=Dagbetskiy;pavarot=Pavarot".
WEBSITE_LEAD_BRANCHES = os.environ.get("WEBSITE_LEAD_BRANCHES", "")
# Phone of the staff account recorded as the creator of website leads.
WEBSITE_LEAD_USER_PHONE = os.environ.get("WEBSITE_LEAD_USER_PHONE", "")
