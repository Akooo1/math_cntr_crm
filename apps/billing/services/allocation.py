"""FIFO allocation cache. The only writer of billing_allocation (CLAUDE.md money rules)."""

from django.db import transaction

from apps.students.models import EnrollmentEvent, Student

from ..domain.allocation import Money, OpenCharge, allocate
from ..models import Allocation, Charge, ChargeNet, Payment

# The key of "charges without a group" (books, extra charges, opening balances) in matching:
# a payment part made for them pays only them (SPEC §35); other group parts never do.
OTHER = -1


def move_chains(student_id: int) -> dict[int, int]:
    """{group id: chain id} for the groups this student was moved between within one course
    (SPEC §32). Money paid for one of them may pay the others' charges: the student owes one
    monthly fee, split between the groups only inside the system. Groups not in a chain are
    left out (they map to themselves)."""
    parent: dict[int, int] = {}

    def root(g: int) -> int:
        while parent.get(g, g) != g:
            g = parent[g]
        return g

    moves = EnrollmentEvent.objects.filter(
        enrollment__student_id=student_id,
        kind=EnrollmentEvent.Kind.MOVED_OUT,
        related_enrollment__isnull=False,
    ).values_list(
        "enrollment__group_id",
        "enrollment__group__course_id",
        "related_enrollment__group_id",
        "related_enrollment__group__course_id",
    )
    for old, old_course, new, new_course in moves:
        if old_course == new_course and old != new:
            a, b = root(old), root(new)
            parent.setdefault(a, a)
            parent.setdefault(b, b)
            parent[max(a, b)] = min(a, b)
    return {g: root(g) for g in parent}


def _part_key(part, chain) -> int | None:
    if part is None:
        return None  # a payment without parts: oldest charges first
    if part.no_group:
        return OTHER
    if part.group_id is None:
        return None  # "oldest debt first"
    return chain.get(part.group_id, part.group_id)


def _compute(student_id: int, as_if_live: frozenset = frozenset()):
    """Who-paid-what for one student, from the ledger: ({(payment, charge): amount}, credit).
    `as_if_live`: cancelled payments to count as if they had not been cancelled (only for
    reading where they had gone, SPEC §43; never written)."""
    created = dict(Charge.objects.filter(student_id=student_id).values_list("id", "created_at"))
    chain = move_chains(student_id)
    charges = [
        OpenCharge(
            id=n.charge_id,
            due_date=n.due_date,
            order=(created[n.charge_id], n.charge_id),
            net=n.net,
            group_id=OTHER if n.group_id is None else chain.get(n.group_id, n.group_id),
        )
        for n in ChargeNet.objects.filter(student_id=student_id, net__gt=0)
    ]
    confirmed = Payment.objects.filter(student_id=student_id, status=Payment.Status.CONFIRMED)
    reversed_ids = set(
        confirmed.filter(kind=Payment.Kind.REVERSAL).values_list("reverses_id", flat=True)
    )
    live = list(
        confirmed.filter(kind=Payment.Kind.PAYMENT)
        .exclude(pk__in=reversed_ids - set(as_if_live))
        .prefetch_related("parts")
    )
    payments = []
    for p in live:
        # A payment split between courses is one Money per part (SPEC §27); without parts
        # it pays the oldest charges of any group (6.4.6).
        parts = list(p.parts.all()) or [None]
        for i, part in enumerate(parts):
            payments.append(
                Money(
                    id=p.pk,
                    paid_on=p.paid_on,
                    order=(p.created_at, p.pk, i),
                    amount=part.amount if part else p.amount,
                    group_id=_part_key(part, chain),
                )
            )
    refunded = sum(confirmed.filter(kind=Payment.Kind.REFUND).values_list("amount", flat=True))
    rows, credit = allocate(charges, payments, refunded)
    merged: dict[tuple[int, int], int] = {}
    for p, c, a in rows:  # two parts of one payment can pay the same charge
        merged[(p, c)] = merged.get((p, c), 0) + a
    return merged, credit


def had_paid(student_id: int, payment_ids: set[int]) -> dict[int, dict[int, int]]:
    """{payment: {charge: amount}} for cancelled payments, as if they still counted: where
    the money had gone. Reads only; the Kassa uses it to keep a cancelled book payment a book
    payment (SPEC §43)."""
    merged, _credit = _compute(student_id, frozenset(payment_ids))
    out: dict[int, dict[int, int]] = {pid: {} for pid in payment_ids}
    for (p, c), a in merged.items():
        if p in out:
            out[p][c] = a
    return out


def rebuild_for_student(student_id: int) -> int:
    """Recompute who-paid-what for one student under a row lock. Returns credit left."""
    with transaction.atomic():
        Student.objects.select_for_update().filter(pk=student_id).first()
        merged, credit = _compute(student_id)
        Allocation.objects.filter(charge__student_id=student_id).delete()
        Allocation.objects.bulk_create(
            Allocation(payment_id=p, charge_id=c, amount=a) for (p, c), a in merged.items()
        )
    return credit
