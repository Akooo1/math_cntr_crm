"""Billing's hook into the enrollment lifecycle (docs/SPEC.md 6.4.2-6.4.4, Q-4..Q-10).

Registered with students.services.register_enrollment_extension. For every enroll / move /
freeze / unfreeze / leave it shows the money consequences on the confirmation step, the admin
accepts each suggested amount or types another one (a reason is then required), and the
result is written inside the same transaction as the enrollment change.
"""

import datetime as dt
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils.translation import gettext as _

from apps.core import audit, dates, money
from apps.core.datemath import month_start
from apps.core.permissions import has_perm
from apps.students.models import Enrollment

from .domain import discounts as disc
from .models import Charge, DiscountAssignment, DiscountType
from .services import installments, ledger
from .services.allocation import rebuild_for_student
from .services.monthly import (
    Line,
    due_date_for,
    monthly_price,
    planned_lessons,
    side_lines,
)

ADJ_KIND = {
    "leave": "proration_leave",
    "freeze": "proration_freeze",
    "unfreeze": "proration_join",
    "move": "move",
}


@dataclass
class Side:
    title: str
    lines: list[Line] = field(default_factory=list)
    templates: list = field(default_factory=list)  # installment enroll: [(template, price, rows)]
    chosen_template: int | None = None
    cancel_parts: list = field(default_factory=list)  # [(charge, net)]
    cancel_rows: list = field(default_factory=list)  # [(charge, net, checked)] for display
    enrollment: Enrollment | None = None
    group: object = None


def _freezes(e: Enrollment) -> list[tuple]:
    return [(f.from_date, f.to_date) for f in e.freezes.all()]


def _until(day):
    return max(dates.today(), day)


def _discount_choice(action, data):
    """(DiscountType, value) chosen on the enroll step, or (None, None)."""
    if not data or not data.get("x_discount"):
        return None, None
    dtype = DiscountType.objects.filter(pk=data.get("x_discount"), is_active=True).first()
    if dtype is None:
        return None, None
    value = dtype.value
    raw = (data.get("x_discount_value") or "").strip()
    if raw and dtype.allow_custom_value:
        from .forms import parse_percent_bp

        try:
            value = parse_percent_bp(raw) if dtype.kind == "percent" else money.parse_amount(raw)
        except ValueError:
            value = dtype.value
    return dtype, value


def _monthly_side(
    prefix,
    title,
    *,
    group,
    enrollment,
    start,
    end,
    freezes,
    from_day,
    new_until,
    first_day,
    extra_rules=(),
):
    lines = side_lines(
        prefix=prefix,
        group=group,
        enrollment=enrollment,
        start=start,
        end=end,
        freezes=freezes,
        from_month=month_start(from_day),
        new_until=new_until,
        first_day=first_day,
        extra_rules=list(extra_rules),
    )
    return Side(title=title, lines=lines, enrollment=enrollment, group=group)


def _cancel_side(title, e: Enrollment, after_day):
    plan = getattr(e, "installment_plan", None)
    if plan is None:
        return None
    parts = [(c, ledger.net_of(c)) for c in installments.open_parts(plan) if c.due_date > after_day]
    return Side(title=title, cancel_parts=parts, enrollment=e, group=e.group) if parts else None


def _install_side(title, group, start, data, extra_rules, enrollment=None):
    side = Side(title=title, group=group, enrollment=enrollment)
    templates = installments.templates_for(group)
    chosen = None
    if data and data.get("x_template"):
        chosen = next((t for t in templates if str(t.pk) == data.get("x_template")), None)
    chosen = chosen or (templates[0] if templates else None)
    side.chosen_template = chosen.pk if chosen else None
    for t in templates:
        price, rows = installments.preview(group, t, start, extra_rules)
        side.templates.append((t, price, rows))
    if not templates:
        side.lines.append(
            Line(
                key="ierr",
                kind="error",
                message=_("No active installment template fits this course. Add one in Settings."),
            )
        )
    elif side.templates[0][1] is None:
        side.lines.append(
            Line(
                key="ierr",
                kind="error",
                message=_("The course %(course)s has no full price for %(day)s.")
                % {"course": group.course.name, "day": dates.format_date(start)},
            )
        )
    return side


def _model(course) -> str:
    return "monthly" if course.is_monthly else "installment"


def old_discounts(e: Enrollment, day, target) -> list[tuple]:
    """Discounts of the enrollment being moved that still run on the move day:
    [(assignment, fits the new group's course)] (SPEC §32: asked on the move screen)."""
    rows = (
        DiscountAssignment.objects.filter(enrollment=e, cancelled_at__isnull=True)
        .exclude(valid_to__lt=day)
        .select_related("discount_type")
        .order_by("valid_from", "id")
    )
    model = _model(target.course)
    return [(a, a.discount_type.applies_to in (model, "any")) for a in rows]


def _keep_checked(assignment, data) -> bool:
    if not data or not data.get("x_seen"):
        return True  # default: keep the discount
    return data.get(f"x_kd{assignment.pk}") == "1"


def kept_discounts(e: Enrollment, day, target, data) -> list:
    return [a for a, fits in old_discounts(e, day, target) if fits and _keep_checked(a, data)]


def _safe_value(line: Line, data) -> int:
    try:
        return _value(line, data)
    except ValidationError:
        return line.suggested


def _split_month(old: Side | None, new: Side, e: Enrollment, target, day, data) -> None:
    """Same course (SPEC §32): for every month the old group already charged at the new
    group's price, the old group keeps the part before the move and the new group gets the
    rest of that month (net, no discount lines), so the student owes exactly one monthly fee.
    Months the old group never charged keep the normal join proration."""
    old_lines = {ln.month: ln for ln in (old.lines if old else []) if ln.kind == "adjust"}
    new_lines = {ln.month: ln for ln in new.lines if ln.kind == "new"}
    for charge in Charge.objects.filter(enrollment=e, kind=Charge.Kind.MONTHLY).order_by(
        "period_month"
    ):
        month = charge.period_month
        if month is None or month < month_start(day):
            continue
        price = monthly_price(target, max(day, month))
        if price is None or price.amount != charge.base_amount:
            continue  # another price: both sides are prorated (6.4.2)
        current = ledger.net_of(charge)
        line = old_lines.get(month)
        rest = current - (current if line is None else _safe_value(line, data))
        existing = new_lines.get(month)
        if rest <= 0:
            if existing is not None:
                new.lines.remove(existing)
            continue
        if existing is None:
            existing = Line(
                key=f"nn{month:%Y%m}",
                kind="new",
                month=month,
                group=target,
                base_amount=price.amount,
                price=price,
                due_date=due_date_for(month, day),
                total=len(planned_lessons(target, month)),
            )
            new.lines.append(existing)
        existing.suggested = rest
        existing.discount_lines = []
        existing.remainder = True
        existing.note = _("Rest of the month after moving from %(group)s") % {"group": e.group.name}
    new.lines.sort(key=lambda ln: (ln.month or dt.date.min, ln.key))


def compute(action, data=None, *, result=None) -> list[Side]:
    """Sides with lines. Before the action (`result` None) the new state is simulated from
    the action; after it (`result` given) the real database state is used."""
    k, day = action.kind, action.effective_date
    after = result is not None
    sides: list[Side] = []
    if k == "enroll":
        group = action.group
        dtype, value = _discount_choice(action, data)
        extra = (
            [] if after or dtype is None else [disc.Rule(key=dtype, kind=dtype.kind, value=value)]
        )
        new_e = result.enrollment if after else None
        if group.course.is_monthly:
            sides.append(
                _monthly_side(
                    "n",
                    group.name,
                    group=group,
                    enrollment=new_e,
                    start=day,
                    end=None,
                    freezes=[],
                    from_day=day,
                    new_until=_until(day),
                    first_day=day,
                    extra_rules=extra,
                )
            )
        else:
            if after:
                extra = ledger.rules_for(ledger.assignments_on(new_e.pk, day))
            sides.append(_install_side(group.name, group, day, data, extra, new_e))
        return sides

    e = Enrollment.objects.select_related("group", "group__course").get(pk=action.enrollment.pk)
    group = e.group
    if k in ("leave", "freeze", "unfreeze"):
        if not group.course.is_monthly:
            if k == "leave":
                side = _cancel_side(group.name, e, day)
                if side:
                    sides.append(side)
            return sides  # freezing doesn't change an installment plan
        freezes = _freezes(e)
        end = e.end_date
        if not after:
            if k == "leave":
                end = day
            elif k == "freeze":
                freezes.append((day, None))
            else:
                freezes = [(f, day if t is None else t) for f, t in freezes]
        until = _until(day) if k == "unfreeze" else None
        sides.append(
            _monthly_side(
                "o",
                group.name,
                group=group,
                enrollment=e,
                start=e.start_date,
                end=end,
                freezes=freezes,
                from_day=day,
                new_until=until,
                first_day=day if k == "unfreeze" else None,
            )
        )
        return sides

    # move
    target = action.group
    new_e = result.enrollment if after else None
    same_course = target.course_id == group.course_id
    # Kept discounts: before the move they are previewed as rules; after it they are real
    # assignments of the new enrollment (written by apply() before this runs).
    kept = (
        []
        if after
        else [
            disc.Rule(key=a.discount_type, kind=a.discount_type.kind, value=a.value)
            for a in kept_discounts(e, day, target, data)
        ]
    )
    if group.course.is_monthly:
        old = _monthly_side(
            "o",
            group.name,
            group=group,
            enrollment=e,
            start=e.start_date,
            end=day,
            freezes=_freezes(e),
            from_day=day,
            new_until=None,
            first_day=None,
        )
    else:
        old = None if same_course else _cancel_side(group.name, e, day)
    if target.course.is_monthly:
        new = _monthly_side(
            "n",
            target.name,
            group=target,
            enrollment=new_e,
            start=day,
            end=None,
            freezes=[],
            from_day=day,
            new_until=_until(day),
            first_day=day,
            extra_rules=kept,
        )
    else:
        rules = ledger.rules_for(ledger.assignments_on(new_e.pk, day)) if after else kept
        new = None if same_course else _install_side(target.name, target, day, data, rules, new_e)
    if same_course and group.course.is_monthly:
        _split_month(old, new, e, target, day, data)
    return [s for s in (old, new) if s and (s.lines or s.cancel_parts or s.templates)]


def _value(line: Line, data) -> int:
    if not data or f"x_{line.key}" not in data:
        return line.suggested
    try:
        return money.parse_amount(data.get(f"x_{line.key}"))
    except ValueError as exc:
        raise ValidationError(_("Enter a whole amount in so'm, for example 450 000.")) from exc


def _cancel_checked(charge, data) -> bool:
    if not data or not data.get("x_seen"):
        return True  # default: cancel future parts
    return data.get(f"x_cp{charge.pk}") == "1"


def errors_for(sides, data) -> list[str]:
    errors = []
    reason = (data.get("x_reason") or "").strip() if data else ""
    differs = False
    for side in sides:
        for line in side.lines:
            if line.kind == "error":
                errors.append(line.message)
                continue
            try:
                value = _value(line, data)
            except ValidationError as exc:
                errors.extend(exc.messages)
                continue
            if value < 0:
                errors.append(_("The amount can't be negative."))
            differs |= value != line.suggested
        for charge, _net in side.cancel_parts:
            differs |= not _cancel_checked(charge, data)
    if differs and not reason:
        errors.append(_("You changed a suggested amount: write the reason."))
    return errors


class BillingExtension:
    key = "billing"
    template = "billing/_enrollment_confirm.html"

    def preview(self, action, data=None):
        sides = compute(action, data)
        keep = []
        if action.kind == "move":
            e = action.enrollment
            keep = [
                (a, fits, fits and _keep_checked(a, data))
                for a, fits in old_discounts(e, action.effective_date, action.group)
            ]
        if not sides and not keep:
            return None
        for side in sides:
            for line in side.lines:
                line.posted = (data or {}).get(f"x_{line.key}", "")
            side.cancel_rows = [(c, net, _cancel_checked(c, data)) for c, net in side.cancel_parts]
        discount_types = []
        if action.kind == "enroll":
            model = "monthly" if action.group.course.is_monthly else "installment"
            discount_types = DiscountType.objects.filter(
                is_active=True, applies_to__in=[model, "any"]
            )
        return {
            "sides": sides,
            "data": data or {},
            "discount_types": discount_types,
            "keep_discounts": keep,
            "errors": errors_for(sides, data) if data and data.get("tasdiq") else [],
        }

    def validate(self, action, data):
        return errors_for(compute(action, data), data)

    def apply(self, action, data, *, actor, result):
        reason = (data.get("x_reason") or "").strip() if data else ""
        student = action.student
        if action.kind == "enroll":
            dtype, value = _discount_choice(action, data)
            if dtype is not None:
                if value != dtype.value and not has_perm(actor, "billing.discount.custom"):
                    raise PermissionDenied
                DiscountAssignment.objects.create(
                    enrollment=result.enrollment,
                    discount_type=dtype,
                    value=value,
                    valid_from=action.effective_date,
                    reason=reason,
                    created_by=actor,
                )
        if action.kind == "move":
            old_e = result.closed
            for a in kept_discounts(old_e, action.effective_date, action.group, data):
                row = DiscountAssignment.objects.create(
                    enrollment=result.enrollment,
                    discount_type=a.discount_type,
                    value=a.value,
                    valid_from=max(action.effective_date, a.valid_from),
                    valid_to=a.valid_to,
                    reason=_("Kept when moving from %(group)s") % {"group": old_e.group.name},
                    created_by=actor,
                )
                audit.record(
                    actor,
                    "billing.discount.assign",
                    row,
                    after=audit.snapshot(row),
                    branch_id=action.group.branch_id,
                    reason=row.reason,
                )
        sides = compute(action, data, result=result)
        errors = (
            errors_for(sides, data)
            if data
            else [ln.message for s in sides for ln in s.lines if ln.kind == "error"]
        )
        if errors:
            raise ValidationError(errors)
        adj_kind = ADJ_KIND.get(action.kind, "correction")
        for side in sides:
            enrollment = side.enrollment or result.enrollment
            for line in side.lines:
                from .services.monthly import apply_line

                apply_line(
                    line,
                    actor=actor,
                    value=_value(line, data),
                    reason=reason,
                    student=student,
                    enrollment=enrollment,
                    adj_kind=adj_kind,
                )
            for charge, net in side.cancel_parts:
                if _cancel_checked(charge, data):
                    ledger.adjust(
                        actor=actor,
                        charge=charge,
                        delta=-net,
                        kind="cancellation",
                        reason=reason or _("Left the course"),
                        rebuild=False,
                    )
            if side.templates and side.chosen_template:
                template = next(t for t, _p, _r in side.templates if t.pk == side.chosen_template)
                installments.create_plan(actor=actor, enrollment=enrollment, template=template)
        rebuild_for_student(student.pk)
