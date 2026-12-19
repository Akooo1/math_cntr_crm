"""A teacher who works in two branches sees the salary per branch (SPEC §42)."""

import pytest

from apps.billing import services as billing
from apps.billing.tests.helpers import MWF, D
from apps.core.roles import Role
from apps.core.system_settings import set_settings
from apps.salaries import selectors, services
from apps.students import services as st
from tests.factories import UserFactory, make_group, make_student

pytestmark = pytest.mark.django_db

OCT, NOV = D(2026, 10, 1), D(2026, 11, 1)
TODAY = D(2026, 11, 16)


@pytest.fixture
def two(clock, director, branch_a, branch_b, monthly, cash):
    set_settings({"salaries.start_month": 202611}, actor=director)
    teacher = UserFactory(role=Role.TEACHER, branches=[branch_a, branch_b], full_name="Ustoz")
    out = {"teacher": teacher}
    for key, branch, amount in (("a", branch_a, 300_000), ("b", branch_b, 200_000)):
        group = make_group(
            director, branch, teacher=teacher, course=monthly, start=D(2026, 9, 1), days=MWF
        )
        student = make_student(director, branch)
        st.enroll(actor=director, student=student, group=group, start_date=OCT)
        billing.payments.record_payment(
            actor=director, student=student, amount=amount, method=cash, paid_on=TODAY
        )
        out[key] = branch
    return out


def test_sheet_splits_paid_and_share_by_the_groups_branch(two, director):
    services.add_adjustment(
        actor=director, teacher=two["teacher"], month=NOV, kind="bonus", amount=50_000, reason="x"
    )
    sheet = selectors.sheet(director, two["teacher"].pk, NOV)
    got = {r["branch"].pk: (r["totals"].paid, r["totals"].share) for r in sheet.branches}
    assert got == {two["a"].pk: (300_000, 150_000), two["b"].pk: (200_000, 100_000)}
    # The bonus is the person's: in the total, not in any branch.
    assert sum(r["totals"].total for r in sheet.branches) == 250_000
    assert sheet.totals.total == 300_000


def test_overview_rows_follow_the_top_bar_branch(two, director):
    sheets = selectors.month_overview(director, NOV)["sheets"]
    both = selectors.branch_rows(sheets, None)
    assert {(r["teacher"].pk, r["branch"].pk) for r in both} == {
        (two["teacher"].pk, two["a"].pk),
        (two["teacher"].pk, two["b"].pk),
    }
    only_b = selectors.branch_rows(sheets, two["b"].pk)
    assert [(r["branch"].pk, r["totals"].share) for r in only_b] == [(two["b"].pk, 100_000)]


def test_screens_show_the_split(two, director, client):
    client.force_login(director)
    html = client.get(f"/maosh/oqituvchi/{two['teacher'].pk}/?oy=11.2026").content.decode()
    assert two["a"].name in html and two["b"].name in html
    html = client.get("/maosh/?oy=11.2026").content.decode()
    assert two["a"].name in html and two["b"].name in html
