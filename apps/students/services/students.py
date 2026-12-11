"""Student records."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.core import audit, events
from apps.core.permissions import accessible_branch_ids, ensure_branch_access, require_perm

from ..events import StudentCreated
from ..models import Student

FIELDS = (
    "first_name",
    "last_name",
    "middle_name",
    "birth_date",
    "phone",
    "parent_name",
    "parent_phone",
    "extra_phone",
    "notes",
)


def _clean(data: dict) -> dict:
    out = {k: data.get(k) for k in FIELDS}
    for k, v in out.items():
        if v is None and k != "birth_date":
            out[k] = ""
    if not out["phone"] and not out["parent_phone"]:
        raise ValidationError(_("Enter the student's or the parent's phone."))
    return out


def _refuse_taken_phone(actor, phone: str, exclude_id=None) -> None:
    """A student's own phone belongs to one student (owner's request, SPEC §24)."""
    from .. import selectors

    owner = selectors.own_phone_owner(phone, exclude_id)
    if owner is None:
        return
    allowed = accessible_branch_ids(actor)
    if allowed is None or owner.branch_id in allowed:
        raise ValidationError(
            _("This student is already registered: %(name)s (%(branch)s).")
            % {"name": owner.full_name, "branch": owner.branch.name}
        )
    raise ValidationError(
        _(
            "A student with this phone is already registered in another branch: %(branch)s. "
            "Use 'Add to a group of my branch' below instead of a new card."
        )
        % {"branch": owner.branch.name}
    )


def create_student(*, actor, branch, data: dict, lead=None, import_batch=None) -> Student:
    """Create a student in `branch`. `data` holds already-validated, normalized values."""
    require_perm(actor, "students.create")
    ensure_branch_access(actor, branch.pk)
    values = _clean(data)
    with transaction.atomic():
        _refuse_taken_phone(actor, values["phone"])
        student = Student.objects.create(
            branch=branch, lead=lead, import_batch=import_batch, **values
        )
        audit.record(actor, "students.student.create", student, after=audit.snapshot(student))
        events.publish(StudentCreated(student_id=student.pk, branch_id=branch.pk))
    return student


def update_student(*, actor, student: Student, data: dict) -> Student:
    require_perm(actor, "students.manage")
    ensure_branch_access(actor, student.branch_id)
    values = _clean(data)
    with transaction.atomic():
        student = Student.objects.select_for_update().get(pk=student.pk)
        if values["phone"] != student.phone:  # old duplicates stay editable
            _refuse_taken_phone(actor, values["phone"], exclude_id=student.pk)
        before = audit.snapshot(student)
        for k, v in values.items():
            setattr(student, k, v)
        student.save()
        audit.record(
            actor, "students.student.update", student, before=before, after=audit.snapshot(student)
        )
    return student


# --- Duplicates (SPEC §36) ------------------------------------------------------------------


def delete_student(*, actor, student: Student, reason: str) -> None:
    """Delete a card entered by mistake. Only a card with no history at all: every link to
    a student (groups, charges, payments, attendance, books, leads, messages) is PROTECT, so
    the database refuses the rest and nothing is ever lost."""
    from django.db.models import ProtectedError

    require_perm(actor, "students.delete")
    ensure_branch_access(actor, student.branch_id)
    if not reason.strip():
        raise ValidationError(_("Write the reason."))
    try:
        with transaction.atomic():
            locked = Student.objects.select_for_update().get(pk=student.pk)
            if locked.duplicates.exists():
                raise ProtectedError("duplicates", [])
            audit.record(
                actor,
                "students.student.delete",
                locked,
                before=audit.snapshot(locked),
                branch_id=locked.branch_id,
                reason=reason.strip(),
                only_changes=False,
            )
            locked.delete()
    except ProtectedError as exc:
        raise ValidationError(
            _(
                "This card has history (groups, payments, attendance, books or a lead), so "
                "it can't be deleted. Take it out of its groups and mark it as a duplicate."
            )
        ) from exc


def mark_duplicate(*, actor, student: Student, original: Student, reason: str = "") -> Student:
    """Hide a copy behind the real card. Only while the copy is in no group and owes nothing
    (billing's check); the real card must not itself be a duplicate."""
    from .. import extensions
    from ..models import Enrollment

    require_perm(actor, "students.delete")
    ensure_branch_access(actor, student.branch_id)
    ensure_branch_access(actor, original.branch_id)
    with transaction.atomic():
        copy = Student.objects.select_for_update().get(pk=student.pk)
        if original.pk == copy.pk:
            raise ValidationError(_("Choose another card."))
        if original.duplicate_of_id or copy.duplicates.exists():
            raise ValidationError(_("A duplicate can't point to another duplicate."))
        if copy.enrollments.filter(status__in=Enrollment.OPEN).exists():
            raise ValidationError(_("Take the copy out of its groups first (Guruhdan chiqish)."))
        errors = extensions.duplicate_check_errors(copy)
        if errors:
            raise ValidationError(errors)
        before = audit.snapshot(copy)
        copy.duplicate_of = original
        copy.save(update_fields=["duplicate_of"])
        audit.record(
            actor,
            "students.student.duplicate",
            copy,
            before=before,
            after=audit.snapshot(copy),
            branch_id=copy.branch_id,
            reason=reason.strip(),
        )
    return copy


def unmark_duplicate(*, actor, student: Student) -> Student:
    require_perm(actor, "students.delete")
    ensure_branch_access(actor, student.branch_id)
    with transaction.atomic():
        copy = Student.objects.select_for_update().get(pk=student.pk)
        if copy.duplicate_of_id is None:
            return copy
        before = audit.snapshot(copy)
        copy.duplicate_of = None
        copy.save(update_fields=["duplicate_of"])
        audit.record(
            actor,
            "students.student.not_duplicate",
            copy,
            before=before,
            after=audit.snapshot(copy),
            branch_id=copy.branch_id,
        )
    return copy


# --- Home branch (SPEC §39) -----------------------------------------------------------------


def change_branch(*, actor, student: Student, branch, reason: str) -> Student:
    """Move the card to another home branch. Only the card moves: its groups, charges and
    payments stay where they are (a payment keeps the branch that took it); groups in other
    branches are changed with "Boshqa guruhga o'tkazish" (§38)."""
    require_perm(actor, "students.change_branch")
    ensure_branch_access(actor, student.branch_id)
    ensure_branch_access(actor, branch.pk)
    if not (reason or "").strip():
        raise ValidationError(_("Write the reason."))
    if not branch.is_active:
        raise ValidationError(_("This branch is not active."))
    with transaction.atomic():
        card = Student.objects.select_for_update().get(pk=student.pk)
        if card.branch_id == branch.pk:
            raise ValidationError(_("The student is already in this branch."))
        before = audit.snapshot(card)
        card.branch = branch
        card.save(update_fields=["branch"])
        audit.record(
            actor,
            "students.student.change_branch",
            card,
            before=before,
            after=audit.snapshot(card),
            branch_id=branch.pk,
            reason=reason.strip(),
        )
    return card
