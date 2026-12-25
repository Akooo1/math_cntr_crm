"""All of a student's attendance, by month (SPEC §44): the card shows the latest 20 marks and
links to the full list."""

import datetime as dt

import pytest
import time_machine

from apps.core.roles import Role
from apps.students import services
from tests.factories import UserFactory, make_group, make_student

pytestmark = pytest.mark.django_db
D = dt.date


@pytest.fixture(autouse=True)
def frozen_clock():
    with time_machine.travel(dt.datetime(2026, 10, 15, 9, 0, tzinfo=dt.UTC), tick=False):
        yield


@pytest.fixture
def marked(admin_a, branch_a, teacher_a):
    """19 marks in teacher A's group (Sep + Oct) and 5 in another teacher's group (Oct)."""
    other = UserFactory(role=Role.TEACHER, branches=[branch_a])
    mine = make_group(admin_a, branch_a, teacher=teacher_a, start=D(2026, 9, 1), name="Mine")
    theirs = make_group(admin_a, branch_a, teacher=other, start=D(2026, 9, 1), name="Theirs")
    student = make_student(admin_a, branch_a)
    for group in (mine, theirs):
        services.enroll(actor=admin_a, student=student, group=group, start_date=D(2026, 9, 1))
    for lesson in mine.lessons.filter(date__lte=D(2026, 10, 14)):
        services.mark_attendance(
            actor=admin_a, lesson=lesson, student_id=student.pk, status="present"
        )
    for lesson in theirs.lessons.filter(date__gte=D(2026, 10, 1), date__lte=D(2026, 10, 14))[:5]:
        services.mark_attendance(
            actor=admin_a, lesson=lesson, student_id=student.pk, status="absent"
        )
    return student


def test_card_shows_the_latest_twenty_and_links_to_all(client, admin_a, marked):
    client.force_login(admin_a)
    response = client.get(f"/oquvchilar/{marked.pk}/")
    assert len(response.context["attendance"]) == 20
    assert response.context["attendance_more"] is True
    assert f"/oquvchilar/{marked.pk}/davomat/" in response.content.decode()


def test_full_page_has_every_mark_by_month(client, admin_a, marked):
    client.force_login(admin_a)
    months = client.get(f"/oquvchilar/{marked.pk}/davomat/").context["months"]
    assert [m["month"] for m in months] == [D(2026, 10, 1), D(2026, 9, 1)]
    assert sum(len(m["marks"]) for m in months) == 24
    october = months[0]
    assert (october["present"], october["absent"]) == (6, 5)
    assert (months[1]["present"], months[1]["absent"]) == (13, 0)


def test_a_teacher_sees_only_own_groups(client, teacher_a, marked):
    client.force_login(teacher_a)
    card = client.get(f"/oquvchilar/{marked.pk}/").context
    assert len(card["attendance"]) == 19 and card["attendance_more"] is False
    months = client.get(f"/oquvchilar/{marked.pk}/davomat/").context["months"]
    names = {a.lesson.group.name for m in months for a in m["marks"]}
    assert names == {"Mine"} and sum(len(m["marks"]) for m in months) == 19
