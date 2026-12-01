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


class TestEnd:
    """Ending gives back the months after the last day (§28)."""

    def test_end_keeps_months_up_to_the_last_day(self, admin_a, enrolled, clock):
        nov = month(enrolled, 11)
        d = assign(admin_a, enrolled, percent(bp=1000))
        clock.move_to("2026-12-01 09:00+05:00")
        services.monthly.generate_monthly_charges()
        dec = month(enrolled, 12)
        services.discounts.end(actor=admin_a, assignment=d, valid_to=D(2026, 11, 30))
        assert net(nov) == 450_000 - 45_000  # November keeps it
        assert net(dec) == 450_000  # December gets it back

    def test_end_screen_confirms_first(self, admin_a, student, enrolled, login, clock):
        d = assign(admin_a, enrolled, percent(bp=1000))
        clock.move_to("2026-12-01 09:00+05:00")
        services.monthly.generate_monthly_charges()
        dec = month(enrolled, 12)
        c = login(admin_a)
        url = f"/chegirmalar/{d.pk}/tugatish/"
        resp = c.post(url, {"valid_to": "30.11.2026"})
        assert resp.status_code == 200 and 'name="tasdiq"' in resp.content.decode()
        assert net(dec) == 450_000 - 45_000
        resp = c.post(url, {"valid_to": "30.11.2026", "tasdiq": "1"})
        assert resp.status_code == 302 and net(dec) == 450_000
        page = c.get(f"/oquvchilar/{student.pk}/").content.decode()
        assert "/bekor-qilish/" not in page


def test_cancel_page_is_gone(admin_a, enrolled, login):
    d = assign(admin_a, enrolled, percent(bp=1000))
    assert (
        login(admin_a).post(f"/chegirmalar/{d.pk}/bekor-qilish/", {"reason": "x"}).status_code
        == 404
    )


def test_cancelled_discount_never_applies(admin_a, enrolled, clock):
    """Discounts cancelled on 30.11.2026 (before the button was removed) stay out."""
    from django.utils import timezone

    d = assign(admin_a, enrolled, percent(bp=1000), apply_to_issued=False)
    type(d).objects.filter(pk=d.pk).update(cancelled_at=timezone.now(), cancel_reason="x")
    clock.move_to("2026-12-01 09:00+05:00")
    services.monthly.generate_monthly_charges()
    assert net(month(enrolled, 12)) == 450_000


def test_a_zero_charge_can_be_corrected_back_up(director, admin_a, student, enrolled, cash, login):
    """A 100% discount brought December to 0 by mistake: the Direktor's "Tuzatish" is on the
    zero charge too, raises it back, and the student's avans pays it."""
    nov = month(enrolled, 11)
    full = net(nov)
    assign(admin_a, enrolled, percent(name="Direktor chegirmasi", bp=10_000))
    assert net(nov) == 0
    services.payments.record_payment(
        actor=admin_a, student=student, amount=full, method=cash, paid_on=TODAY
    )
    c = login(director)
    page = c.get(f"/oquvchilar/{student.pk}/").content.decode()
    assert f"/hisoblangan/{nov.pk}/tuzatish/" in page
    resp = c.post(
        f"/hisoblangan/{nov.pk}/tuzatish/", {"new_net": str(full), "reason": "Chegirma xato"}
    )
    assert resp.status_code == 302 and net(nov) == full
    oct_ = month(enrolled, 10)
    assert selectors.balance(student.pk) == -net(oct_)  # avans paid the oldest debt first


def test_end_button_while_end_date_is_ahead(director, student, enrolled, login, clock):
    """A discount given with a far end date can still be ended earlier."""
    d = assign(director, enrolled, percent(bp=1000), valid_to=D(2027, 6, 30))
    page = login(director).get(f"/oquvchilar/{student.pk}/").content.decode()
    assert f"/chegirmalar/{d.pk}/tugatish/" in page
    services.discounts.end(actor=director, assignment=d, valid_to=TODAY)
    clock.move_to("2026-11-17 09:00+05:00")
    page = login(director).get(f"/oquvchilar/{student.pk}/").content.decode()
    assert f"/chegirmalar/{d.pk}/tugatish/" not in page  # already over
