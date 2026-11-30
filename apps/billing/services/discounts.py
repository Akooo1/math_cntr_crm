"""Discount assignments (SPEC 6.4.4, Q-8).

A new discount also lowers the enrollment's charges already issued from its start date
(owner's request): the month it starts and later months, and installment parts due from the
start month. Each change is a "discount" adjustment linked to the discount, with its name as
reason; money already paid for those charges becomes credit (avans).

Ending a discount gives back what it took from the months after its last day; cancelling it
(given by mistake) gives back everything it took (§28). "What it took" from a charge = its
discount line for this discount (issued with the charge) plus the linked adjustments.
"""

import datetime as dt
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core import audit
from apps.core.datemath import add_months, month_start
from apps.core.permissions import ensure_branch_access, has_perm, require_perm

from ..domain import discounts as disc
from ..models import Charge, ChargeAdjustment, ChargeNet, DiscountAssignment, DiscountType
from . import ledger
from .allocation import rebuild_for_student


@dataclass
class Effect:
    charge: Charge
    net: int  # now
    delta: int  # < 0: how much the discount takes off

    @property
    def new_net(self) -> int:
        return self.net + self.delta


def _covered(charge: Charge, valid_from: dt.date, valid_to: dt.date | None) -> bool:
    if charge.kind == Charge.Kind.MONTHLY and charge.period_month:
        first, last = charge.period_month, add_months(charge.period_month, 1) - dt.timedelta(1)
        return first <= (valid_to or last) and valid_from <= last
    if charge.kind == Charge.Kind.INSTALLMENT:
        return charge.due_date >= month_start(valid_from) and (
            valid_to is None or charge.due_date <= valid_to
        )
    return False


def effect_on_issued(
    *, enrollment, kind: str, value: int, valid_from: dt.date, valid_to: dt.date | None = None
) -> list[Effect]:
    """What a new discount would take off the enrollment's charges already issued."""
    charges = [
        c
        for c in Charge.objects.filter(
            enrollment=enrollment, kind__in=(Charge.Kind.MONTHLY, Charge.Kind.INSTALLMENT)
        )
        .prefetch_related("discounts")
        .order_by("due_date", "id")
        if _covered(c, valid_from, valid_to)
    ]
    if not charges:
        return []
    nets = dict(ChargeNet.objects.filter(pk__in=[c.pk for c in charges]).values_list("pk", "net"))
    step = ledger.step()
    shares = {}
    if kind == "fixed":
        parts = [c for c in charges if c.kind == Charge.Kind.INSTALLMENT]
        # A fixed discount on an installment course lowers the course total, spread over the
        # parts it covers like the price split (SPEC 6.4.4).
        shares = dict(
            zip(
                [c.pk for c in parts],
                disc.spread(value, [c.amount for c in parts], step),
                strict=True,
            )
        )
    out = []
    for c in charges:
        rules = [
            disc.Rule(
                key=None,
                kind=d.kind,
                value=d.value if d.kind == "percent" else d.amount,
            )
            for d in c.discounts.all()
        ]
        mine = shares.get(c.pk, value)
        new = disc.Rule(key="new", kind=kind, value=mine)
        amount = dict((k, a) for k, a in disc.lines(c.amount, [*rules, new], step) if k == "new")
        take = min(amount.get("new", 0), max(nets.get(c.pk, 0), 0))
        if take > 0:
            out.append(Effect(charge=c, net=nets[c.pk], delta=-take))
    return out


def assign(
    *,
    actor,
    enrollment,
    discount_type: DiscountType,
    valid_from: dt.date,
    valid_to: dt.date | None = None,
    value: int | None = None,
    reason: str = "",
    apply_to_issued: bool = True,
) -> DiscountAssignment:
    """Add a discount. With `apply_to_issued`, also lower the charges already issued from its
    start date (see the module docstring); the person saw them on the confirmation step."""
    require_perm(actor, "billing.discount.assign")
    ensure_branch_access(actor, enrollment.group.branch_id)
    if not discount_type.is_active:
        raise ValidationError(_("This discount type is not active."))
    model = "monthly" if enrollment.group.course.is_monthly else "installment"
    if discount_type.applies_to not in (model, "any"):
        raise ValidationError(_("This discount doesn't apply to this course."))
    if value is None or value == discount_type.value:
        value = discount_type.value
    else:
        if not discount_type.allow_custom_value:
            raise ValidationError(_("This discount has a fixed value."))
        if not has_perm(actor, "billing.discount.custom"):
            raise PermissionDenied
    if value <= 0 or (discount_type.kind == "percent" and value > 10_000):
        raise ValidationError(_("A percent must be above 0 and at most 100."))
    if valid_to and valid_to < valid_from:
        raise ValidationError(_("The end date must be after the start date."))
    with transaction.atomic():
        row = DiscountAssignment.objects.create(
            enrollment=enrollment,
            discount_type=discount_type,
            value=value,
            valid_from=valid_from,
            valid_to=valid_to,
            reason=reason.strip(),
            created_by=actor,
        )
        audit.record(
            actor,
            "billing.discount.assign",
            row,
            after=audit.snapshot(row),
            branch_id=enrollment.group.branch_id,
            reason=row.reason,
        )
        if apply_to_issued:
            effects = effect_on_issued(
                enrollment=enrollment,
                kind=discount_type.kind,
                value=value,
                valid_from=valid_from,
                valid_to=valid_to,
            )
            for e in effects:
                ledger.adjust(
                    actor=actor,
                    charge=e.charge,
                    delta=e.delta,
                    kind=ChargeAdjustment.Kind.DISCOUNT,
                    suggested=e.delta,
                    reason=_("Discount: %(name)s") % {"name": discount_type.name},
                    rebuild=False,
                    discount=row,
                )
            if effects:
                rebuild_for_student(enrollment.student_id)
    return row


def _after(charge: Charge, last_day: dt.date) -> bool:
    """The charge belongs to the time after the discount's last day."""
    if charge.kind == Charge.Kind.MONTHLY and charge.period_month:
        return charge.period_month > last_day
    return charge.due_date > last_day


def effect_of_removal(assignment: DiscountAssignment, last_day: dt.date | None = None):
    """What giving the discount back would add to each charge: every charge it lowered
    (cancel), or only those after `last_day` (end). [Effect] with delta > 0."""
    charges = (
        Charge.objects.filter(
            enrollment_id=assignment.enrollment_id,
            kind__in=(Charge.Kind.MONTHLY, Charge.Kind.INSTALLMENT),
        )
        .prefetch_related("discounts", "adjustments")
        .order_by("due_date", "id")
    )
    taken = {}
    for c in charges:
        if last_day is not None and not _after(c, last_day):
            continue
        amount = sum(d.amount for d in c.discounts.all() if d.assignment_id == assignment.pk)
        amount -= sum(a.amount for a in c.adjustments.all() if a.discount_id == assignment.pk)
        if amount > 0:
            taken[c] = amount
    nets = dict(ChargeNet.objects.filter(pk__in=[c.pk for c in taken]).values_list("pk", "net"))
    return [Effect(charge=c, net=nets.get(c.pk, 0), delta=amount) for c, amount in taken.items()]


def _give_back(actor, assignment: DiscountAssignment, effects, reason: str) -> None:
    for e in effects:
        ledger.adjust(
            actor=actor,
            charge=e.charge,
            delta=e.delta,
            kind=ChargeAdjustment.Kind.DISCOUNT,
            suggested=e.delta,
            reason=reason,
            rebuild=False,
            discount=assignment,
        )
    if effects:
        rebuild_for_student(assignment.enrollment.student_id)


def end(*, actor, assignment: DiscountAssignment, valid_to: dt.date) -> DiscountAssignment:
    """The discount stops after `valid_to`; charges after that day get back what it took."""
    require_perm(actor, "billing.discount.assign")
    ensure_branch_access(actor, assignment.enrollment.group.branch_id)
    if valid_to < assignment.valid_from:
        raise ValidationError(_("The end date must be after the start date."))
    if assignment.cancelled_at:
        raise ValidationError(_("This discount is cancelled."))
    with transaction.atomic():
        assignment = DiscountAssignment.objects.select_for_update().get(pk=assignment.pk)
        before = audit.snapshot(assignment)
        assignment.valid_to = valid_to
        assignment.ended_by = actor
        assignment.ended_at = timezone.now()
        assignment.save(update_fields=["valid_to", "ended_by", "ended_at"])
        audit.record(
            actor,
            "billing.discount.end",
            assignment,
            before=before,
            after=audit.snapshot(assignment),
            branch_id=assignment.enrollment.group.branch_id,
        )
        _give_back(
            actor,
            assignment,
            effect_of_removal(assignment, last_day=valid_to),
            _("Discount ended: %(name)s") % {"name": assignment.discount_type.name},
        )
    return assignment


def cancel(*, actor, assignment: DiscountAssignment, reason: str) -> DiscountAssignment:
    """The discount was given by mistake: every charge it lowered gets it back, and it never
    applies again (§28)."""
    require_perm(actor, "billing.discount.assign")
    ensure_branch_access(actor, assignment.enrollment.group.branch_id)
    if not (reason or "").strip():
        raise ValidationError(_("Write the reason."))
    with transaction.atomic():
        assignment = DiscountAssignment.objects.select_for_update().get(pk=assignment.pk)
        if assignment.cancelled_at:
            raise ValidationError(_("This discount is cancelled."))
        before = audit.snapshot(assignment)
        assignment.cancelled_at = timezone.now()
        assignment.cancelled_by = actor
        assignment.cancel_reason = reason.strip()
        assignment.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason"])
        audit.record(
            actor,
            "billing.discount.cancel",
            assignment,
            before=before,
            after=audit.snapshot(assignment),
            branch_id=assignment.enrollment.group.branch_id,
            reason=assignment.cancel_reason,
        )
        _give_back(
            actor,
            assignment,
            effect_of_removal(assignment),
            _("Discount cancelled: %(name)s") % {"name": assignment.discount_type.name},
        )
    return assignment
