"""A discount added later also lowers charges already issued from its start date (owner's
request): the month it starts and later months, installment parts due from that month."""

import pytest

from apps.billing import selectors, services
from apps.billing.models import Charge, ChargeAdjustment
from apps.students import services as st
from tests.factories import make_group

from .helpers import MWF, D, fixed, net, percent

pytestmark = pytest.mark.django_db
TODAY = D(2026, 11, 16)


@pytest.fixture
def enrolled(admin_a, student, group):
    return st.enroll(actor=admin_a, student=student, group=group, start_date=D(2026, 10, 1))


def month(enrollment, m):
    return Charge.objects.get(enrollment=enrollment, period_month=D(2026, m, 1))


def assign(actor, enrollment, dtype, **kw):
    return services.discounts.assign(
        actor=actor, enrollment=enrollment, discount_type=dtype, valid_from=TODAY, **kw
    )


class TestMonthly:
    def test_lowers_this_month_not_earlier(self, admin_a, enrolled):
        oct_, nov = month(enrolled, 10), month(enrolled, 11)
        before_oct, before_nov = net(oct_), net(nov)
        assign(admin_a, enrolled, percent(bp=1000))
        assert net(oct_) == before_oct
        assert net(nov) == before_nov - 45_000
        adj = ChargeAdjustment.objects.get(charge=nov)
        assert adj.kind == "discount" and adj.amount == -45_000 and "Aka-uka" in adj.reason

    def test_paid_month_becomes_credit(self, admin_a, student, enrolled, cash):
        services.payments.record_payment(
            actor=admin_a,
            student=student,
            amount=net(month(enrolled, 10)) + net(month(enrolled, 11)),
            method=cash,
            paid_on=TODAY,
        )
        assert selectors.balance(student.pk) == 0
        assign(admin_a, enrolled, fixed(amount=50_000))
        assert selectors.balance(student.pk) == 50_000  # avans

    def test_next_month_gets_it_once(self, admin_a, enrolled, clock):
        assign(admin_a, enrolled, percent(bp=1000))
        clock.move_to("2026-12-01 09:00+05:00")
        services.monthly.generate_monthly_charges()
        dec = month(enrolled, 12)
        assert net(dec) == 450_000 - 45_000
        assert not ChargeAdjustment.objects.filter(charge=dec).exists()

    def test_can_skip_issued(self, admin_a, enrolled):
        nov = month(enrolled, 11)
        before = net(nov)
        assign(admin_a, enrolled, percent(bp=1000), apply_to_issued=False)
        assert net(nov) == before

    def test_never_below_zero(self, admin_a, enrolled):
        nov = month(enrolled, 11)
        assign(admin_a, enrolled, fixed(amount=10_000_000))
        assert net(nov) == 0


class TestInstallments:
    def test_fixed_is_spread_over_parts_from_the_start_month(
        self, admin_a, student, branch_a, installment, clock
    ):
        igroup = make_group(
            admin_a, branch_a, course=installment, start=D(2026, 9, 1), end=D(2027, 5, 31), days=MWF
        )
        e = st.enroll(actor=admin_a, student=student, group=igroup, start_date=D(2026, 10, 16))
        parts = list(Charge.objects.filter(enrollment=e).order_by("part_no"))  # 16.10, 16.11, 16.12
        assign(admin_a, e, fixed(amount=300_000))
        assert [net(p) for p in parts] == [1_000_000, 850_000, 850_000]


class TestScreen:
    def test_confirm_step_then_save(self, admin_a, student, enrolled, login):
        dtype = percent(bp=1000)
        c = login(admin_a)
        data = {
            "enrollment": enrolled.pk,
            "discount_type": dtype.pk,
            "valid_from": "16.11.2026",
        }
        url = f"/hisob/{student.pk}/chegirma/"
        resp = c.post(url, data)
        assert resp.status_code == 200 and 'name="tasdiq"' in resp.content.decode()
        assert not ChargeAdjustment.objects.exists()
        resp = c.post(url, {**data, "tasdiq": "1"})
        assert resp.status_code == 302
        assert ChargeAdjustment.objects.filter(kind="discount").count() == 1


class TestEndAndCancel:
    """Ending gives back the months after the last day; cancelling gives back everything (§28)."""

    def test_cancel_gives_everything_back_and_stops_it(self, admin_a, enrolled, clock):
        nov = month(enrolled, 11)
        full = net(nov)
        d = assign(admin_a, enrolled, percent(bp=1000))
        clock.move_to("2026-12-01 09:00+05:00")
        services.monthly.generate_monthly_charges()
        dec = month(enrolled, 12)
        assert net(nov) == full - 45_000 and net(dec) == 450_000 - 45_000
        services.discounts.cancel(actor=admin_a, assignment=d, reason="Xato berildi")
        assert net(nov) == full and net(dec) == 450_000
        adj = ChargeAdjustment.objects.filter(discount=d, amount__gt=0)
        assert adj.count() == 2
        clock.move_to("2027-01-01 09:00+05:00")
        services.monthly.generate_monthly_charges()
        assert net(month_of(enrolled, 2027, 1)) == 450_000  # never applies again

    def test_end_keeps_months_up_to_the_last_day(self, admin_a, enrolled, clock):
        nov = month(enrolled, 11)
        d = assign(admin_a, enrolled, percent(bp=1000))
        clock.move_to("2026-12-01 09:00+05:00")
        services.monthly.generate_monthly_charges()
        dec = month(enrolled, 12)
        services.discounts.end(actor=admin_a, assignment=d, valid_to=D(2026, 11, 30))
        assert net(nov) == 450_000 - 45_000  # November keeps it
        assert net(dec) == 450_000  # December gets it back

    def test_paid_money_follows(self, admin_a, student, enrolled, cash):
        d = assign(admin_a, enrolled, fixed(amount=50_000))
        owed = -selectors.balance(student.pk)
        services.payments.record_payment(
            actor=admin_a, student=student, amount=owed, method=cash, paid_on=TODAY
        )
        services.discounts.cancel(actor=admin_a, assignment=d, reason="Xato")
        assert selectors.balance(student.pk) == -50_000  # owes it again

    def test_cancel_needs_reason_and_happens_once(self, admin_a, enrolled):
        from django.core.exceptions import ValidationError

        d = assign(admin_a, enrolled, percent(bp=1000))
        with pytest.raises(ValidationError):
            services.discounts.cancel(actor=admin_a, assignment=d, reason="  ")
        services.discounts.cancel(actor=admin_a, assignment=d, reason="Xato")
        with pytest.raises(ValidationError):
            services.discounts.cancel(actor=admin_a, assignment=d, reason="Yana")

    def test_cancel_screen_confirms_first(self, admin_a, student, enrolled, login):
        nov = month(enrolled, 11)
        full = net(nov)
        d = assign(admin_a, enrolled, percent(bp=1000))
        c = login(admin_a)
        url = f"/chegirmalar/{d.pk}/bekor-qilish/"
        resp = c.post(url, {"reason": "Xato berildi"})
        assert resp.status_code == 200 and 'name="tasdiq"' in resp.content.decode()
        assert net(nov) == full - 45_000
        resp = c.post(url, {"reason": "Xato berildi", "tasdiq": "1"})
        assert resp.status_code == 302 and net(nov) == full
        d.refresh_from_db()
        assert d.cancelled_at and d.cancel_reason == "Xato berildi"
        assert "line-through" in c.get(f"/oquvchilar/{student.pk}/").content.decode()


def month_of(enrollment, year, m):
    return Charge.objects.get(enrollment=enrollment, period_month=D(year, m, 1))
