"""FIFO allocation of payments to charges (docs/SPEC.md 6.4.6). Pure functions.

Recomputed from scratch for a student whenever their ledger changes, so it can't drift.
"""

import datetime as dt
from dataclasses import dataclass


@dataclass(frozen=True)
class OpenCharge:
    id: int
    due_date: dt.date
    order: tuple  # (created_at, id) tie-breaker
    net: int
    group_id: int | None = None


@dataclass(frozen=True)
class Money:
    id: int
    paid_on: dt.date
    order: tuple
    amount: int
    # A payment made for one group (owner's request): it pays only that group's charges, and
    # what is left stays for that group's next charges. None = oldest charges first, any group.
    group_id: int | None = None


def allocate(
    charges: list[OpenCharge], payments: list[Money], refunded: int = 0
) -> tuple[list[tuple[int, int, int]], int]:
    """Returns ([(payment_id, charge_id, amount)], credit_left).

    `payments` are confirmed, not reversed. `refunded` (money paid back) is taken from the
    newest payments first, so it never funds a charge. Payments are applied oldest first; each
    one fills the oldest open charges it may pay (all of them, or only its group's). Without
    group payments this is the plain FIFO matching of SPEC 6.4.6.
    """
    pool = sorted(payments, key=lambda p: (p.paid_on, p.order))
    available = [[p, p.amount] for p in pool]
    left = refunded
    for item in reversed(available):
        take = min(item[1], left)
        item[1] -= take
        left -= take
        if not left:
            break
    ordered = sorted(charges, key=lambda c: (c.due_date, c.order))
    position = {c.id: i for i, c in enumerate(ordered)}
    remaining = {c.id: c.net for c in ordered}
    rows: list[tuple[int, int, int, int, int]] = []  # (charge pos, payment pos, pid, cid, amt)
    credit = 0
    for pi, (payment, amount) in enumerate(available):
        for charge in ordered:
            if amount == 0:
                break
            if payment.group_id is not None and charge.group_id != payment.group_id:
                continue
            need = remaining[charge.id]
            if need <= 0:
                continue
            take = min(amount, need)
            rows.append((position[charge.id], pi, payment.id, charge.id, take))
            remaining[charge.id] -= take
            amount -= take
        credit += amount
    rows.sort()
    return [(pid, cid, amt) for _c, _p, pid, cid, amt in rows], credit
