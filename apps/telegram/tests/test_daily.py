"""SPEC §34: one morning Telegram message with yesterday's absences, new missed-lessons and
debt warnings and what was done, for the branches the person sees; backups to the
Superadmin only. Clock: Tuesday 17.11.2026 09:00 Tashkent (yesterday Monday had lessons)."""

import datetime as dt

import pytest

from apps.alerts.models import Task
from apps.billing.tests.helpers import MWF, D
from apps.core.roles import Role
from apps.settings.models import UserBranch, UserPermissionGrant
from apps.students import services as st
from apps.telegram import client as tg
from apps.telegram import services
from apps.telegram.models import Chat, Message
from apps.telegram.services.daily import split, text_for
from apps.telegram.tests.test_bot import FakeTelegram
from tests.factories import UserFactory, make_group, make_student

pytestmark = pytest.mark.django_db


@pytest.fixture
def bot(settings):
    settings.TELEGRAM_BOT_TOKEN = "123:TEST"
    fake = FakeTelegram()
    tg.set_client(fake)
    yield fake
    tg.set_client(None)


def connect(chat_id, user):
    return Chat.objects.create(
        chat_id=chat_id,
        kind=Chat.Kind.STAFF,
        user=user,
        connected_at=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    )


@pytest.fixture
def day(clock, admin_a, branch_a, branch_b, teacher_a):
    """Ali missed Monday's lesson in branch A, Bobur in branch B; a missed-lessons and a
    debt warning appeared, and an administrator wrote what was done."""
    clock.move_to("2026-11-17 09:00+05:00")
    ga = make_group(admin_a, branch_a, name="A-guruh", teacher=teacher_a, days=MWF)
    ali = make_student(admin_a, branch_a, first_name="Ali", last_name="Valiyev")
    st.enroll(actor=admin_a, student=ali, group=ga, start_date=D(2026, 11, 2))
    admin_b = UserFactory(role=Role.BRANCH_ADMIN, branches=[branch_b])
    gb = make_group(admin_b, branch_b, name="B-guruh", days=MWF)
    bobur = make_student(admin_b, branch_b, first_name="Bobur", last_name="Karimov")
    st.enroll(actor=admin_b, student=bobur, group=gb, start_date=D(2026, 11, 2))
    for actor, g, s in ((admin_a, ga, ali), (admin_b, gb, bobur)):
        lesson = g.lessons.get(date=D(2026, 11, 16))
        st.mark_attendance(actor=actor, lesson=lesson, student_id=s.pk, status="absent")
    Task.objects.create(
        kind=Task.Kind.ABSENCE,
        key="a1",
        branch=branch_a,
        student=ali,
        group=ga,
        details={"missed": 2},
    )
    Task.objects.create(
        kind=Task.Kind.DEBT,
        key="d1",
        branch=branch_b,
        student=bobur,
        details={"overdue": 450_000, "days": 9},
    )
    Task.objects.create(
        kind=Task.Kind.ABSENCE,
        key="a2",
        branch=branch_a,
        student=ali,
        group=ga,
        closed_how=Task.Closed.DONE,
        closed_by=admin_a,
        close_note="Onasi: kasal edi",
        closed_at=dt.datetime(2026, 11, 16, 12, 0, tzinfo=dt.UTC),
    )
    return {"ali": ali, "bobur": bobur}


def test_the_direktor_gets_every_branch(day, director):
    text = text_for(director, dt.datetime(2026, 11, 17, 4, 0, tzinfo=dt.UTC))
    assert "Valiyev Ali" in text and "Karimov Bobur" in text
    assert "A-guruh: Valiyev Ali" in text
    assert "450" in text and "9" in text
    assert "Onasi: kasal edi" in text


def test_a_limited_direktor_gets_only_their_branch(day, director, branch_a):
    UserBranch.objects.create(user=director, branch=branch_a)
    text = text_for(
        type(director).objects.get(pk=director.pk), dt.datetime(2026, 11, 17, 4, 0, tzinfo=dt.UTC)
    )
    assert "Valiyev Ali" in text and "Karimov Bobur" not in text


def test_given_to_a_teacher_shows_no_money(day, director, teacher_a):
    UserPermissionGrant.objects.create(
        user=teacher_a, code="telegram.daily_warnings", granted_by=director
    )
    teacher = type(teacher_a).objects.get(pk=teacher_a.pk)
    text = text_for(teacher, dt.datetime(2026, 11, 17, 4, 0, tzinfo=dt.UTC))
    assert "Valiyev Ali" in text
    assert "450" not in text and "Bobur" not in text


def test_sent_once_a_day_to_the_right_people(bot, day, director, admin_a):
    connect(71, director)
    connect(72, admin_a)  # not given the daily warnings
    result = services.send_daily_warnings()
    assert result["sent"] == 1 and [m["chat_id"] for m in bot.sent] == [71]
    assert services.send_daily_warnings()["sent"] == 0  # already today
    assert services.send_daily_warnings(force_actor=director)["sent"] == 1  # "send now"
    assert Message.objects.filter(kind=Message.Kind.WARNINGS).count() == 2


def test_nothing_new_sends_nothing(bot, clock, director):
    clock.move_to("2026-11-17 09:00+05:00")
    connect(71, director)
    assert services.send_daily_warnings() == {"sent": 0, "failed": 0, "empty": 1}


def test_long_summaries_are_split():
    text = "\n".join(f"• Talaba {i}: juda uzun izoh " + "x" * 80 for i in range(200))
    parts = split(text)
    assert len(parts) > 1 and all(len(p) <= 3800 for p in parts)
    assert "\n".join(parts) == text
    assert all(len(p) <= 3800 for p in split("y" * 9000))


def test_backups_go_to_the_superadmin_only(branch_a, director):
    from apps.telegram.services.backup import director_chats

    connect(71, director)
    assert {c.user for c in director_chats()} == {director}  # nobody is the Superadmin yet
    boss = UserFactory(role=Role.SUPERADMIN)
    connect(72, boss)
    assert {c.user for c in director_chats()} == {boss}
