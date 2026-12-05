"""Reacting to other modules' events."""

from django.db import transaction

from apps.alerts.events import AbsenceHandled, AlertCreated
from apps.core.events import subscribe


@subscribe(AlertCreated)
def lead_warning_to_manager(event: AlertCreated) -> None:
    """A new lead was not contacted in time: tell its manager in Telegram (if connected and
    the Direktor left this on). Sent after the task is saved."""
    if event.kind != "lead" or not event.assigned_to_id:
        return
    transaction.on_commit(lambda: _send_lead_warning(event.task_id, event.assigned_to_id))


def _send_lead_warning(task_id: int, user_id: int) -> None:
    from django.conf import settings
    from django.utils import translation
    from django.utils.translation import gettext as _

    from apps.alerts.models import Task
    from apps.core import phone
    from apps.core.system_settings import get_setting

    from .models import Chat, Message
    from .services.sending import deliver

    if not get_setting("alerts.lead_telegram"):
        return
    chat = Chat.objects.filter(kind=Chat.Kind.STAFF, user_id=user_id, is_active=True).first()
    task = Task.objects.select_related("lead").filter(pk=task_id).first()
    if chat is None or task is None:
        return
    with translation.override(settings.LANGUAGE_CODE):
        lead = task.lead
        text = _("New lead not contacted yet: %(name)s, %(phone)s. Please call now.") % {
            "name": lead.full_name or "—",
            "phone": phone.format_phone(lead.phone) if lead.phone else "—",
        }
        deliver(chat, Message.Kind.ALERT, text)


@subscribe(AbsenceHandled)
def absence_note_to_directors(event: AbsenceHandled) -> None:
    """An administrator handled a missed-lessons warning: send what the parent said to the
    Telegram of everyone with `alerts.absence_notes` in that branch: the Direktors and the
    people the Direktor gave it to (SPEC §29, §31). The teacher reads it in the app. Sent
    after saving."""
    transaction.on_commit(lambda: _send_absence_note(event.task_id))


def _send_absence_note(task_id: int) -> None:
    from django.conf import settings
    from django.utils import translation
    from django.utils.translation import gettext as _

    from apps.alerts.models import Task
    from apps.core.permissions import can_access_branch

    from .models import Message
    from .services.sending import deliver, staff_chats_with

    task = Task.objects.select_related("student", "group", "closed_by").filter(pk=task_id).first()
    if task is None or not task.close_note:
        return
    from apps.core.permissions import has_perm

    # People who get the daily warnings read the note there the next morning (SPEC §34).
    chats = [
        c
        for c in staff_chats_with("alerts.absence_notes")
        if c.user_id != task.closed_by_id
        and can_access_branch(c.user, task.branch_id)
        and not has_perm(c.user, "telegram.daily_warnings")
    ]
    with translation.override(settings.LANGUAGE_CODE):
        text = _("Missed lessons: %(student)s (%(group)s).\n%(who)s: %(note)s") % {
            "student": task.student.full_name if task.student else "—",
            "group": task.group.name if task.group else "—",
            "who": task.closed_by.full_name if task.closed_by else "—",
            "note": task.close_note,
        }
        for chat in chats:
            deliver(chat, Message.Kind.ALERT, text)
