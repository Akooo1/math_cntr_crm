# CLAUDE.md — Matematika Markazi operations platform

Read `docs/HANDOFF.md` first (current state, what waits for the owner, how we work), then `docs/SPEC.md` before any work. It is the source of truth for scope, data model and business rules. This file holds the conventions every session and every future module must follow.

## Project status

- Module 1 (CRM + students + billing), built in phases 0–5. Each phase ends with a stop: report what was built, how to run it and what to check, then **wait for the owner's approval** before starting the next phase.
- Current phase: **§19–§44 released to `main`** (latest: §44 a student's full attendance by month; §43 cancellations lower Kirim in the Kassa; §42 expenses by the Direktor only, teachers' students report, salaries by branch). Waiting for the owner's next request. Production never has the demo app (`config/settings/prod.py`). Update this line and `docs/HANDOFF.md` at the end of each phase.

## Ask the owner before

- adding any paid service or external API (including off-site backup storage)
- changing the data model after it is approved (new tables or columns in an existing module, changed constraints or semantics)
- deleting files or data
- deciding any money rule not covered by `docs/SPEC.md` section 6 or 9. Do not guess. Ask.

## Stack

Python 3.12, Django 5.2 LTS, PostgreSQL 17, Django templates + HTMX 2 + Alpine.js 3 + Tailwind CSS 4 (standalone CLI, no Node at runtime), openpyxl, supercronic, gunicorn, Caddy, uv, pytest + pytest-django + factory_boy, import-linter. Deployed with Docker Compose.

## Commands

```bash
docker compose up                              # full local stack; seeds demo data on an empty DB
uv run pytest                                  # all tests (needs PostgreSQL; POSTGRES_* env vars)
uv run pytest apps/billing                     # one module
uv run lint-imports                            # module layer contracts (.importlinter)
uv run ruff check . && uv run ruff format .    # lint + format
uv run python manage.py makemigrations --check --dry-run
scripts/i18n.sh                                # extract UI strings into locale/uz/.../django.po + compile
scripts/i18n.sh --check                        # CI: fail if strings changed and were not extracted
uv run python manage.py seed_demo              # demo data (apps/demo), idempotent
npm run build:css                              # Tailwind -> static/dist/app.css; COMMIT the result (a test and CI check it)
```

## Layout and module boundaries

```
config/   apps/{core,accounts,settings,crm,students,staff,billing,alerts,reports,salaries,telegram,store,expenses,demo}/   templates/   static/   locale/   scripts/   docs/   tests/
```

`apps/demo` holds the demo seed command only; it sits above every module and nothing imports it.

Dependency direction (enforced by `.importlinter`; CI fails on violations):

```
core ← accounts ← settings ← crm, students, staff ;  students ← billing ← alerts ← reports, salaries, telegram, store ← expenses ;  crm ← alerts ;  staff ← telegram ;  crm → students
```

- Import another module only through `services`, `selectors`, `events`, or `models` (models only for FK targets and types).
- A lower module never imports a higher one. To trigger behavior upward, publish a domain event (`events.py`) and let the higher module subscribe (`handlers.py`).
- `reports` never writes.
- The `settings` app has the label `center_settings`. Don't confuse it with `django.conf.settings`.

Inside a module:

- `domain/`: pure functions, no Django imports. All money math lives here.
- `services/`: the **only** code that writes. Each service checks the permission, runs in `transaction.atomic()`, takes the needed locks, validates, writes, calls `core.audit.record(...)` and publishes events.
- `selectors.py`: reads. Each selector takes `user` and starts from `scoped_queryset(...)`.
- `policies.py`: permission rules.
- `views.py` stays thin: parse input, call one service or selector, render. No business rules in views, forms or templates.
- `registry.py`: nav items, settings sections, dashboard widgets, reports, enrollment extensions. Registered in `AppConfig.ready()`.

## Money rules (non-negotiable)

- Amounts are **whole so'm in `bigint`**. Never use `float` or `Decimal` for stored money. Ratios (proration, percents) are computed with integers or `fractions.Fraction` and rounded with `billing.domain.rounding.round_amount()`. Nowhere else.
- Percents are stored in **basis points** (10% = 1000).
- The ledger is **append-only**: charges, charge discounts, charge adjustments, payments, cash day closes and the audit log are never UPDATEd or DELETEd. A PostgreSQL trigger enforces this. Corrections are new rows (adjustment, reversal, refund) with a reason. One owner-approved exception (SPEC §30): the Ega may mark a payment `deleted` (who/when/why, its cash day open); the row stays, and every reader must use only `status = confirmed`.
- **The balance is never stored.** It is always computed from the ledger (`billing_student_balance` view / `billing.selectors.balance`). Never add a balance column.
- `billing_allocation` is a derived cache. Only `billing.services.allocation.rebuild_for_student()` writes it, under a row lock on the student.
- Price rows are immutable. A price change is a new row with `effective_from`. Issued charges copy the price and never change when prices change.
- Any amount that differs from the system's suggestion requires a reason. Store both `suggested_amount` and the final amount.
- Reversals and refunds are Direktor only. A closed cash day accepts no new payment, reversal or refund dated that day. This is enforced in the service **and** by a trigger.
- Every billing change ships with tests. Billing coverage stays ≥ 95%.

## Dates, time, phones

- `TIME_ZONE = "Asia/Tashkent"`, `USE_TZ = True`. Business dates are `date` columns. Use `core.dates.today()` and `core.dates.now()`. Never call `date.today()`, `datetime.now()` or `timezone.now().date()` directly.
- Display: dates as `DD.MM.YYYY` (`|sana`), date-times as `DD.MM.YYYY HH:MM`. Inputs accept `DD.MM.YYYY`.
- Phones are stored as E.164 `+998XXXXXXXXX`. Normalize with `core.phone.normalize()`. Display `+998 90 123 45 67` (`|telefon`).

## UI text and i18n

- **No hard-coded user-visible text.** Use `{% translate %}`, `{% blocktranslate %}`, `gettext_lazy` and `ngettext`. This includes form errors, messages, emails, Excel headers and receipt text.
- Import gettext only as `_` or by its full name (`gettext`, `gettext_lazy`). `makemessages` can't see aliases like `_l` or `_t`, so their strings silently stay English. A test enforces this. Never put a translatable string inside an f-string.
- Only active language: `uz` (Uzbek, Latin). Code, comments, identifiers and msgids are English. Every msgid must have an Uzbek msgstr. No English may reach the UI (CI checks this).
- The apostrophe in o', g' and the tutuq belgisi is the ASCII `'`. Search must treat `' ‘ ’ ʻ ʼ` as equal.
- Money display: `|som` → `1 250 000 so'm` (narrow no-break space U+202F between groups). Amount inputs format with spaces while typing.
- Mobile first: every screen must work at 360 px width. Lists are cards on phones and tables at `md:` and up. Primary actions are reachable with a thumb.

### Glossary (use these exact Uzbek terms)

| Concept | Uzbek |
|---|---|
| Branch | Filial |
| Student | O'quvchi |
| Group | Guruh |
| Course | Kurs |
| Teacher | O'qituvchi |
| Lead | Lid |
| Trial lesson | Sinov darsi |
| Payment | To'lov |
| Debt | Qarzdorlik (list: Qarzdorlar) |
| Discount | Chegirma |
| Attendance | Davomat (present: Keldi, absent: Kelmadi) |
| Cash desk / cash report | Kassa / Kassa hisoboti; close day: Kunni yopish |
| Charge | Hisoblangan (to'lov) |
| Monthly fee | Oylik to'lov |
| Installments / part | Bo'lib to'lash / To'lov qismi |
| Credit (overpayment) | Avans |
| Balance | Balans |
| Receipt | Chek |
| Reversal | Bekor qilish (storno) |
| Refund | Pul qaytarish |
| Enroll / move / freeze / leave | Guruhga qo'shish / Boshqa guruhga o'tkazish / Muzlatish / Guruhdan chiqish |
| Room | Xona |
| Schedule / lesson | Dars jadvali / Dars |
| Lead stages | Yangi, Bog'lanildi, Sinov darsiga yozildi, Sinov darsiga keldi, O'qishga yozildi, Rad etdi |
| Refusal reason | Rad etish sababi |
| Source | Manba |
| Follow-up task | Vazifa (my tasks: Mening vazifalarim; overdue: Muddati o'tgan) |
| Lead (single) / manager / assignee | Lid / Menejer / Mas'ul |
| Pipeline board | Doska |
| Convert to student | O'quvchiga aylantirish |
| Next follow-up | Keyingi bog'lanish |
| Today's lessons / my groups | Bugungi darslar / Mening guruhlarim |
| Awaiting enrollment | Guruhga qo'shilishi kutilmoqda |
| Over capacity | Sig'imdan oshirish |
| Seats | O'rinlar |
| Import / template | Import / Namuna |
| Studying / left (student status) | O'qiyapti / Ketgan |
| Charges (list) / suggested | Hisoblanganlar / Taklif |
| Recalculate / confirm | Qayta hisoblash / Tasdiqlash |
| Take payment | To'lov qabul qilish |
| Paid / owes / payment expected (manager badge) | To'lagan / Qarzi bor / To'lov kutilmoqda |
| Opening balance | Boshlang'ich qoldiq |
| Additional charge | Qo'shimcha hisob |
| Settings | Sozlamalar |
| Reports / dashboard | Hisobotlar / Bosh sahifa |
| Audit log | Harakatlar jurnali |
| Roles | Direktor, Filial administratori, Sotuv menejeri, O'qituvchi |
| Payment methods | Naqd, Terminal (karta), Bank o'tkazmasi |
| Export to Excel | Excel'ga yuklash |
| Collected (money in, net of reversals and refunds) | Tushum |
| Difference | Farq |
| Conversion (lead → student) | Konversiya |
| Unpaid now / overdue now | Hozir to'lanmagan / Hozir muddati o'tgan |
| Salary / my salary | Maosh / Maoshim |
| Salary sheet | Maosh varaqasi |
| Teacher rate / share | Stavka / O'qituvchi ulushi |
| Bonus / deduction / carry-over | Mukofot / Ushlab qolish / O'tgan oydan qoldiq |
| Correction (salary) | Tuzatish |
| Close the month (salaries) | Oyni yopish |
| Pay out / paid out | Maoshni berish / Berildi |
| Staff attendance / I'm here | Xodimlar davomati / Keldim |
| On time / late / not yet / day off | Vaqtida / Kechikdi / Hali kelmadi / Dam olish kuni |
| Start time / workdays | Ish boshlanishi / Ish kunlari |
| Branch location / radius | Filial joylashuvi / Radius |
| Notification queue | Bildirishnomalar navbati |
| Telegram bot / connected | Telegram bot / Ulangan |
| Debt reminder / morning summary | Qarz eslatmasi / Ertalabki hisobot |
| Daily warnings (Telegram, SPEC §34) | Kunlik ogohlantirishlar |
| Share phone number | Telefon raqamni yuborish |
| Message to parents / message templates | Ota-onalarga xabar / Xabar shablonlari |
| Preview / send | Ko'rib chiqish / Yuborish |
| Sales / sell screen / sell (button) | Savdo / Savdo / Sotish |
| Today's sales / sales journal | Bugungi savdo / Savdo jurnali |
| Product / products | Mahsulot / Mahsulotlar |
| Book / give a book / give books to a group | Kitob / Kitob berish / Guruhga kitob berish |
| Stock (warehouse) / stock received / on hand / sold | Ombor / Kirim / Qoldiq / Sotildi |
| Stock correction | Tuzatish |
| Low stock / out of stock / low-stock threshold | Kam qoldi / Tugagan / Minimal qoldiq |
| Quantity | Soni |
| Purchase cost / margin | Xarid narxi / Foyda |
| Sales amount (store revenue) | Savdo summasi |
| Pay now / pay later | Hozir to'lash / Keyin to'lash |
| Book payment deadline (days) | Kitob uchun to'lov muddati (kun) |
| Students' payments (Kassa subtotal) | O'quvchilar to'lovlari |
| Search / search results | Qidirish / Qidiruv natijalari |
| Theme: light / dark / system / sky | Ko'rinish: Yorug' / Qorong'i / Tizim / Osmon |
| Total (list header sum) | Jami |
| Clear filters | Filtrlarni tozalash |
| More actions (overflow menu) | Boshqa amallar |
| Calendar / choose a date | Taqvim / Sanani tanlang |
| Just now / N minutes ago / N hours ago / yesterday / N days ago | hozirgina / N daqiqa oldin / N soat oldin / kecha / N kun oldin |
| Saving… | Saqlanmoqda… |
| Collapse menu (sidebar) | Menyuni yig'ish |
| Undo (toast button; not a money reversal) | Ortga qaytarish |
| Everyone came (attendance) | Hammasi keldi |
| Payment received (success screen) / take another payment | To'lov qabul qilindi / Yana to'lov qabul qilish |
| Warnings (early-warning tasks) / missed lessons | Ogohlantirishlar / Darsga kelmaganlar |
| Leave reason(s) / why students leave (report) | Ketish sababi (sabablari) / O'quvchilar nega ketadi |
| Expenses / expense categories / new expense | Xarajatlar / Xarajat turlari / Yangi xarajat |
| Whole center (center-wide) / share of center-wide costs | Butun markaz / Umumiy xarajatlardan ulushi |
| Branch profit / profit | Filial foydasi / Foyda |
| Fixed salary (staff) / staff salaries | Belgilangan maosh / Xodimlar maoshi |
| Parent menu (bot) / next payment / next lesson | Menyu / Keyingi to'lov / Keyingi dars |
| Extra permissions (per person) / from the lesson schedule | Qo'shimcha ruxsatlar / Dars jadvalidan |
| Database backup (nightly / before an update) | Zaxira nusxa (kechki / yangilanishdan oldin) |
| Owner (above Direktor; replaced by Superadmin, §33) | Ega |
| Superadmin (role above Direktors) / rights taken away | Superadmin / Olib qo'yilgan ruxsatlar |
| Reopen the day (Kassa) | Kunni qayta ochish |
| Salary advance (not a student's Avans) / still to pay | Maosh avansi / Berilishi kerak |
| Already registered / add anyway | Allaqachon ro'yxatdan o'tgan / Baribir qo'shish |
| Product category / like books | Mahsulot turi (turlari) / Kitob kabi |
| What was done (closing a task) | Nima qilindi |
| Which course is it for (payment) / oldest debt first | Qaysi kurs uchun / Eng eski qarzdan |
| Full (fill a course's unpaid amount) / by course (receipt) | To'liq / Kurslar bo'yicha |
| For your information (warnings) / I've read it / read by | Ma'lumot uchun / Tanishdim / Tanishdi |
| Delete completely (owner, a payment) / deleted | Butunlay o'chirish / O'chirilgan |
| Money in the Kassa / cash in / cash out / left (Kassa page) | Kassadagi pul / Kirim / Chiqim / Qoldiq |
| Moved students (report) / rest of the month (after a move) / keep the discount | Boshqa guruhga o'tkazilganlar / Oyning qolgan qismi / Chegirmani saqlash |
| Books and other charges (payment row, SPEC §35) | Kitoblar va boshqa hisoblar |
| Course payments / book payments / Kassa sections (SPEC §40) / part of the receipt | Kurs to'lovlari / Kitob to'lovlari / Kassa bo'limlari / chekning bir qismi |
| Teachers' students (report) / at the start of the month / joined / went away / at the end of the month (SPEC §42) | O'qituvchilarning o'quvchilari / Oy boshida / Qo'shildi / Ketdi / Oy oxirida |
| By branch (salaries, SPEC §42) / teachers who work in several branches | Filiallar bo'yicha / Bir nechta filialda ishlaydigan o'qituvchilar |
| Delete the card / mark as a duplicate / the real card / not a duplicate (SPEC §36) | Kartani o'chirish / Takror deb belgilash / Asl karta / Takror emas |

Add new terms here before using them in the UI.

## Building blocks that already exist (use them, don't re-invent)

- `core.permissions`: `register_permission` (`owner_only=True`: only the Superadmin has it, every
  Direktor while nobody is the Superadmin; `grantable=True`: the Direktor may give it to
  individual people in Sozlamalar → Foydalanuvchilar; `has_perm` = Superadmin (every Direktor
  right), else not taken away (`denied_permissions`, SPEC §33) and role or grant),
  `is_superadmin`, `system_reader()` (whose scope scheduled jobs read with),
  `user.all_branches` (not "is Direktor": a Direktor can be limited to branches),
  `has_perm`, `require_perm`, `perm_required` (view decorator), `scope_by_branch`,
  `ensure_branch_access` (404), `accessible_branch_ids`. `SettingsSection.permission` guards
  each Sozlamalar page.
- `core.day_plans`: `register_day_start_provider` / `day_starts` — when a person is expected
  on a day (students provides teachers' first lesson; staff uses it for "Keldim").
  `request.branch_filter` is the branch picked in the top-bar switcher (None = all). Every
  list, widget and form choice list passes it to its selector; a page that works on one
  branch reads `?filial=` (which also sets the switcher). `tests/test_branch_switcher.py`
  sweeps every page for other-branch data.
- `core.audit.record(...)` / `core.audit.snapshot(obj)`; `core.crud.save_form` / `set_active`
  for audited reference-data writes.
- `core.events.DomainEvent`, `publish`, `subscribe` (+ outbox).
- `core.registry.registry.add_nav(NavItem(...))`, `.add_widget(DashboardWidget(...))`,
  `.add_profile_panel(ProfilePanel(...))` (a block on the Profil page; context returns None to hide).
- `core.settings_panel.SettingsSection` + `register_section` — a new Sozlamalar page is a
  subclass registered in the module's `ready()`; see `apps/billing/sections.py`.
- `core.system_settings.register_setting(SettingDef(...))` / `get_setting(key)` — typed
  settings that appear automatically in Sozlamalar → Umumiy sozlamalar.
- `core.forms`: `StyledForm`, `StyledModelForm`, `MoneyField`, `PhoneField`, `UzDateField`,
  `UzTimeField` (24-hour text input; never `<input type="time">`, it shows AM/PM).
- `students.services`: `register_enrollment_extension` (billing's hook into enroll / move /
  freeze / unfreeze / leave), `register_profile_panel`, `register_list_badge`,
  `register_list_action` (round quick-action buttons on phone student cards: call, take
  payment, message parents), `register_import_kind`, `register_duplicate_check` (§36). Billing uses these in phase 4; don't edit the students module.
- `NavItem.role_priority` orders the phone bottom bar per role.
- `billing.services.monthly.side_lines()`: the one engine that says what a month costs for an
  enrollment (lessons in window minus freezes, minus cancelled lessons, discounts). Joining,
  leaving, freezing, moving and the monthly job all use it. Don't write a second one.
- `billing.services.ledger.create_charge()` / `adjust()`: the only ways to write money rows.
  `billing.services.allocation.rebuild_for_student()` after any change (they do it for you).
- `core.audit_display.register_labels({...})`: Uzbek labels for custom audit keys. A test
  fails if a model field would show up in the audit log without an Uzbek label.
- Template builtins (no `{% load %}` needed): `i18n`, `|som`, `|raqam`, `|sana`, `|sana_vaqt`,
  `|telefon`, `user|can:"perm.code"`, `{% icon "name" %}`, `{% field form.x %}`.
- `billing.domain.rounding.round_amount` — the only money rounding function (other modules:
  `billing.services.round_amount`).
- `billing.services.cash.register_cash_source(CashSource(...))`: money that isn't a student
  payment (e.g. store sales) in Kassa hisoboti and Kunni yopish. Cash writes call
  `billing.services.cash.lock_day(branch_id, day)` before checking
  `billing.selectors.is_day_closed`. See `docs/modules/store.md`.
- `core.reports.register_report(ReportDef(...))`: a report with period and branch filters,
  phone cards, desktop table and Excel export for free. See `docs/modules/reports.md`.
- `billing.services.percent_of(amount, basis_points)`: a share of an amount, rounded with the
  one money rounding function. Salaries use it.
- `core.excel.workbook(title, headers, rows, kinds, totals)` / `core.excel.response(...)`:
  every Excel export. Money stays numeric with a so'm number format.
- `static/js/app.js`: `<form data-confirm="...">` asks before submitting; `[data-geolocate]`
  reads the phone's GPS; `window.mmToast({text, kind, undo})` shows a toast from JS (with an
  optional "Ortga qaytarish" button); `[data-mark-all]` marks unmarked attendance rows. Never put translated text inside inline JavaScript: Uzbek
  apostrophes break the quotes. Pass it in a `data-` attribute instead.
- **Look and brand** (the owner's lime/black reference): light grey canvas, light cards with
  large radii and a cut-out top-right corner holding a round "open" button, pill buttons
  (primary = black, its leading icon in a soft circle), round icon buttons, a column of round
  icons as the sidebar (labels beside them; collapsible), a black schedule bar and black phone
  tab bar, lime highlight tiles. Accents: black `#000` (primary; lime in the dark theme), lime
  `#b9ff66` (= `sky-400`; `assets/app.css` redefines the whole `sky` scale as a lime scale, so
  `sky-*` means brand and its darker steps are readable text), cyan `#66ffed`, red `#f04949`.
  Use accents only through classes (`.btn-primary`, `.tile-*`, `.delta-*`, `.sched`). Charts:
  violet (charged) and green (collected), validated for colour-blind readers. Font: Urbanist
  (self-hosted, `static/vendor/fonts/urbanist`; U+202F patched to the space width so money
  stays readable). The center's name keeps the logo's own colours and Montserrat
  (`templates/components/brand_name.html`, `.brand-name`). Logo files: `static/brand/mark.svg`
  (the symbol), `logo.png` (symbol + name), `favicon-32.png`, `apple-touch-icon.png`,
  `icon-512.png` (e.g. the Telegram bot photo).
- URLs and slugs are Uzbek (`/sozlamalar/`, `/kirish/`); code identifiers stay English.

### UI kit (every screen uses these; see `assets/app.css` and `templates/base.html`)

- **Page pattern** (`base.html` blocks): `breadcrumbs` (plain `<a>` links; separators are CSS),
  `heading` (the page title, an `h1`), `count` (defaults to the list count from `totals`;
  detail pages put a status badge here), `menu` (secondary actions as
  `<a class="menu-item" role="menuitem">`; the "…" button appears only when it has items),
  `primary` (ONE `btn-primary` with icon + `<span>label</span>`; on phones it floats above the
  bottom bar in thumb reach). Don't render page titles or back links inside `content`.
- **List totals**: `core.listing.totals(everything, shown, amount=..)` → pass as `totals`;
  the header shows `248`, or `25 / 248` when a filter hides rows, and `Jami: … so'm` for money
  lists (sum of all shown rows, every page). `listing.paginate(request, qs)` → `page, query`
  for `components/pagination.html` ("1–25 / 248", 25 per page). `listing.sort_queryset()` /
  `sort_rows()` + `{% include "components/sort_th.html" with key=.. label=_("..") %}` for
  sortable columns (`?tartib=-key`). `listing.active_filters(request, [...])` says whether the
  user filtered. Every new list gets a totals test (see `tests/test_list_totals.py`).
- **Themes**: never write `dark:` classes, `bg-white` or `text-white`. Use `bg-canvas` (page),
  `bg-surface` (cards), `bg-surface-2` (table heads, hover), `border-line`, `text-fg`,
  `text-muted`, and the slate/sky/rose/emerald/amber/violet scales, which are mirrored for dark
  mode. Solid fills only through `.btn-primary`, `.btn-danger`, `.btn-success`, `.tile-*`,
  `.sched`. Charts use `var(--color-chart-1/2)`. `tests/test_ui_tokens.py` fails
  on other hues and on any text colour below WCAG AA in either theme.
- **Sky theme** ("Osmon", SPEC §37): `<html data-skin="sky">` on the light theme; a sky picture
  (`static/img/sky.webp`, made by `scripts/make_sky.py`) and liquid-glass panels. Text must
  never sit on the bare picture: anything new that puts text straight on the page (outside a
  `.card`) needs a glass background in the "Sky theme" block of `assets/app.css`. The contrast
  test checks the Sky theme too (white glass over the picture's darkest pixel). Bars and
  buttons use the clearer `--glass-clear` (SPEC §41) with `--color-muted` set to
  `--sky-clear-muted`; `static/js/glass.js` bends panel rims in Chromium. Never put a
  `backdrop-filter` on an element that contains a `position: fixed` one (it traps it).
- **Components** (CSS classes): `btn-primary | btn-secondary | btn-ghost | btn-danger |
  btn-danger-soft | btn-success` (+ `btn-icon` for square icon buttons; all ≥ 44 px), `input`,
  `label`, `check`, `card`, `badge`, `chip` / `chip-row` (filters; mark the active one with
  `aria-current="page"`), `seg` / `seg-item[aria-pressed]` (segmented control), `table-scroll`
  + `table-head` / `table-cell` / `table-foot` (sticky header), `form-actions` (form buttons;
  sticky above the bottom bar on phones), `count-pill`, `link`, `kbd`, `menu` / `menu-item`,
  `card-head` + `card-title` + `arrow-dot` (card title with a round "open" arrow),
  `tile tile-lime|tile-cyan|tile-ink|tile-white` + `tile-num` / `tile-sub` / `tile-note`
  (headline tiles; inside lime/cyan/ink never use slate/rose text classes), `notch-wrap` +
  `notch` + `notch-btn` (the cut-out corner: `<a class="notch-wrap"><div class="card notch">…
  </div><span class="arrow-dot notch-btn">…</span></a>`), `stat` + `stat-icon` / `stat-num` /
  `stat-label`, `big-num`, `delta delta-up|delta-down` (change badges), `sched` (today's
  schedule bar), `icon-dot` (round icon button). Active chips are white pills.
- **Empty states**: `{% include "components/empty.html" with icon=".." title=_("..") text=_("..")
  url=.. label=_("..") reset=.. %}` — always offer the next action (or "clear filters").
- **Messages** are toasts automatically (`components/messages.html`); just use
  `django.contrib.messages`. Inline form errors stay in the form. For an action that is safe to
  reverse (never money), `core.ui.undo_message(request, text, undo_path)` adds an "Ortga
  qaytarish" button that POSTs to `undo_path`.
- **Motion** (`assets/app.css`, "Motion"): page cross-fade (View Transitions), cards rise in on
  first paint, chart bars grow, the payment check draws itself, htmx targets shimmer while
  loading. Keep new animations ≤ 300 ms; reduced-motion users get none.
- **Forms**: every POST form disables its buttons and shows a spinner on submit (no double
  payments); the pressed button's `name=value` is still sent. Opt out with `data-no-busy`.
  `data-confirm` works on the `<form>` or on a single submit `<button>`. `data-autosubmit`
  submits on change. Date inputs (`data-mask="date"`) get the calendar popover automatically.
- **Time**: `{% relative_time dt %}` for activity feeds ("2 soat oldin", exact time on hover).
  The top-bar clock and the calendar read their Uzbek names from `ui_i18n`
  (`core.context_processors.ui_strings`); add JS strings there, never inline.
- **Global search** (Ctrl+K, `/qidiruv/`): a module adds results with
  `core.global_search.register_search_provider(SearchProvider(key, label, icon, permission,
  search_fn, order))` in its `registry.py`; `search_fn(request, query, limit)` must start from
  the module's scoped selectors and return `SearchHit`s.

## Security and permissions

- Enforce role and branch scope on the server, in services and selectors. Hiding a button is never the protection.
- An object outside the user's scope returns 404.
- Roles: Superadmin (SPEC §33) above Direktor, Filial administratori, Sotuv menejeri,
  O'qituvchi. Never test `role == Direktor` to mean "sees every branch": use
  `accessible_branch_ids()` / `user.all_branches`. The permission matrix has a Superadmin
  column (same as the Direktor's).
- Financial fields never reach Sotuv menejeri (only the derived `payment_status`) or O'qituvchi (nothing), with owner-approved exceptions: a teacher sees their own salary sheet (students' payments to their groups and their share), and administrators and sales managers see their own salary sheet (fixed pay, bonuses; no student data). See SPEC §13, §20.
- Every new URL must be added to `tests/test_permission_matrix.py` with the expected result for all four roles, in and out of branch. CI fails on unlisted URLs.
- Django admin is dev-only. Never expose it in production.
- Never commit secrets. `.env` is git-ignored, and `.env.example` documents the variables.

## Audit

Call `core.audit.record(actor, action, obj, before, after, branch, reason)` inside the same transaction as the change, for every financial action, settings change, user or role change, and enrollment lifecycle action. Action names are `<module>.<entity>.<verb>`, e.g. `billing.payment.reverse`.

## Tests

- pytest. Pure `domain/` tests need no DB. Integration tests run on real PostgreSQL (never SQLite).
- Required for billing: monthly generation (idempotent), proration, installment schedules, discounts, FIFO allocation, reversals and refunds, the daily-close lock, ledger immutability triggers, receipt numbering under concurrency.
- Use factories (`tests/factories/` or `apps/<m>/tests/factories.py`), not fixtures with hard-coded IDs.
- Tests freeze the clock through `core.dates` helpers (time-machine), always in Asia/Tashkent.

## Migrations and data model

- One migration per logical change, with a readable name. Never edit an applied migration.
- Every money column gets a `CHECK` constraint. Every reference has `on_delete=PROTECT` unless SPEC says otherwise.
- Changes to the approved model in `docs/SPEC.md` §5 need the owner's approval first. Update SPEC in the same commit.

## Git

- Small commits with imperative messages. Each phase ends with a commit, a push, and an updated "Current phase" line above.
- Develop on the session's designated branch. Never force-push shared branches.

## Adding a new module (checklist)

1. Create `apps/<name>/` with the standard layout (`domain/`, `services/`, `selectors.py`, `policies.py`, `events.py`, `handlers.py`, `registry.py`, `views.py`, `urls.py`, `templates/<name>/`, `tests/`).
2. Add it to `INSTALLED_APPS` and its contract to `.importlinter`. Depend only on lower modules' public interfaces.
3. Declare permissions and role defaults in the permission registry. Register nav items, settings sections, dashboard widgets and reports in `AppConfig.ready()`.
4. Integrate through events and registries. Do **not** edit module 1 code to make room for the new module. If an extension point is missing, propose adding one to `core` and get approval.
5. Payment providers (Click, Payme, Uzum): implement `billing.providers.base.PaymentProvider`, register them, add a `billing_payment_method` row with `included_in_cash_close = false`, and verify webhooks before marking a payment `confirmed`.
6. Add Uzbek translations for all new strings, add URLs to the permission matrix, audit all writes, and write tests.
7. Write `docs/modules/<name>.md` (tables, events published and consumed, permissions, settings) and link it from SPEC.
