"""SPEC §32: a move within the same course splits the month between the two groups (the
old group keeps its lessons before the move, the new group gets the rest of the month), the
move screen asks which discounts to keep, and money paid for one group follows the student
to the group she was moved to. Clock: Monday 16.11.2026; November has 13 Mon/Wed/Fri
lessons (old group) and 8 Tue/Thu lessons (new group)."""

import pytest

from apps.billing import selectors, services
from apps.billing.models import ChargeDiscount, DiscountAssignment
from apps.billing.services import discounts
from apps.billing.services.allocation import rebuild_for_student
from apps.billing.tests.helpers import MWF, D, monthly_charges, net, percent
from apps.core.models import AuditLog
from apps.students import services as st
from tests.factories import make_group, page_text

pytestmark = pytest.mark.django_db
NOV, DEC = D(2026, 11, 1), D(2026, 12, 1)


@pytest.fixture
def other(admin_a, branch_a, monthly):
    return make_group(admin_a, branch_a, course=monthly, start=D(2026, 9, 1), days=(2, 4))


def enroll(admin_a, student, group):
    return st.enroll(actor=admin_a, student=student, group=group, start_date=D(2026, 11, 2))


def move(admin_a, e, target, day, data=None):
    return st.move(
        actor=admin_a,
        enrollment=e,
        target_group=target,
        effective_date=day,
        reason="vaqt",
        extension_data=data,
    )


def test_the_month_is_split_and_adds_up_to_one_fee(admin_a, student, group, other, clock):
    e = enroll(admin_a, student, group)
    new = move(admin_a, e, other, D(2026, 11, 17))
    old_nov, new_nov = monthly_charges(e)[NOV], monthly_charges(new)[NOV]
    assert net(old_nov) == 242_000  # 7 of 13 lessons before the 17th
    assert net(new_nov) == 208_000  # the rest of the month
    assert net(old_nov) + net(new_nov) == 450_000
    assert new_nov.due_date == D(2026, 11, 17)
    assert "Rest of the month" in new_nov.description or "qolgan" in new_nov.description
    clock.move_to("2026-12-01 09:00+05:00")
    services.monthly.generate_monthly_charges()
    assert net(monthly_charges(new)[DEC]) == 450_000
    assert DEC not in monthly_charges(e)


def test_kept_discount_is_not_given_twice_and_runs_on(
    director, admin_a, student, group, other, clock
):
    e = enroll(admin_a, student, group)
    discounts.assign(actor=director, enrollment=e, discount_type=percent(bp=2000), valid_from=NOV)
    assert net(monthly_charges(e)[NOV]) == 360_000
    new = move(admin_a, e, other, D(2026, 11, 17))  # default: keep it
    old_nov, new_nov = monthly_charges(e)[NOV], monthly_charges(new)[NOV]
    assert net(old_nov) + net(new_nov) == 360_000  # one month with the discount, once
    assert not ChargeDiscount.objects.filter(charge=new_nov).exists()
    kept = DiscountAssignment.objects.get(enrollment=new)
    assert (kept.value, kept.valid_from) == (2000, D(2026, 11, 17))
    assert AuditLog.objects.filter(
        action="billing.discount.assign", entity_id=str(kept.pk)
    ).exists()
    clock.move_to("2026-12-01 09:00+05:00")
    services.monthly.generate_monthly_charges()
    assert net(monthly_charges(new)[DEC]) == 360_000


def test_discount_left_behind_when_unticked(director, admin_a, student, group, other, clock):
    e = enroll(admin_a, student, group)
    discounts.assign(actor=director, enrollment=e, discount_type=percent(bp=2000), valid_from=NOV)
    new = move(admin_a, e, other, D(2026, 11, 17), {"x_seen": "1"})
    assert net(monthly_charges(e)[NOV]) + net(monthly_charges(new)[NOV]) == 360_000
    assert not DiscountAssignment.objects.filter(enrollment=new).exists()
    clock.move_to("2026-12-01 09:00+05:00")
    services.monthly.generate_monthly_charges()
    assert net(monthly_charges(new)[DEC]) == 450_000


def test_rest_is_charged_even_when_the_new_group_has_no_lessons_left(
    admin_a, student, group, other
):
    e = enroll(admin_a, student, group)
    new = move(admin_a, e, other, D(2026, 11, 27))  # no Tue/Thu after the 27th
    assert net(monthly_charges(e)[NOV]) == 381_000  # 11 of 13
    assert net(monthly_charges(new)[NOV]) == 69_000


def test_late_entered_move_also_moves_the_next_month(admin_a, student, group, other, clock):
    e = enroll(admin_a, student, group)
    clock.move_to("2026-12-03 09:00+05:00")
    services.monthly.generate_monthly_charges()  # December charged to the old group
    new = move(admin_a, e, other, D(2026, 11, 30))
    old, moved = monthly_charges(e), monthly_charges(new)
    assert net(old[NOV]) + net(moved[NOV]) == 450_000
    assert net(old[DEC]) == 0 and net(moved[DEC]) == 450_000


def test_money_paid_for_the_old_group_pays_the_new_group(
    director, admin_a, student, group, other, cash
):
    e = enroll(admin_a, student, group)
    services.payments.record_payment(
        actor=admin_a,
        student=student,
        amount=450_000,
        method=cash,
        paid_on=D(2026, 11, 16),
        for_group=group,
    )
    move(admin_a, e, other, D(2026, 11, 17))
    account = selectors.account(director, student)
    assert (account.balance, account.open_total) == (0, 0)


def test_money_paid_for_the_new_group_pays_what_the_old_group_kept(
    director, admin_a, student, group, other, cash, clock
):
    e = enroll(admin_a, student, group)
    move(admin_a, e, other, D(2026, 11, 17))
    services.payments.record_payment(
        actor=admin_a,
        student=student,
        amount=450_000,
        method=cash,
        paid_on=D(2026, 11, 16),
        for_group=other,
    )
    account = selectors.account(director, student)
    assert (account.balance, account.open_total, account.overdue) == (0, 0, 0)
    clock.move_to("2026-12-20 09:00+05:00")
    assert not [r for r in selectors.debtors(director) if r["student"] == student]


def test_other_course_money_does_not_follow(director, admin_a, branch_a, student, group, cash):
    from tests.factories import CourseFactory

    olymp = CourseFactory(name="Olimpiada")
    services.add_price(
        actor=director, course=olymp, branch=None, amount=650_000, effective_from=D(2026, 1, 1)
    )
    target = make_group(admin_a, branch_a, course=olymp, start=D(2026, 9, 1), days=MWF)
    e = enroll(admin_a, student, group)
    move(admin_a, e, target, D(2026, 11, 16))
    services.payments.record_payment(
        actor=admin_a,
        student=student,
        amount=208_000,
        method=cash,
        paid_on=D(2026, 11, 16),
        for_group=target,
    )
    rebuild_for_student(student.pk)
    old_nov = monthly_charges(e)[NOV]
    assert old_nov.allocations.count() == 0  # a different course keeps its own money


def test_move_screen_asks_about_the_discount(
    director, admin_a, student, group, other, login, clock
):
    e = enroll(admin_a, student, group)
    discounts.assign(
        actor=director, enrollment=e, discount_type=percent(name="Aka-uka", bp=2000), valid_from=NOV
    )
    c = login(admin_a)
    form = {"group": other.pk, "date": "17.11.2026", "reason": "vaqt"}
    page = page_text(c.post(f"/qatnashish/{e.pk}/otkazish/", form))
    assert (
        "Aka-uka" in page
        and 'name="x_kd' in c.post(f"/qatnashish/{e.pk}/otkazish/", form).content.decode()
    )
    import re

    shown = [
        int(v.replace("\u202f", ""))
        for v in re.findall(r'name="x_[on][an]\w*"[^>]*value="([0-9\u202f]+)"', page)
    ]
    assert sum(shown) == 360_000  # the two parts add up to one month with the discount
    resp = c.post(
        f"/qatnashish/{e.pk}/otkazish/",
        {**form, "x_seen": "1", "tasdiq": "1"},  # unticked
    )
    assert resp.status_code == 302
    new = student.enrollments.get(status="active")
    assert not DiscountAssignment.objects.filter(enrollment=new).exists()


class TestDiscountsWhenRepricing:
    """Leaving, freezing or moving re-prices the month; a discount added after the charge
    was issued (§26.1) must still apply to the prorated amount (6.4.2), and one given back
    (§28) must not."""

    def test_leave_keeps_a_discount_added_later(self, director, admin_a, student, group):
        e = enroll(admin_a, student, group)
        discounts.assign(
            actor=director, enrollment=e, discount_type=percent(bp=2000), valid_from=NOV
        )
        st.leave(actor=admin_a, enrollment=e, end_date=D(2026, 11, 17), reason="x")
        assert net(monthly_charges(e)[NOV]) == 194_000  # 7/13 of 450 000, minus 20%

    def test_move_splits_with_the_discount_on_both_parts(
        self, director, admin_a, student, group, other
    ):
        e = enroll(admin_a, student, group)
        discounts.assign(
            actor=director, enrollment=e, discount_type=percent(bp=2000), valid_from=NOV
        )
        new = move(admin_a, e, other, D(2026, 11, 17))
        assert net(monthly_charges(e)[NOV]) == 194_000
        assert net(monthly_charges(new)[NOV]) == 166_000

    def test_a_discount_given_back_is_not_applied_again(self, director, admin_a, student, group):
        e = enroll(admin_a, student, group)
        row = discounts.assign(
            actor=director, enrollment=e, discount_type=percent(bp=2000), valid_from=D(2026, 10, 1)
        )
        assert net(monthly_charges(e)[NOV]) == 360_000
        discounts.end(actor=director, assignment=row, valid_to=D(2026, 10, 31))
        assert net(monthly_charges(e)[NOV]) == 450_000
        st.leave(actor=admin_a, enrollment=e, end_date=D(2026, 11, 17), reason="x")
        assert net(monthly_charges(e)[NOV]) == 242_000


def test_recalculation_for_students_moved_before(admin_a, student, group, other, cash):
    import importlib

    from django.apps import apps as django_apps

    from apps.billing.models import Allocation

    e = enroll(admin_a, student, group)
    move(admin_a, e, other, D(2026, 11, 17))
    payment = services.payments.record_payment(
        actor=admin_a,
        student=student,
        amount=450_000,
        method=cash,
        paid_on=D(2026, 11, 16),
        for_group=other,
    )
    # As before this release: the money paid only the new group's charge.
    old_nov = monthly_charges(e)[NOV]
    Allocation.objects.filter(charge=old_nov).delete()
    step = importlib.import_module("apps.billing.migrations.0014_rebuild_moved_students")
    step.rebuild_moved(django_apps, None)
    assert Allocation.objects.get(charge=old_nov).payment == payment
    log = AuditLog.objects.get(action="billing.allocation.rebuild_moves")
    assert log.after["students"] == 1
    assert log.after["changed"] == {str(student.pk): [242_000, 0]}


def test_moved_students_report(director, admin_a, manager_a, student, group, other, login):
    from django.core.exceptions import PermissionDenied

    from apps.core.reports import Params, get_report

    e = enroll(admin_a, student, group)
    move(admin_a, e, other, D(2026, 11, 17))
    report = get_report("kochirilganlar")
    result = report.build(director, Params(D(2026, 11, 1), D(2026, 11, 30), None))
    assert result.rows == [
        [D(2026, 11, 17), student.full_name, group.name, other.name, "Ha", 242_000, -450_000]
    ]
    with pytest.raises(PermissionDenied):
        report.build(manager_a, Params(D(2026, 11, 1), D(2026, 11, 30), None))
    page = page_text(
        login(director).get("/hisobotlar/kochirilganlar/?dan=01.11.2026&gacha=30.11.2026")
    )
    assert student.full_name in page


def test_discount_chosen_at_enrollment_survives_leave_and_move(admin_a, student, group, other):
    dtype = percent(bp=2000)
    e = st.enroll(
        actor=admin_a,
        student=student,
        group=group,
        start_date=D(2026, 11, 2),
        extension_data={"x_seen": "1", "x_discount": str(dtype.pk)},
    )
    assert ChargeDiscount.objects.filter(charge=monthly_charges(e)[NOV]).exists()
    assert net(monthly_charges(e)[NOV]) == 360_000
    new = move(admin_a, e, other, D(2026, 11, 17))
    assert net(monthly_charges(e)[NOV]) == 194_000  # 7/13 of 450 000, minus 20%
    assert net(monthly_charges(new)[NOV]) == 166_000
    st.leave(actor=admin_a, enrollment=new, end_date=D(2026, 11, 26), reason="x")
    # 3 of her 4 lessons in the new group (17, 19, 24; not the 26th): the rest is scaled.
    assert net(monthly_charges(new)[NOV]) == 125_000


def test_leaving_the_new_group_after_its_last_lesson_changes_nothing(
    admin_a, student, group, other
):
    e = enroll(admin_a, student, group)
    new = move(admin_a, e, other, D(2026, 11, 17))
    st.leave(actor=admin_a, enrollment=new, end_date=D(2026, 11, 27), reason="x")
    assert net(monthly_charges(e)[NOV]) + net(monthly_charges(new)[NOV]) == 450_000


def test_moved_twice_still_one_fee(admin_a, branch_a, monthly, student, group, other):
    third = make_group(admin_a, branch_a, course=monthly, start=D(2026, 9, 1), days=MWF)
    e = enroll(admin_a, student, group)
    second = move(admin_a, e, other, D(2026, 11, 10))
    last = move(admin_a, second, third, D(2026, 11, 20))
    parts = [net(monthly_charges(x)[NOV]) for x in (e, second, last)]
    assert sum(parts) == 450_000 and all(p > 0 for p in parts)


def test_same_course_other_price_prorates_both(director, admin_a, student, group, other, monthly):
    services.add_price(
        actor=director,
        course=monthly,
        branch=None,
        amount=540_000,
        effective_from=D(2026, 1, 1),
        group=other,
    )
    e = enroll(admin_a, student, group)
    new = move(admin_a, e, other, D(2026, 11, 17))
    assert net(monthly_charges(e)[NOV]) == 242_000
    assert net(monthly_charges(new)[NOV]) == 270_000  # 4 of 8 Tue/Thu lessons of 540 000
