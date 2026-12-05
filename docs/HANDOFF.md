# Handoff: where things stand (read this first in a new chat)

Keep this file short and current: update it at the end of every round of changes.
Rules and conventions live in `CLAUDE.md`; every business decision lives in `docs/SPEC.md`.

## State (05.12.2026)

- **Live site**: Railway, deploys from `main` (services web / worker / bot, one Postgres with
  REAL data). `main` = SPEC §1–§32, §32 released 03.12.2026 (data migration billing 0014,
  rehearsed on a copy: only `billing_allocation`, one audit entry and `django_migrations`
  changed).
- Work branch `claude/loving-maxwell-zpttv5`: SPEC §33 (Superadmin role above Direktors,
  rights taken away per person, a Direktor limited to branches) and §34 (backups to the
  Superadmin only, Direktors' daily warnings at 09:00) built and tested, **not on `main`**.
- Domain: the owner bought `matematikamarkazi.uz` at ahost; the app goes on
  `crm.matematikamarkazi.uz` (Railway custom domain on `web`, CNAME + TXT at ahost,
  `DJANGO_ALLOWED_HOSTS` / `DJANGO_CSRF_TRUSTED_ORIGINS` set). Working since 29.11.

## Waiting for the owner

1. §33 + §34 wait for "main". The Superadmin must connect Telegram, or database updates stop
   at the backup (safety lock). Before it: the release checklist WITH the rehearsal (migrations
   accounts 0003 (role choices + owners become Superadmin) and settings 0004 (new table);
   on a copy nothing but `accounts_user.role` of an owner, one audit entry and Django's
   tables may change). After release: whoever is the Ega is now the Superadmin. If nobody
   was, a Direktor opens their own row in Sozlamalar → Foydalanuvchilar and picks the role
   Superadmin.
2. After the §32 release: check the moved student in "Boshqa guruhga o'tkazilganlar".

Noted decisions:
- Nobody is the Ega yet (owner's choice for now): every Direktor manages users and may delete
  payments (§30). The owner can set it in Sozlamalar → Foydalanuvchilar → own row → Ega.
- Online demo with fake data: not needed. Don't build it.
- Dropped ideas (owner said no need): November payments 100% to teachers; a Bosh sahifa
  warning when the monthly charges were not created.

## How we work (the owner's standing rules)

- Owner writes changes in short bullets, often mixed Uzbek/English. Collect, ask only real
  decisions (AskUserQuestion), then build. Money rules and data-model changes: always ask.
- "Take notes, don't start" means: investigate read-only, list causes, wait for "go".
- Never push to `main` without the owner's "main". Never touch live data. Demo data never
  reaches production (`config/settings/prod.py` drops `apps.demo`; a test checks it).
- Answers to the owner: plain language, direct, no padding; Uzbek when asked.

## Release checklist (each time before "main")

1. `uv run ruff check . && uv run ruff format --check .`, `uv run lint-imports`,
   `uv run python manage.py makemigrations --check --dry-run`, `npm run build:css` (commit
   the CSS), `scripts/i18n.sh` then `scripts/i18n.sh --check`, `uv run pytest`.
2. Rehearse on a copy: `git worktree add <tmp> origin/main`, create a database, `migrate` +
   `seed_demo` there with `config.settings.dev`, fingerprint every table (only the columns
   that existed before), run this branch's `migrate` with `config.settings.prod`, compare.
   Only Django's own tables (auth_permission, django_content_type, django_migrations) may
   change. Drop the database and the worktree after.
3. `git push origin HEAD:main` only as a fast-forward.

## Environment notes (cloud sessions)

- Fresh container: `service postgresql start`; if the `mm` role is missing:
  `sudo -u postgres psql -c "CREATE ROLE mm LOGIN SUPERUSER PASSWORD 'mm';" -c "CREATE DATABASE matematika OWNER mm;"`;
  `apt-get update && apt-get install -y gettext` (for compilemessages); `uv sync`; `npm ci`;
  `uv run python manage.py compilemessages -l uz` (the `.mo` file is git-ignored; without it
  the Uzbek-text tests fail).
- The environment holds API keys (proxy-injected, never in code): Azure Speech
  (`eastus.tts.speech.microsoft.com`) and ElevenLabs (`api.elevenlabs.io`), used only for the
  promo video (not part of the app).

- Postgres sometimes stops: `service postgresql start` (user/password `mm`/`mm`).
- Translations: after `scripts/i18n.sh`, fill empty `msgstr` in
  `locale/uz/LC_MESSAGES/django.po` (e.g. a small polib script: `uv run --with polib
  python ...`), then `uv run python manage.py compilemessages -l uz` and the check again.
  Use the glossary in `CLAUDE.md`. Money amounts in page text use U+202F between digit
  groups: in tests compare with `.replace(" ", " ")`.
- Owner's computer: macOS, Docker Desktop, runs `docker compose up` (dev settings, demo data;
  logins in `docs/demo.md`, password `demo12345`). Port 8000 busy there: `WEB_PORT=8001`.
