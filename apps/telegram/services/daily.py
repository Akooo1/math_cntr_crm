"""The Direktor's daily warnings in Telegram (docs/SPEC.md §34).

One message each morning to everyone with `telegram.daily_warnings` (Direktors by role, the
Superadmin, people the Direktor gave it to), for the branches that person sees:
yesterday's absences by group, missed-lessons and overdue-debt warnings that appeared in the
last 24 hours, and what was done on missed-lessons warnings in that time. Each part only
when the person may see it (students, debts, the notes). Sent once a day per chat.
"""

import datetime as dt
from collections import defaultdict

from django.utils.translation import gettext as _

from apps.alerts import selectors as alert_selectors
from apps.alerts.models import Task
from apps.core import dates, money
from apps.core.permissions import has_perm, require_perm, scope_by_branch
from apps.settings.models import Branch
from apps.students.models import Attendance

from ..models import Message
from .sending import PAUSE, deliver, staff_chats_with

LIMIT = 3800  # Telegram allows 4096 characters per message


def _absences(user, day: dt.date) -> dict[int, dict[str, list[str]]]:
    """{branch id: {group name: [student names]}} of students marked Kelmadi on `day`."""
    if not has_perm(user, "students.view"):
        return {}
    rows = (
        scope_by_branch(
            Attendance.objects.filter(lesson__date=day, status=Attendance.Status.ABSENT),
            user,
            field="lesson__group__branch",
        )
        .select_related("student", "lesson__group")
        .order_by("lesson__group__name", "student__last_name", "student__first_name")
    )
    out: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        group = row.lesson.group
        out[group.branch_id][group.name].append(row.student.full_name)
    return out


def _new_warnings(user, since: dt.datetime):
    return (
        alert_selectors.visible_tasks(user)
        .filter(kind__in=(Task.Kind.ABSENCE, Task.Kind.DEBT), created_at__gte=since)
        .select_related("student", "group")
        .order_by("created_at", "id")
    )


def _notes(user, since: dt.datetime):
    if not has_perm(user, "alerts.absence_notes"):
        return Task.objects.none()
    return (
        alert_selectors.info_for(user)
        .filter(closed_at__gte=since)
        .select_related("student", "group", "closed_by")
        .order_by("closed_at", "id")
    )


def _student(task) -> str:
    name = task.student.full_name if task.student else "—"
    return f"{name} ({task.group.name})" if task.group else name


def text_for(user, now: dt.datetime) -> str:
    """The whole summary for one person, or "" when there is nothing to tell."""
    since = now - dt.timedelta(days=1)
    yesterday = dates.today() - dt.timedelta(days=1)
    absences = _absences(user, yesterday)
    warnings = defaultdict(list)
    for task in _new_warnings(user, since):
        warnings[task.branch_id].append(task)
    notes = defaultdict(list)
    for task in _notes(user, since):
        notes[task.branch_id].append(task)
    branch_ids = set(absences) | set(warnings) | set(notes)
    if not branch_ids:
        return ""
    names = dict(
        scope_by_branch(Branch.objects.filter(pk__in=branch_ids), user, field="pk").values_list(
            "pk", "name"
        )
    )
    lines = [_("Daily warnings, %(date)s") % {"date": dates.format_date(dates.today())}]
    for branch_id in sorted(branch_ids, key=lambda b: names.get(b, "")):
        lines += ["", f"🏫 {names.get(branch_id, '—')}"]
        groups = absences.get(branch_id, {})
        if groups:
            total = sum(len(s) for s in groups.values())
            lines.append(
                _("Did not come yesterday (%(date)s): %(n)s")
                % {"date": dates.format_date(yesterday), "n": total}
            )
            lines += [f"• {group}: {', '.join(students)}" for group, students in groups.items()]
        missed = [t for t in warnings.get(branch_id, []) if t.kind == Task.Kind.ABSENCE]
        if missed:
            lines.append(_("New: missed lessons in a row: %(n)s") % {"n": len(missed)})
            lines += [
                _("• %(student)s: %(n)s lessons")
                % {"student": _student(t), "n": t.details.get("missed", "?")}
                for t in missed
            ]
        debts = [t for t in warnings.get(branch_id, []) if t.kind == Task.Kind.DEBT]
        if debts:
            lines.append(_("New: overdue debt: %(n)s") % {"n": len(debts)})
            lines += [
                _("• %(student)s: %(amount)s, %(days)s days")
                % {
                    "student": t.student.full_name if t.student else "—",
                    "amount": money.format_som(t.details.get("overdue")),
                    "days": t.details.get("days", "?"),
                }
                for t in debts
            ]
        done = notes.get(branch_id, [])
        if done:
            lines.append(_("What was done (missed lessons): %(n)s") % {"n": len(done)})
            lines += [
                "• {} — {}: {}".format(  # no words to translate
                    _student(t), t.closed_by.full_name if t.closed_by else "—", t.close_note
                )
                for t in done
            ]
    return "\n".join(lines)


def split(text: str, limit: int = LIMIT) -> list[str]:
    """Cut a long summary into Telegram-sized messages at line breaks."""
    parts, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # one huge line (a very long note)
            if current:
                parts.append(current)
            parts.append(line[:limit])
            current, line = "", line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            parts.append(current)
            current = line
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def send_daily_warnings(*, force_actor=None) -> dict:
    """Morning (deploy/crontab). Once a day per chat; "send now" in Sozlamalar → Telegram
    (`force_actor`) sends again."""
    import time

    if force_actor is not None:
        require_perm(force_actor, "telegram.manage")
    now = dates.now()
    result = {"sent": 0, "failed": 0, "empty": 0}
    for chat in staff_chats_with("telegram.daily_warnings"):
        already = Message.objects.filter(
            chat=chat,
            kind=Message.Kind.WARNINGS,
            status=Message.Status.SENT,
            sent_at__date=dates.today(),
        ).exists()
        if already and force_actor is None:
            continue
        text = text_for(chat.user, now)
        if not text:
            result["empty"] += 1
            continue
        for part in split(text):
            msg = deliver(chat, Message.Kind.WARNINGS, part)
            result["sent" if msg.status == Message.Status.SENT else "failed"] += 1
            time.sleep(PAUSE)
    return result
