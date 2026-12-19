"""Report "Teachers' students" (SPEC §42): at the start of the month, came, left, at the end."""

import datetime as dt

import pytest
import time_machine

from apps.core.reports import Params, get_report
from apps.core.roles import Role
from apps.students import services
from apps.students.domain.flow import flow, merge
from tests.factories import UserFactory, make_group, make_student

pytestmark = pytest.mark.django_db
D = dt.date


class TestDomain:
    def test_merge_joins_touching_stays(self):
        assert merge([(D(2026, 11, 5), None), (D(2026, 10, 1), D(2026, 11, 5))]) == [
            (D(2026, 10, 1), None)
        ]

    def test_counts_add_up(self):
        nov1, nov30 = D(2026, 11, 1), D(2026, 11, 30)
        students = [
            [(D(2026, 10, 1), None)],  # stays
            [(D(2026, 10, 1), D(2026, 11, 12))],  # leaves
            [(D(2026, 11, 1), None)],  # comes on the 1st: came, not "at the start"
            [(D(2026, 11, 3), D(2026, 11, 20))],  # comes and goes
        ]
        f = flow(students, nov1, nov30)
        assert (f.at_start, f.added, f.left, f.at_end) == (2, 2, 2, 2)
        assert f.at_start + f.added - f.left == f.at_end


@pytest.fixture
def school(admin_a, branch_a):
    """Today 16.11.2026. Teacher T: s1 stays; s2 moves between T's groups; s3 moves to
    teacher T2's group on 10.11; s4 comes 03.11; s5 leaves 12.11; s6 comes 01.11."""
    with time_machine.travel(dt.datetime(2026, 11, 16, 5, 0, tzinfo=dt.UTC), tick=False):
        t = UserFactory(role=Role.TEACHER, branches=[branch_a], full_name="A Ustoz")
        t2 = UserFactory(role=Role.TEACHER, branches=[branch_a], full_name="B Ustoz")
        g1 = make_group(admin_a, branch_a, teacher=t, start=D(2026, 9, 1), name="G1")
        g2 = make_group(admin_a, branch_a, teacher=t, start=D(2026, 9, 1), name="G2")
        g3 = make_group(admin_a, branch_a, teacher=t2, start=D(2026, 9, 1), name="G3")

        def join(group, day):
            return services.enroll(
                actor=admin_a, student=make_student(admin_a, branch_a), group=group, start_date=day
            )

        join(g1, D(2026, 10, 1))
        services.move(
            actor=admin_a,
            enrollment=join(g1, D(2026, 10, 1)),
            target_group=g2,
            effective_date=D(2026, 11, 5),
            reason="x",
        )
        services.move(
            actor=admin_a,
            enrollment=join(g1, D(2026, 10, 1)),
            target_group=g3,
            effective_date=D(2026, 11, 10),
            reason="x",
        )
        join(g1, D(2026, 11, 3))
        services.leave(
            actor=admin_a, enrollment=join(g1, D(2026, 10, 1)), end_date=D(2026, 11, 12), reason="x"
        )
        join(g1, D(2026, 11, 1))
        yield {"t": t, "t2": t2}


def build(user, first, last, branch=None):
    with time_machine.travel(dt.datetime(2026, 11, 16, 5, 0, tzinfo=dt.UTC), tick=False):
        return get_report("oqituvchi-oquvchilari").build(user, Params(first, last, branch))


def test_november(school, director):
    rows = build(director, D(2026, 11, 1), D(2026, 11, 30)).rows
    got = {r[0]: r[3:] for r in rows}
    assert got == {"A Ustoz": [4, 2, 2, 4], "B Ustoz": [0, 1, 0, 1]}


def test_months_chain(school, director):
    rows = [r for r in build(director, D(2026, 10, 1), D(2026, 11, 30)).rows if r[0] == "A Ustoz"]
    assert [(r[2], r[3:]) for r in rows] == [
        (D(2026, 10, 1), [0, 4, 0, 4]),
        (D(2026, 11, 1), [4, 2, 2, 4]),
    ]


def test_other_branch_staff_see_nothing(school, branch_b):
    admin_b = UserFactory(role=Role.BRANCH_ADMIN, branches=[branch_b])
    assert build(admin_b, D(2026, 11, 1), D(2026, 11, 30)).rows == []


def test_screen(school, director, client):
    client.force_login(director)
    response = client.get("/hisobotlar/oqituvchi-oquvchilari/?dan=01.11.2026&gacha=30.11.2026")
    assert response.status_code == 200
    assert "A Ustoz" in response.content.decode()
