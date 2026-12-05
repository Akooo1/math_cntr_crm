"""Demo data. Phase 1 content: branches, staff for every role, rooms, courses, prices,
installment templates and discount types. Later phases extend this command.

Safe to run twice: it does nothing when demo users already exist.
"""

import datetime as dt
import random

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.billing import services as billing
from apps.billing.models import (
    ChargeNet,
    DiscountType,
    InstallmentTemplate,
    InstallmentTemplatePart,
    Payment,
    PaymentMethod,
    Price,
)
from apps.core import dates
from apps.core.roles import Role
from apps.core.system_settings import get_setting, set_settings
from apps.crm import services as crm_services
from apps.crm.models import Lead, LeadSource, LeadStage, RefusalReason, TrialLesson
from apps.settings.models import Branch, Course, Room, UserBranch
from apps.students import selectors as student_selectors
from apps.students import services as student_services
from apps.students.models import Attendance, Enrollment, Group, Lesson, Student

DEMO_PASSWORD = "demo12345"

USERS = [
    # phone, name, role, branch index (None = director)
    ("+998900000001", "Dilnoza Karimova", Role.DIRECTOR, None),
    ("+998900000011", "Aziza Yusupova", Role.BRANCH_ADMIN, 0),
    ("+998900000012", "Sardor Rahimov", Role.SALES_MANAGER, 0),
    ("+998900000013", "Nodir Tursunov", Role.TEACHER, 0),
    ("+998900000014", "Malika Ergasheva", Role.TEACHER, 0),
    ("+998900000021", "Bekzod Aliyev", Role.BRANCH_ADMIN, 1),
    ("+998900000022", "Kamola Saidova", Role.SALES_MANAGER, 1),
    ("+998900000023", "Jasur Xolmatov", Role.TEACHER, 1),
    ("+998900000024", "Shahnoza Qodirova", Role.TEACHER, 1),
    ("+998900000002", "Superadmin", Role.SUPERADMIN, None),
]

COURSES = [
    # name, pricing model, months, old price, current price
    ("Matematika 5–6-sinf", "monthly", None, 400_000, 450_000),
    ("Matematika 7–9-sinf", "monthly", None, 450_000, 500_000),
    ("Olimpiada matematikasi", "monthly", None, 600_000, 650_000),
    ("DTM / Abituriyent tayyorlov (9 oy)", "installment", 9, 4_500_000, 4_950_000),
    ("Mental arifmetika (6 oy)", "installment", 6, 2_400_000, 2_700_000),
]


FIRST_NAMES = [
    "Aziz",
    "Bobur",
    "Dilshod",
    "Elyor",
    "Farrux",
    "Jahongir",
    "Javohir",
    "Otabek",
    "Sardor",
    "Shoxrux",
    "Ulug'bek",
    "Asal",
    "Dilnoza",
    "Gulnoza",
    "Kamola",
    "Madina",
    "Malika",
    "Nilufar",
    "Sevara",
    "Shahzoda",
    "Zarina",
    "Mohinur",
    "Ozoda",
    "Sanjar",
    "Temur",
]
LAST_NAMES = [
    "Abdullayev",
    "Aliyev",
    "Karimov",
    "Rahimov",
    "Tursunov",
    "Yusupov",
    "Ergashev",
    "Qodirov",
    "Xolmatov",
    "Saidov",
    "Normatov",
    "Mirzayev",
    "To'xtayev",
    "G'aniyev",
    "Nazarov",
    "Sobirov",
    "Islomov",
    "Hamidov",
]
PARENT_NAMES = ["Anvar", "Bahodir", "Dilfuza", "Gulchehra", "Ravshan", "Shavkat", "Zulfiya"]
NOTES = ["", "", "Onasi qo'ng'iroq qildi", "Kechki guruh kerak", "Instagramdagi reklamadan"]
CALL_NOTES = [
    "Narxni so'radi, o'ylab ko'rishini aytdi",
    "Dars vaqtlarini so'radi",
    "Ota-onasi bilan maslahatlashadi",
    "Sinov darsiga qiziqdi",
]
TASK_TITLES = ["Qayta qo'ng'iroq qilish", "Narxlarni yuborish", "Sinov darsini eslatish"]


class Command(BaseCommand):
    help = "Create demo data (idempotent)."

    LOCAL_HOSTS = {"db", "localhost", "127.0.0.1", "::1", ""}

    def handle(self, *args, **options):
        # Safety: demo data must never reach a real (e.g. Railway) database, even if a local
        # .env points DATABASE_URL at it by mistake.
        from django.conf import settings
        from django.core.management.base import CommandError

        db = settings.DATABASES["default"]
        host = db.get("HOST") or ""
        testing = str(db.get("NAME", "")).startswith("test_")
        if host not in self.LOCAL_HOSTS or not (settings.DEBUG or testing):
            raise CommandError(
                f"Refusing to load demo data: database host {host!r} is not a local one "
                "(or DEBUG is off). Demo data is only for a database on this computer."
            )
        User = get_user_model()
        created = False
        if not User.objects.filter(phone=USERS[0][0]).exists():
            with transaction.atomic():
                self._seed(User)
            created = True
        if not Group.objects.exists():
            with transaction.atomic():
                self._seed_groups(User)
            created = True
        if not Lead.objects.exists():
            with transaction.atomic():
                self._seed_crm(User)
            created = True
        if not Payment.objects.exists():
            with transaction.atomic():
                self._seed_money(User)
            created = True
        from apps.salaries.models import Rate

        if not Rate.objects.exists():
            with transaction.atomic():
                self._seed_salaries(User)
            created = True
        from apps.staff.models import BranchLocation

        if not BranchLocation.objects.exists():
            with transaction.atomic():
                self._seed_staff(User)
            created = True
        from apps.store.models import Product

        if not Product.objects.exists():
            with transaction.atomic():
                self._seed_store(User)
            created = True
        from apps.expenses.models import Expense

        if not Expense.objects.exists():
            with transaction.atomic():
                self._seed_expenses(User)
            created = True
        from apps.settings.models import UserPermissionGrant

        if not UserPermissionGrant.objects.exists():
            with transaction.atomic():
                self._seed_showcase(User)
            created = True
        # Early warnings from the demo attendance, debts and leads (the cron job does this
        # every 15 minutes in production). Idempotent.
        from apps.alerts.services import run_checks

        run_checks()
        if not created:
            self.stdout.write("Demo data already present.")
            return
        self.stdout.write(self.style.SUCCESS("Demo data created."))
        for phone, name, role, _b in USERS:
            self.stdout.write(f"  {phone}  {DEMO_PASSWORD}  {role}  {name}")

    def _seed_showcase(self, User):
        """Examples for the newest features (docs/SPEC.md §19, §22): one administrator with
        an extra Ombor permission, students who left with a reason, missed-lesson streaks
        and new leads nobody has called yet."""
        from apps.crm import services as crm_services
        from apps.settings.models import UserPermissionGrant
        from apps.students.models import LeaveReason

        director = User.objects.get(phone=USERS[0][0])
        today = dates.today()
        now = dates.now()
        # Bekzod (Yunusobod administrator) may record Kirim and import; Aziza may not.
        bekzod = User.objects.get(phone=USERS[5][0])
        for code in ("store.stock.receive", "import.run"):
            UserPermissionGrant.objects.create(user=bekzod, code=code, granted_by=director)
        # Students who left with a reason (for "O'quvchilar nega ketadi").
        reasons = list(LeaveReason.objects.filter(is_active=True).order_by("sort_order"))
        for i, branch in enumerate(Branch.objects.order_by("pk")):
            admin = User.objects.get(phone=USERS[1 + i * 4][0])
            active = list(
                Enrollment.objects.filter(
                    group__branch=branch,
                    status="active",
                    start_date__lte=today - dt.timedelta(days=14),
                ).order_by("pk")
            )
            for n, e in enumerate(active[-3:]):
                student_services.leave(
                    actor=admin,
                    enrollment=e,
                    end_date=today - dt.timedelta(days=2 + n),
                    reason="",
                    leave_reason=reasons[(i * 3 + n) % len(reasons)],
                )
            # Two students missed their last two lessons: a warning "call the parent".
            for e in active[4:6]:
                last_two = list(
                    Attendance.objects.filter(enrollment=e, lesson__date__lt=today)
                    .order_by("-lesson__date", "-lesson__start_time")
                    .values_list("pk", flat=True)[:2]
                )
                Attendance.objects.filter(pk__in=last_two).update(status="absent")
            # Two new leads from this morning that nobody has called yet.
            manager = User.objects.get(phone=USERS[2 + i * 4][0])
            source = LeadSource.objects.filter(is_active=True).first()
            for k in range(2):
                lead = crm_services.create_lead(
                    actor=manager,
                    branch=branch,
                    data={
                        "full_name": f"{LAST_NAMES[k + i]} {FIRST_NAMES[k + 3]}",
                        "phone": f"+99897{7_100_000 + i * 10 + k:07d}",
                        "source": source,
                        "manager": manager,
                    },
                    confirm_duplicate=True,
                )
                Lead.objects.filter(pk=lead.pk).update(created_at=now - dt.timedelta(hours=26 + k))

    def _seed_expenses(self, User):
        """This month's expenses per branch (not from the cash desk, so the demo Kassa stays
        as it is), one center-wide ad budget, and fixed salaries for staff from the open
        salary month."""
        from apps.expenses import services as expenses
        from apps.expenses.models import Category
        from apps.salaries import services as salaries
        from apps.salaries.selectors import open_month

        director = User.objects.get(phone=USERS[0][0])
        today = dates.today()
        cat = {c.name: c for c in Category.objects.all()}
        for i, branch in enumerate(Branch.objects.order_by("pk")):
            for name, amount in (
                ("Ijara", 6_000_000 + i * 1_000_000),
                ("Kommunal to'lovlar", 850_000),
            ):
                expenses.record(
                    actor=director,
                    branch=branch,
                    category=cat[name],
                    amount=amount,
                    spent_on=today.replace(day=1),
                    note="Demo",
                )
        expenses.record(
            actor=director,
            branch=None,
            category=cat["Reklama"],
            amount=2_400_000,
            spent_on=today.replace(day=1),
            note="Instagram",
        )
        month = open_month()
        for phone, _n, role, _b in USERS:
            if role in (Role.BRANCH_ADMIN, Role.SALES_MANAGER):
                salaries.set_staff_pay(
                    actor=director,
                    user=User.objects.get(phone=phone),
                    amount=4_000_000 if role == Role.BRANCH_ADMIN else 3_000_000,
                    effective_from=month,
                )

    def _seed_store(self, User):
        """Books and counter items in both branches: deliveries over the last weeks (one
        without a cost, so the margin shows "—"), sales today, a few books given on account
        and one paid at the desk. 1,5 L water is low in every branch."""
        from apps.store import services as store

        rnd = random.Random(17)
        today = dates.today()
        director = User.objects.get(phone=USERS[0][0])
        catalog = [
            # kind, name, price, threshold, (quantity, cost per unit or None)
            ("item", "0,5 L suv", 3_000, 10, (48, 1_800)),
            ("item", "1 L suv", 5_000, 6, (24, 3_100)),
            ("item", "1,5 L suv", 7_000, 5, (6, None)),
            ("item", "Ruchka", 2_000, 10, (60, 900)),
            ("item", "Daftar 48 varaq", 6_000, 10, (40, 3_500)),
            ("book", "Algebra 7-sinf", 65_000, 5, (30, 42_000)),
            ("book", "Geometriya 7-sinf", 60_000, 5, (25, 39_000)),
            ("book", "DTM matematika to'plami", 120_000, 3, (15, 80_000)),
        ]
        cash = PaymentMethod.objects.get(name="Naqd")
        card = PaymentMethod.objects.get(name="Terminal (karta)")
        products = {}
        for i, (kind, name, price, threshold, (qty, unit)) in enumerate(catalog):
            product = store.create_product(
                actor=director,
                kind=kind,
                name=name,
                price=price,
                effective_from=today - dt.timedelta(days=60),
                low_stock_threshold=threshold,
                sort_order=(i + 1) * 10,
            )
            products[name] = product
            for branch in Branch.objects.filter(is_active=True):
                store.receive_stock(
                    actor=director,
                    branch=branch,
                    product=product,
                    quantity=qty,
                    received_on=today - dt.timedelta(days=rnd.randint(3, 20)),
                    purchase_cost=qty * unit if unit is not None else None,
                    note="Yetkazib beruvchi",
                )
        items = [p for p in products.values() if p.kind == "item"]
        for branch in Branch.objects.filter(is_active=True):
            admin = User.objects.filter(role="branch_admin", branch_links__branch=branch).first()
            seller = admin or director
            for _ in range(6):
                picked = rnd.sample(items, rnd.randint(1, 3))
                lines = [(p, rnd.randint(1, 2)) for p in picked if p.name != "1,5 L suv"]
                if lines:
                    store.sell_items(
                        actor=seller,
                        branch=branch,
                        lines=lines,
                        method=cash if rnd.random() < 0.8 else card,
                    )
            students = list(Student.objects.filter(branch=branch).order_by("pk")[:4])
            book = products["Algebra 7-sinf"]
            for st in students[:3]:
                store.give_book(actor=seller, student=st, product=book)
            if len(students) > 3:
                store.give_book(
                    actor=seller,
                    student=students[3],
                    product=products["Geometriya 7-sinf"],
                    method=cash,
                )

    def _seed_staff(self, User):
        """Branch locations, work hours, and arrivals for the past two weeks (made-up
        coordinates near the real districts). Today stays open so "Keldim" can be tried."""
        from django.utils import timezone

        from apps.staff import services as staff
        from apps.staff.domain import rules
        from apps.staff.models import CheckIn

        director = User.objects.get(phone=USERS[0][0])
        spots = {
            "Chilonzor filiali": (41.275600, 69.203400),
            "Yunusobod filiali": (41.365000, 69.287000),
        }
        locs = {}
        for branch in Branch.objects.filter(name__in=spots):
            lat, lon = spots[branch.name]
            staff.save_location(
                actor=director, branch=branch, latitude=lat, longitude=lon, radius_m=200
            )
            locs[branch.pk] = (lat, lon)
        starts = {Role.BRANCH_ADMIN: dt.time(9, 0), Role.SALES_MANAGER: dt.time(9, 30)}
        rnd = random.Random(7)
        today = dates.today()
        grace = get_setting("staff.grace_minutes")
        from apps.staff import selectors as staff_selectors

        top = (Role.DIRECTOR, Role.SUPERADMIN)
        for user in User.objects.exclude(role__in=top).filter(is_active=True):
            teacher = user.role == Role.TEACHER  # teachers: expected at their first lesson
            if not teacher:
                staff.save_schedule(
                    actor=director,
                    user=user,
                    start_time=starts[user.role],
                    workdays=[1, 2, 3, 4, 5, 6],
                )
            branch_id = user.branch_ids[0]
            lat, lon = locs[branch_id]
            for back in range(14, 0, -1):
                day = today - dt.timedelta(days=back)
                start = staff_selectors.expected_start(user, day) if teacher else starts[user.role]
                if start is None or (not teacher and day.isoweekday() == 7):
                    continue  # no lessons / Sunday
                if rnd.random() < 0.08:
                    continue  # a missed day
                minutes = (
                    start.hour * 60 + start.minute + rnd.choice([-20, -12, -8, -5, 0, 4, 18, 35])
                )
                arrived = dt.time(minutes // 60, minutes % 60)
                dlat = rnd.uniform(-0.0008, 0.0008)
                CheckIn.objects.create(
                    user=user,
                    branch_id=branch_id,
                    date=day,
                    checked_in_at=timezone.make_aware(dt.datetime.combine(day, arrived)),
                    source=CheckIn.Source.GPS,
                    latitude=lat + dlat,
                    longitude=lon,
                    accuracy_m=rnd.randint(8, 40),
                    distance_m=rules.distance_m(lat, lon, lat + dlat, lon),
                    expected_start=start,
                    late_minutes=rules.late_minutes(start, arrived, grace),
                    created_by=user,
                )

    def _seed_salaries(self, User):
        """Salaries from the first month with payments: one owner-teacher at 65%, past
        months closed, all but the last one paid out, a bonus in the current month."""
        from apps.core.datemath import add_months, month_start
        from apps.salaries import selectors as salary_selectors
        from apps.salaries import services as salaries
        from apps.salaries.selectors import open_month

        director = User.objects.get(phone=USERS[0][0])
        first = Payment.objects.order_by("paid_on").first()
        today = dates.today()
        start = month_start(first.paid_on if first else today)
        set_settings({"salaries.start_month": start.year * 100 + start.month}, actor=director)
        teachers = list(User.objects.filter(role="teacher").order_by("phone"))
        if not teachers:
            return
        salaries.add_rate(
            actor=director,
            teacher=teachers[0],
            rate_bp=6500,
            effective_from=start,
            reason="Ta'sischi",
        )
        current = month_start(today)
        closed = []
        while open_month() < current:
            m = open_month()
            salaries.close_month(actor=director, month=m)
            closed.append(m)
        # Old months were paid before salaries came out of the Kassa (SPEC §24): like real
        # payouts made before that update, they have no branch and stay outside the Kassa.
        from apps.salaries.models import Month as SalaryMonth
        from apps.salaries.models import Payout

        for m in closed[:-1]:
            pay_day = min(add_months(m, 1) - dt.timedelta(days=1), today)
            for t in teachers:
                sheet = salary_selectors.sheets_for(m, {t.pk})[0]
                if sheet.totals.to_pay > 0 and sheet.payout is None:
                    Payout.objects.create(
                        month=SalaryMonth.objects.get(month=m),
                        teacher=t,
                        amount=sheet.totals.to_pay,
                        paid_on=pay_day,
                        created_by=director,
                    )
        # A salary advance this month, from the first branch's Kassa (the real service).
        from apps.billing.models import PaymentMethod

        for t in teachers:
            try:
                salaries.give_advance(
                    actor=director,
                    person=t,
                    amount=100_000,
                    given_on=today,
                    branch=Branch.objects.order_by("pk").first(),
                    method=PaymentMethod.objects.get(name="Naqd"),
                    note="Oy o'rtasida",
                )
                break
            except ValidationError:
                continue  # earned less than that so far this month
        salaries.add_adjustment(
            actor=director,
            teacher=teachers[-1],
            month=current,
            kind="bonus",
            amount=200_000,
            reason="Olimpiada g'oliblari uchun",
        )

    def _seed_crm(self, User):
        """About 45 leads per the brief: every stage, tasks, trials, a few conversions."""
        rnd = random.Random(42)
        now = dates.now()
        today = dates.today()
        sources = list(LeadSource.objects.filter(is_active=True))
        reasons = list(RefusalReason.objects.filter(is_active=True))
        courses = list(Course.objects.all())
        stages = {s.kind: s for s in LeadStage.objects.exclude(kind="custom")}
        branches = list(Branch.objects.order_by("id"))
        phone_seq = iter(range(1_000_000, 9_999_999, 7_919))
        upcoming = {}
        for lesson in Lesson.objects.filter(
            date__gte=today, date__lte=today + dt.timedelta(days=7), status="scheduled"
        ).select_related("group"):
            upcoming.setdefault(lesson.group.branch_id, []).append((lesson.group, lesson.date))
        plan = ["new"] * 8 + ["contacted"] * 7 + ["trial_booked"] * 6 + ["trial_attended"] * 5
        plan += ["won"] * 4 + ["lost"] * 5
        for b_index, branch in enumerate(branches):
            manager = User.objects.get(phone=USERS[2 + b_index * 4][0])
            admin = User.objects.get(phone=USERS[1 + b_index * 4][0])
            trial_slots = upcoming.get(branch.pk) or []
            for i, kind in enumerate(plan):
                first = rnd.choice(FIRST_NAMES)
                last = rnd.choice(LAST_NAMES)
                phone = f"+99893{next(phone_seq):07d}"
                lead = crm_services.create_lead(
                    actor=manager,
                    branch=branch,
                    data={
                        "full_name": f"{last} {first}",
                        "phone": phone,
                        "source": rnd.choice(sources),
                        "course": rnd.choice(courses),
                        "manager": manager,
                        "notes": rnd.choice(NOTES),
                    },
                    confirm_duplicate=True,
                )
                if kind != "new":
                    crm_services.add_activity(
                        actor=manager, lead=lead, kind="call", text=rnd.choice(CALL_NOTES)
                    )
                if kind in ("contacted", "trial_booked", "trial_attended", "won", "lost"):
                    crm_services.change_stage(actor=manager, lead=lead, stage=stages["contacted"])
                if kind in ("trial_booked", "trial_attended", "won"):
                    group, day = trial_slots[(i + b_index) % len(trial_slots)]
                    trial = crm_services.book_trial(
                        actor=manager, lead=lead, group=group, scheduled_date=day
                    )
                    if kind in ("trial_attended", "won"):
                        crm_services.set_trial_status(actor=manager, trial=trial, status="attended")
                if kind == "won":
                    crm_services.convert(
                        actor=admin,
                        lead=lead,
                        student_data={
                            "first_name": first,
                            "last_name": last,
                            "phone": phone,
                            "parent_name": f"{last} {rnd.choice(PARENT_NAMES)}",
                            "parent_phone": f"+99890{next(phone_seq):07d}",
                        },
                        confirm_duplicate=True,
                    )
                elif kind == "lost":
                    crm_services.refuse(
                        actor=manager, lead=lead, reason=rnd.choice(reasons), note=""
                    )
                else:
                    # Overdue, today and upcoming follow-ups.
                    offset = [-2, -1, 0, 0, 1, 2, 3][i % 7]
                    due = now.replace(hour=10, minute=0, second=0, microsecond=0)
                    crm_services.create_task(
                        actor=manager,
                        lead=lead,
                        assigned_to=manager,
                        due_at=due + dt.timedelta(days=offset),
                        title=rnd.choice(TASK_TITLES),
                    )
            # One trial from a past lesson whose result was never marked.
            lead = Lead.objects.filter(branch=branch, stage=stages["trial_booked"]).first()
            past = (
                Lesson.objects.filter(group__branch=branch, date__lt=today)
                .order_by("-date")
                .first()
            )
            if lead and past:
                TrialLesson.objects.create(
                    lead=lead, group=past.group, lesson=past, scheduled_date=past.date
                )
            # Half of the converted leads are already in a group; the rest await enrollment.
            for n, lead in enumerate(Lead.objects.filter(branch=branch, student__isnull=False)):
                if n % 2:
                    continue
                group = (
                    Group.objects.filter(branch=branch, course=lead.course)
                    .exclude(status="finished")
                    .first()
                )
                if group:
                    student_services.enroll(
                        actor=admin,
                        student=lead.student,
                        group=group,
                        start_date=max(today, group.start_date),
                        capacity_override=True,
                    )

    def _seed_money(self, User):
        """Payments for the charges the enrollments created: most families pay on time, some
        owe, a few overpaid; one reversal and one refund per branch; past days closed except
        the last two (so the cash report shows an open day and the dashboard a reminder)."""
        rnd = random.Random(11)
        today = dates.today()
        director = User.objects.get(phone=USERS[0][0])
        methods = list(PaymentMethod.objects.filter(provider_code="manual", is_active=True))
        old_window = get_setting("billing.backdate_days")
        set_settings({"billing.backdate_days": 31}, actor=director)  # demo history only
        # Discounts: a few siblings get 10% from next month on.
        sibling = DiscountType.objects.get(name="Aka-uka / opa-singil")
        for e in Enrollment.objects.filter(status="active", group__course__pricing_model="monthly")[
            :4
        ]:
            billing.discounts.assign(
                actor=director,
                enrollment=e,
                discount_type=sibling,
                valid_from=dates.add_months(today.replace(day=1), 1),
                reason="Ikkinchi farzand",
            )
        payments = []  # (date, student, amount)
        for student in Student.objects.all():
            charges = list(
                ChargeNet.objects.filter(student=student, due_date__lte=today, net__gt=0).order_by(
                    "due_date"
                )
            )
            if not charges:
                continue
            habit = rnd.random()
            if habit < 0.12:
                charges = charges[:-2]  # two months behind
            elif habit < 0.30:
                charges = charges[:-1]  # behind on the latest charge
            for c in charges:
                day = min(today, c.due_date + dt.timedelta(days=rnd.randint(0, 6)))
                if (today - day).days > 30:
                    day = today - dt.timedelta(days=rnd.randint(20, 30))
                payments.append((day, student, c.net))
            if habit > 0.95:
                payments.append((today, student, 100_000))  # overpaid: credit
        payments.sort(key=lambda p: p[0])
        admins = {
            b.pk: User.objects.get(phone=USERS[1 + i * 4][0])
            for i, b in enumerate(Branch.objects.order_by("id"))
        }
        recorded = []
        for day, student, amount in payments:
            if (today - day).days > 31:
                continue
            recorded.append(
                billing.payments.record_payment(
                    actor=admins[student.branch_id],
                    student=student,
                    amount=amount,
                    method=rnd.choice(methods),
                    paid_on=day,
                    comment="",
                )
            )
        set_settings({"billing.backdate_days": old_window}, actor=director)
        # One wrong payment reversed and re-entered today, one refund of a credit, per branch.
        for branch_id, admin in admins.items():
            student = Student.objects.filter(branch_id=branch_id).first()
            wrong = billing.payments.record_payment(
                actor=admin, student=student, amount=1_500_000, method=methods[0], paid_on=today
            )
            billing.payments.reverse_payment(
                actor=director,
                payment=wrong,
                reason="Summa xato kiritildi: 150 000 o'rniga 1 500 000",
            )
            billing.payments.record_payment(
                actor=admin, student=student, amount=150_000, method=methods[0], paid_on=today
            )
            credit = next(
                (
                    p.student
                    for p in recorded
                    if p.branch_id == branch_id and billing.payments.credit_of(p.student_id) > 0
                ),
                None,
            )
            if credit is not None:
                billing.payments.refund(
                    actor=director,
                    student=credit,
                    amount=50_000,
                    method=methods[0],
                    reason="Ota-onasi so'radi",
                )
        # Close every past day with payments except the last two.
        days = sorted(
            {
                (p.branch_id, p.paid_on)
                for p in Payment.objects.filter(paid_on__lt=today - dt.timedelta(days=2))
            }
        )
        for branch_id, day in days:
            billing.cash.close_day(actor=director, branch=Branch.objects.get(pk=branch_id), day=day)

    def _seed_groups(self, User):
        """9 groups with schedules and lessons, ~52 students, attendance, lifecycle examples."""
        rnd = random.Random(7)
        today = dates.today()
        # Groups started on the Monday about 12 weeks ago, so there is history to show.
        start = today - dt.timedelta(days=today.weekday() + 7 * 12)
        courses = {c.name: c for c in Course.objects.all()}
        branches = list(Branch.objects.order_by("id"))
        mwf = [
            (1, dt.time(15, 0), dt.time(16, 30)),
            (3, dt.time(15, 0), dt.time(16, 30)),
            (5, dt.time(15, 0), dt.time(16, 30)),
        ]
        tts = [
            (2, dt.time(17, 0), dt.time(18, 30)),
            (4, dt.time(17, 0), dt.time(18, 30)),
            (6, dt.time(10, 0), dt.time(11, 30)),
        ]
        plan = [
            # branch, name, course, teacher idx, slots, months (None = open)
            (0, "5-6 A", "Matematika 5–6-sinf", 3, mwf, None),
            (0, "7-9 A", "Matematika 7–9-sinf", 4, tts, None),
            (0, "Olimpiada 1", "Olimpiada matematikasi", 3, tts, None),
            (0, "DTM-1", "DTM / Abituriyent tayyorlov (9 oy)", 4, mwf, 9),
            (
                0,
                "Mental-1",
                "Mental arifmetika (6 oy)",
                3,
                [(6, dt.time(12, 0), dt.time(13, 0)), (7, dt.time(12, 0), dt.time(13, 0))],
                6,
            ),
            (1, "5-6 B", "Matematika 5–6-sinf", 7, tts, None),
            (1, "7-9 B", "Matematika 7–9-sinf", 8, mwf, None),
            (1, "DTM-2", "DTM / Abituriyent tayyorlov (9 oy)", 7, tts, 9),
            (1, "Mental-2", "Mental arifmetika (6 oy)", 8, mwf, 6),
        ]
        groups_by_branch = {b.pk: [] for b in branches}
        for b_index, name, course, t_index, slots, months in plan:
            branch = branches[b_index]
            admin = User.objects.get(phone=USERS[1 + b_index * 4][0])
            group = Group(
                branch=branch,
                course=courses[course],
                teacher=User.objects.get(phone=USERS[t_index][0]),
                room=Room.objects.filter(branch=branch).order_by("name")[
                    len(groups_by_branch[branch.pk]) % 4
                ],
                name=name,
                start_date=start,
                end_date=dates.add_months(start, months) if months else None,
                capacity=10,
            )
            student_services.save_group(
                actor=admin,
                group=group,
                slots=[
                    {"weekday": d, "start_time": a, "end_time": e, "room": None}
                    for d, a, e in slots
                ],
            )
            groups_by_branch[branch.pk].append(group)

        seq = iter(range(2_000_000, 9_999_999, 6_421))
        for b_index, branch in enumerate(branches):
            admin = User.objects.get(phone=USERS[1 + b_index * 4][0])
            groups = groups_by_branch[branch.pk]
            for n in range(26):
                last, first = rnd.choice(LAST_NAMES), rnd.choice(FIRST_NAMES)
                student = student_services.create_student(
                    actor=admin,
                    branch=branch,
                    data={
                        "first_name": first,
                        "last_name": last,
                        "birth_date": dt.date(2008 + n % 9, 1 + n % 12, 1 + n % 27),
                        "phone": f"+99894{next(seq):07d}" if n % 3 else "",
                        "parent_name": f"{last} {rnd.choice(PARENT_NAMES)}",
                        "parent_phone": f"+99891{next(seq):07d}",
                    },
                )
                group = groups[n % len(groups)]
                joined = start if n % 5 else start + dt.timedelta(days=30 + n)
                student_services.enroll(
                    actor=admin,
                    student=student,
                    group=group,
                    start_date=joined,
                    capacity_override=True,
                )
            # Lifecycle examples: one freeze, one leave, one move (all in the past).
            enrollments = list(Enrollment.objects.filter(group__branch=branch, status="active"))
            frozen, left, moved = enrollments[1], enrollments[2], enrollments[3]
            student_services.freeze(
                actor=admin,
                enrollment=frozen,
                from_date=today - dt.timedelta(days=10),
                reason="Kasal, shifokor tavsiyasi",
            )
            student_services.leave(
                actor=admin,
                enrollment=left,
                end_date=today - dt.timedelta(days=20),
                reason="Boshqa shaharga ko'chib ketdi",
            )
            target = (
                next(
                    g
                    for g in groups
                    if g.pk != moved.group_id and g.course_id == moved.group.course_id
                )
                if any(
                    g.pk != moved.group_id and g.course_id == moved.group.course_id for g in groups
                )
                else next(g for g in groups if g.pk != moved.group_id)
            )
            student_services.move(
                actor=admin,
                enrollment=moved,
                target_group=target,
                effective_date=today - dt.timedelta(days=14),
                reason="Vaqt to'g'ri kelmadi",
                capacity_override=True,
            )

        # Attendance for past lessons (bulk, ~88% present).
        rows = []
        for lesson in Lesson.objects.filter(date__lt=today).select_related("group"):
            roster = student_selectors.roster(lesson)
            if not roster:
                continue
            teacher = lesson.group.teacher
            for e in roster:
                rows.append(
                    Attendance(
                        lesson=lesson,
                        enrollment=e,
                        student_id=e.student_id,
                        status="present" if rnd.random() < 0.88 else "absent",
                        marked_by=teacher,
                    )
                )
            lesson.status = "held"
            lesson.save(update_fields=["status"])
        Attendance.objects.bulk_create(rows)
        # One cancelled holiday lesson next week.
        holiday = (
            Lesson.objects.filter(date__gt=today + dt.timedelta(days=7)).order_by("date").first()
        )
        if holiday:
            holiday.status = "cancelled"
            holiday.cancel_reason = "Bayram kuni"
            holiday.save(update_fields=["status", "cancel_reason"])

    def _seed(self, User):
        today = dates.today()
        branches = [
            Branch.objects.create(
                name="Chilonzor filiali",
                address="Toshkent, Chilonzor tumani, 9-kvartal, 12-uy",
                phone="+998712000101",
                receipt_prefix="CH",
            ),
            Branch.objects.create(
                name="Yunusobod filiali",
                address="Toshkent, Yunusobod tumani, Amir Temur ko'chasi, 108",
                phone="+998712000202",
                receipt_prefix="YU",
            ),
        ]
        for b in branches:
            for i in range(1, 5):
                Room.objects.create(branch=b, name=f"{i}-xona", capacity=12 if i < 4 else 20)

        users = []
        for phone, name, role, b_index in USERS:
            user = User.objects.create_user(phone, name, role, DEMO_PASSWORD)
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
            if b_index is not None:
                UserBranch.objects.create(user=user, branch=branches[b_index])
            users.append(user)
        director = users[0]

        change_date = today.replace(day=1) - dt.timedelta(days=60)
        for name, model, months, old, new in COURSES:
            course = Course.objects.create(name=name, pricing_model=model, duration_months=months)
            kind = Price.Kind.MONTHLY if model == "monthly" else Price.Kind.FULL_COURSE
            Price.objects.create(
                course=course,
                kind=kind,
                amount=old,
                effective_from=change_date - dt.timedelta(days=365),
                note="Boshlang'ich narx",
                created_by=director,
            )
            Price.objects.create(
                course=course,
                kind=kind,
                amount=new,
                effective_from=change_date,
                note="Narx oshirildi",
                created_by=director,
            )

        InstallmentTemplate.objects.create(
            name="Teng 3 qism (har oyda)", parts_count=3, split_mode="equal", first_due="on_start"
        )
        custom = InstallmentTemplate.objects.create(
            name="40/30/30, har oyning 5-sanasi",
            parts_count=3,
            split_mode="custom",
            first_due="fixed_day",
            due_day_of_month=5,
        )
        for i, bp in enumerate([4000, 3000, 3000]):
            InstallmentTemplatePart.objects.create(template=custom, part_no=i + 1, share_bp=bp)
        InstallmentTemplate.objects.create(
            name="Oylik 9 qism",
            parts_count=9,
            split_mode="equal",
            first_due="on_start",
            course=Course.objects.get(name__startswith="DTM"),
        )

        DiscountType.objects.create(name="Aka-uka / opa-singil", kind="percent", value=1000)
        DiscountType.objects.create(
            name="Promo 50 000", kind="fixed", value=50_000, applies_to="monthly"
        )
        DiscountType.objects.create(
            name="Ijtimoiy chegirma", kind="percent", value=2000, allow_custom_value=True
        )
