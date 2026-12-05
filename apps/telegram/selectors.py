"""Telegram reads."""

from django.core.cache import cache
from django.utils.translation import gettext as _

from apps.core.permissions import accessible_branch_ids, has_perm, require_perm
from apps.core.system_settings import get_setting
from apps.students import selectors as student_selectors

from .client import TelegramError, get_client
from .models import Chat, Message


def bot_username() -> str:
    """The bot's @username for t.me links (asked once a day). Empty when off or unreachable."""
    client = get_client()
    if client is None:
        return ""
    name = cache.get("telegram.bot_username")
    if name is None:
        try:
            name = client.call("getMe").get("username", "")
        except TelegramError:
            return ""
        cache.set("telegram.bot_username", name, 24 * 3600)
    return name


def overview(user) -> dict:
    require_perm(user, "telegram.manage")
    parents = list(Chat.objects.filter(kind=Chat.Kind.PARENT, is_active=True))
    students = {}
    for s in student_selectors.find_by_phones([c.phone for c in parents]):
        for p in (s.parent_phone, s.phone, s.extra_phone):
            if p:
                students.setdefault(p, []).append(s)
    return {
        "parents": [{"chat": c, "students": students.get(c.phone, [])} for c in parents],
        "staff": [
            {"chat": c, "gets": bot_messages_for(c.user)}
            for c in Chat.objects.filter(kind=Chat.Kind.STAFF, is_active=True).select_related(
                "user"
            )
        ],
        "my_chat": Chat.objects.filter(user=user, is_active=True).first(),
        "log": list(Message.objects.select_related("chat", "student")[:40]),
    }


def bot_messages_for(user) -> list[str]:
    """What the bot sends this staff member (SPEC §15, §19, §29, §31)."""
    gets = []
    if has_perm(user, "telegram.morning_summary"):
        gets.append(_("Morning summary at 09:30 (staff attendance)"))
    if has_perm(user, "telegram.daily_warnings"):
        gets.append(
            _("Every morning: yesterday's absences, new warnings and what was done (my branches)")
        )
    elif has_perm(user, "alerts.absence_notes"):
        gets.append(_("Missed lessons: what was done"))
    leads_on = get_setting("alerts.lead_telegram") and get_setting("alerts.lead_hours")
    if has_perm(user, "crm.leads.edit") and leads_on:
        gets.append(_("Your new leads not contacted in time"))
    if has_perm(user, "telegram.backup") and accessible_branch_ids(user) is None:
        gets.append(_("Database backup"))
    return gets


def my_telegram(user) -> dict | None:
    """The Profil panel: this person's own connection, a fresh one-day link and the bot
    messages they get. None (hidden) while the bot is off."""
    from .services.linking import link_token

    username = bot_username()
    if not username:
        return None
    return {
        "chat": Chat.objects.filter(user=user, kind=Chat.Kind.STAFF, is_active=True).first(),
        "link": f"https://t.me/{username}?start={link_token(user)}",
        "gets": bot_messages_for(user),
    }


def parent_connected(student) -> bool:
    phones = [p for p in (student.parent_phone, student.phone, student.extra_phone) if p]
    return Chat.objects.filter(kind=Chat.Kind.PARENT, is_active=True, phone__in=phones).exists()


def recipients(user, mode: str, group=None, day=None, student=None) -> list[tuple]:
    """[(student, group name)] for a message: absent on a day, a whole group, one student.
    Groups and students come through the students module, so branch scope applies."""
    from apps.students.models import Attendance, Enrollment

    if mode == "student" and student is not None:
        s = student_selectors.get_student(user, student)
        names = ", ".join(
            Enrollment.objects.filter(student=s, status="active").values_list(
                "group__name", flat=True
            )
        )
        return [(s, names)]
    if group is None:
        return []
    group = student_selectors.get_group(user, group.pk)
    if mode == "absent":
        rows = (
            Attendance.objects.filter(lesson__group=group, lesson__date=day, status="absent")
            .select_related("student", "student__branch")
            .order_by("student__last_name", "student__first_name")
        )
        return [(a.student, group.name) for a in rows]
    enrollments = (
        Enrollment.objects.filter(group=group, status="active")
        .select_related("student", "student__branch")
        .order_by("student__last_name", "student__first_name")
    )
    return [(e.student, group.name) for e in enrollments]


def templates():
    from .models import Template

    return Template.objects.filter(is_active=True)
