"""A payment made for one group (owner's request): it pays only that group's charges, and what
is left stays for that group's next charges. Without a group: oldest charges first (SPEC 6.4.6)."""

import pytest
from django.core.exceptions import ValidationError

from apps.billing import selectors, services
from apps.billing.domain.allocation import Money, OpenCharge, allocate
from apps.billing.models import Allocation, Charge, Payment
from apps.students import services as st
from tests.factories import make_group

from .helpers import D, net

pytestmark = pytest.mark.django_db
TODAY = D(2026, 11, 16)


def paid(charge):
    return sum(Allocation.objects.filter(charge=charge).values_list("amount", flat=True))


@pytest.fixture
def two_groups(admin_a, branch_a, student, group, monthly):
    other = make_group(admin_a, branch_a, course=monthly, start=D(2026, 9, 1), name="Geometriya")
    a = st.enroll(actor=admin_a, student=student, group=group, start_date=D(2026, 10, 1))
    b = st.enroll(actor=admin_a, student=student, group=other, start_date=D(2026, 11, 1))
    return a, b


def pay(actor, student, amount, method, **kw):
    return services.payments.record_payment(
        actor=actor, student=student, amount=amount, method=method, paid_on=TODAY, **kw
    )


class TestDomain:
    def test_group_money_skips_other_groups_and_keeps_the_rest(self):
        charges = [
            OpenCharge(1, D(2026, 10, 1), (1,), 400, group_id=10),
            OpenCharge(2, D(2026, 11, 1), (2,), 400, group_id=20),
            OpenCharge(3, D(2026, 12, 10), (3,), 400, group_id=20),
        ]
        rows, credit = allocate(charges, [Money(7, D(2026, 11, 16), (7,), 500, group_id=20)])
        assert rows == [(7, 2, 400), (7, 3, 100)] and credit == 0
        rows, credit = allocate(charges[:2], [Money(7, D(2026, 11, 16), (7,), 500, group_id=20)])
        assert rows == [(7, 2, 400)] and credit == 100  # stays: group 10 is not touched

    def test_without_groups_it_is_plain_fifo(self):
        charges = [
            OpenCharge(1, D(2026, 10, 1), (1,), 300),
            OpenCharge(2, D(2026, 11, 1), (2,), 300),
        ]
        pays = [Money(5, D(2026, 10, 2), (5,), 200), Money(6, D(2026, 10, 3), (6,), 300)]
        rows, credit = allocate(charges, pays)
        assert rows == [(5, 1, 200), (6, 1, 100), (6, 2, 200)] and credit == 0

    def test_general_money_pays_what_group_money_left(self):
        charges = [
            OpenCharge(1, D(2026, 10, 1), (1,), 300, group_id=10),
            OpenCharge(2, D(2026, 11, 1), (2,), 300, group_id=20),
        ]
        pays = [
            Money(5, D(2026, 11, 1), (5,), 300, group_id=20),
            Money(6, D(2026, 11, 2), (6,), 300),
        ]
        rows, credit = allocate(charges, pays)
        assert sorted(rows) == [(5, 2, 300), (6, 1, 300)] and credit == 0


class TestService:
    def test_payment_for_the_newer_group_skips_the_older_debt(
        self, admin_a, student, two_groups, cash
    ):
        a, b = two_groups
        a_oct = Charge.objects.get(enrollment=a, period_month=D(2026, 10, 1))
        b_nov = Charge.objects.get(enrollment=b, period_month=D(2026, 11, 1))
        p = pay(admin_a, student, net(b_nov) + 100_000, cash, for_group=b.group)
        assert [(x.group, x.amount) for x in p.parts.all()] == [(b.group, p.amount)]
        assert paid(b_nov) == net(b_nov) and paid(a_oct) == 0
        groups = {row["group"].pk: row["open"] for row in selectors.payable_groups(student.pk)}
        assert groups[b.group_id] == 0 and groups[a.group_id] > 0

    def test_rest_pays_that_groups_next_month(self, admin_a, student, two_groups, cash, clock):
        a, b = two_groups
        b_nov = Charge.objects.get(enrollment=b, period_month=D(2026, 11, 1))
        pay(admin_a, student, net(b_nov) + 100_000, cash, for_group=b.group)
        clock.move_to("2026-12-01 09:00+05:00")
        services.monthly.generate_monthly_charges()
        a_dec = Charge.objects.get(enrollment=a, period_month=D(2026, 12, 1))
        b_dec = Charge.objects.get(enrollment=b, period_month=D(2026, 12, 1))
        assert paid(b_dec) == 100_000 and paid(a_dec) == 0

    def test_group_must_be_the_students(self, admin_a, branch_a, student, two_groups, cash):
        stranger = make_group(admin_a, branch_a, name="Boshqa")
        with pytest.raises(ValidationError):
            pay(admin_a, student, 100_000, cash, for_group=stranger)


class TestSplit:
    def test_one_payment_for_two_courses_and_books(self, admin_a, student, two_groups, cash):
        a, b = two_groups
        a_oct = Charge.objects.get(enrollment=a, period_month=D(2026, 10, 1))
        b_nov = Charge.objects.get(enrollment=b, period_month=D(2026, 11, 1))
        p = pay(
            admin_a,
            student,
            net(a_oct) + net(b_nov) + 5_000,
            cash,
            parts=[(a.group, net(a_oct)), (b.group, net(b_nov)), (None, 5_000)],
        )
        assert paid(a_oct) == net(a_oct) and paid(b_nov) == net(b_nov)
        assert p.parts.count() == 3
        assert Payment.objects.filter(student=student).count() == 1  # one receipt

    def test_parts_must_add_up_and_not_repeat(self, admin_a, student, two_groups, cash):
        a, b = two_groups
        with pytest.raises(ValidationError):
            pay(admin_a, student, 300_000, cash, parts=[(a.group, 100_000), (b.group, 100_000)])
        with pytest.raises(ValidationError):
            pay(admin_a, student, 200_000, cash, parts=[(a.group, 100_000), (a.group, 100_000)])
        with pytest.raises(ValidationError):
            pay(admin_a, student, 100_000, cash, parts=[(a.group, 100_000), (b.group, 0)])
        assert not Payment.objects.filter(student=student).exists()

    def test_reversal_undoes_every_part(self, admin_a, director, student, two_groups, cash):
        a, b = two_groups
        a_oct = Charge.objects.get(enrollment=a, period_month=D(2026, 10, 1))
        p = pay(admin_a, student, 300_000, cash, parts=[(a.group, 200_000), (b.group, 100_000)])
        services.payments.reverse_payment(actor=director, payment=p, reason="xato")
        assert paid(a_oct) == 0 and not Allocation.objects.filter(payment=p).exists()


class TestScreen:
    def test_two_groups_tick_courses_and_amounts(self, admin_a, student, two_groups, cash, login):
        a, b = two_groups
        b_nov = Charge.objects.get(enrollment=b, period_month=D(2026, 11, 1))
        c = login(admin_a)
        page = c.get(f"/tolovlar/yangi/?oquvchi={student.pk}").content.decode()
        assert f'name="pick_{a.group_id}"' in page and 'name="part_all"' in page
        assert 'name="amount"' not in page and f'data-part-full="{net(b_nov)}"' in page
        base = {"student": student.pk, "method": cash.pk, "paid_on": "16.11.2026"}
        # Nothing ticked: refused. An amount without its tick doesn't count.
        resp = c.post("/tolovlar/yangi/", {**base, f"part_{a.group_id}": "100 000"})
        assert resp.status_code == 200 and not student_payments(student)
        data = {
            **base,
            f"pick_{a.group_id}": "on",
            f"part_{a.group_id}": "100 000",
            f"pick_{b.group_id}": "on",
            f"part_{b.group_id}": "450 000",
        }
        resp = c.post("/tolovlar/yangi/", data)
        assert resp.status_code == 302
        (p,) = student_payments(student)
        assert p.amount == 550_000
        assert sorted((x.group_id, x.amount) for x in p.parts.all()) == sorted(
            [(a.group_id, 100_000), (b.group_id, 450_000)]
        )
        receipt = c.get(f"/tolovlar/{p.pk}/chek/").content.decode()
        assert a.group.name in receipt and b.group.name in receipt

    def test_audit_log_shows_a_split_payment(
        self, admin_a, director, student, two_groups, cash, login
    ):
        a, b = two_groups
        pay(admin_a, student, 300_000, cash, parts=[(a.group, 200_000), (b.group, 100_000)])
        pay(admin_a, student, 50_000, cash)  # no parts
        c = login(director)
        assert c.get("/jurnal/").status_code == 200
        assert c.get("/jurnal/?excel=1").status_code == 200

    def test_one_group_needs_no_choice(self, admin_a, student, group, cash, login):
        st.enroll(actor=admin_a, student=student, group=group, start_date=D(2026, 10, 1))
        page = login(admin_a).get(f"/tolovlar/yangi/?oquvchi={student.pk}").content.decode()
        assert "data-pay-parts" not in page and 'name="amount"' in page


def student_payments(student):
    from apps.billing.models import Payment

    return list(Payment.objects.filter(student=student).order_by("id"))
