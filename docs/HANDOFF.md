# Handoff: where things stand (read this first in a new chat)

Keep this file short and current: update it at the end of every round of changes.
Rules and conventions live in `CLAUDE.md`; every business decision lives in `docs/SPEC.md`.

## State (21.12.2026)

- **Live site**: Railway, deploys from `main` (services web / worker / bot, one Postgres with
  REAL data). `main` = SPEC §1–§44; §44 released 21.12.2026 (no database change).
- 05.12.2026: the first §33–§34 deploy stopped at the backup before migrating (new code read
  a table the migration hadn't made; nothing changed in the database). Fixed in the next
  commit (`core.permissions.has_perm` decides owner-only rights first) and released.
- The last work branch was `claude/loving-maxwell-zpttv5` (now equal to `main`). New sessions
  get their own branch name: start it from `main`.
- Open question for the owner: should Direktors add staff again (limited / full / as now)?
  Managing users is owner-only (§33), so only the Superadmin can today. No code written.
- How we work (owner, 19.12.2026): when the owner reports a problem, first find out what is
  really happening and say so. If the system is right, say it plainly and change nothing;
  separate real bugs from "could be shown differently", and don't mark a change as
  recommended without a real reason.
- Domain: the owner bought `matematikamarkazi.uz` at ahost; the app goes on
  `crm.matematikamarkazi.uz` (Railway custom domain on `web`, CNAME + TXT at ahost,
  `DJANGO_ALLOWED_HOSTS` / `DJANGO_CSRF_TRUSTED_ORIGINS` set). Working since 29.11.

## Waiting for the owner

1. The ~50 book payments that went to a monthly fee: the owner fixes them by hand (storno,
   then take again with "Kitoblar va boshqa hisoblar"; same method, today). No code needed.
2. The Superadmin keeps Telegram connected (backups go only there).
3. Duplicate students: the owner cleans them up (empty copy: "Kartani o'chirish"; copy in a
   group: "Guruhdan chiqish" dated its first day, then "Takror deb belgilash").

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
   that existed before), then FIRST run this branch's `backup_to_telegram --before-migrate`
   with `config.settings.prod` and a dummy `TELEGRAM_BOT_TOKEN` on that old database (it must
   fail only at sending to Telegram, never with a database error: on 05.12.2026 it crashed the
   deploy because new code read a table the migration hadn't made yet), then run this
   branch's `migrate` with `config.settings.prod`, compare.
   Only Django's own tables (auth_permission, django_content_type, django_migrations) may
   change. Drop the database and the worktree after.
3. `git push origin HEAD:main` only as a fast-forward.
4. After every push, check that GitHub CI is green
   (`gh api "repos/Akooo1/math_cntr_crm/actions/runs?head_sha=<sha>"`). CI was red from
   25.11 to 25.12.2026 unnoticed: the runner's pg_dump was older than the database. CI now
   installs the PostgreSQL 18 client tools, as the server image does.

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
