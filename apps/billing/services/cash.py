"""Daily cash report and close (docs/SPEC.md 6.4.9)."""

import dataclasses
import datetime as dt
from collections.abc import Callable

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.core import audit, dates
from apps.core.permissions import ensure_branch_access, require_perm

from ..models import (
    Allocation,
    CashDayClose,
    CashDayReopen,
    Charge,
    Payment,
    PaymentMethod,
    PaymentPart,
)
from . import allocation

# --- Extension point: other modules' money in the cash report (SPEC 17.4) ----------------


@dataclasses.dataclass(frozen=True)
class CashLine:
    """One movement of cash that is not a student payment (e.g. a counter sale)."""

    source: str  # CashSource.code
    method_id: int  # billing_payment_method row
    direction: str  # "in" | "out"
    amount: int  # > 0, whole so'm
    at: dt.datetime
    by_name: str
    description: str  # already translated
    kind_label: str = ""  # e.g. "Bekor qilish"; empty for a plain sale
    url: str = ""
    # The Kassa filter this line belongs to (SPEC §40): BOOKS for a book a student paid for on
    # the spot; empty means the source's own code.
    category: str = ""
    # A cancellation of an earlier line (SPEC §43): it takes its amount off the other side
    # (a cancelled sale lowers Kirim, a cancelled expense lowers Chiqim) instead of adding
    # to its own. `direction` is still the way the money goes now.
    cancels: bool = False

    @property
    def signed_amount(self) -> int:
        return self.amount if self.direction == "in" else -self.amount


@dataclasses.dataclass(frozen=True)
class CashSource:
    code: str
    label: object  # lazy Uzbek label, shown as a Kassa subtotal
    lines: Callable[[int, dt.date], list[CashLine]]  # (branch_id, day) -> lines
    # (since, until) -> {(branch_id, day)} with lines, so unclosed days are flagged too
    active_days: Callable[[dt.date, dt.date], set] | None = None
    order: int = 100
    slug: str = ""  # the Kassa filter's ?tur= value (Uzbek); empty means the code
    tone: str = "slate"  # the filter's colour, one of TONES


PAYMENTS_SOURCE = "payments"

# Kassa filters (SPEC §40). Students' payments split into money for courses and money for
# books and other extra charges; every other cash source is a filter of its own.
COURSE = "course"
BOOKS = "books"

# Colour of each filter: the row's stripe, its badge and the chip's dot. Literal class names,
# so Tailwind sees them; scales from the theme only (tests/test_ui_tokens.py).
TONES = {
    "violet": {
        "bar": "border-l-violet-500",
        "badge": "bg-violet-100 text-violet-800",
        "dot": "bg-violet-500",
    },
    "amber": {
        "bar": "border-l-amber-500",
        "badge": "bg-amber-100 text-amber-800",
        "dot": "bg-amber-500",
    },
    "sky": {"bar": "border-l-sky-500", "badge": "bg-sky-100 text-sky-800", "dot": "bg-sky-500"},
    "rose": {
        "bar": "border-l-rose-500",
        "badge": "bg-rose-100 text-rose-800",
        "dot": "bg-rose-500",
    },
    "emerald": {
        "bar": "border-l-emerald-500",
        "badge": "bg-emerald-100 text-emerald-800",
        "dot": "bg-emerald-500",
    },
    "slate": {
        "bar": "border-l-slate-400",
        "badge": "bg-slate-100 text-slate-700",
        "dot": "bg-slate-400",
    },
}
_sources: dict[str, CashSource] = {}


def register_cash_source(source: CashSource) -> None:
    if source.code == PAYMENTS_SOURCE:
        raise ValueError("reserved cash source code")
    _sources[source.code] = source


def cash_sources() -> list[CashSource]:
    return sorted(_sources.values(), key=lambda s: (s.order, s.code))


LOCK_NAMESPACE = 7_420_000  # pg advisory lock class for cash days (salaries use 7_410_001)


def lock_day(branch_id: int, day: dt.date) -> None:
    """Serialise every cash write and the close of one branch-day (call inside a transaction).

    The closed-day triggers only see committed closes; without this lock a payment committed
    while the day is being closed could land on the closed day outside its snapshot."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            [LOCK_NAMESPACE + branch_id % 10_000, day.toordinal()],
        )


def _side(direction: str, cancels: bool) -> tuple[str, int]:
    """Where a line counts in Kirim / Chiqim (SPEC §43): normally on its own side; a
    cancellation takes its amount off the opposite side. The net is the same either way."""
    if cancels:
        return ("in" if direction == "out" else "out"), -1
    return direction, 1


def day_report(branch_id: int, day: dt.date) -> dict:
    """Totals per method for the methods counted in the cash report, plus the transactions:
    student payments (`rows`) and the lines of registered cash sources (`extra_lines`)."""
    rows = list(
        Payment.objects.filter(branch_id=branch_id, paid_on=day, status=Payment.Status.CONFIRMED)
        .select_related("student", "method", "received_by", "reverses")
        .order_by("created_at", "id")
    )
    methods = {}
    for m in PaymentMethod.objects.filter(included_in_cash_close=True).order_by(
        "sort_order", "name"
    ):
        methods[m.pk] = {"method": m, "in": 0, "out": 0, "count": 0, "by": {}}
    sources = {PAYMENTS_SOURCE: _bucket(PAYMENTS_SOURCE, gettext_lazy("Students' payments"))}
    for p in rows:
        bucket = methods.get(p.method_id)
        if bucket is None:
            continue
        direction = "in" if p.kind == Payment.Kind.PAYMENT else "out"
        side, sign = _side(direction, p.kind == Payment.Kind.REVERSAL)
        for b in (bucket, sources[PAYMENTS_SOURCE]):
            b["count"] += 1
            b[side] += sign * p.amount
    extra = []
    for source in cash_sources():
        sources[source.code] = _bucket(source.code, source.label)
        for line in source.lines(branch_id, day):
            bucket = methods.get(line.method_id)
            if bucket is None:
                continue
            extra.append(line)
            side, sign = _side(line.direction, line.cancels)
            for b in (bucket, sources[source.code]):
                b["count"] += 1
                b[side] += sign * line.amount
    extra.sort(key=lambda line: line.at)
    shown = [p for p in rows if p.method_id in methods]
    entries = _entries(shown, extra, {pk: b["method"].name for pk, b in methods.items()})
    categories = _categories(entries)
    # Per method, what came in / went out through each Kassa section (SPEC §40): the same
    # sections as the filter, so a book is never counted as a course payment or a sale.
    order = {c["code"]: i for i, c in enumerate(categories)}
    for e in sorted(entries, key=lambda e: order[e["category"]]):
        side, sign = _side(e["direction"], e["cancels"])
        _add_by(methods[e["method_id"]], side, e["category"], e["label"], sign * e["amount"])
    lines = [
        dict(
            b,
            net=b["in"] - b["out"],
            in_by=[(label, a) for (d, _c), (label, a) in b["by"].items() if d == "in" and a],
            out_by=[(label, a) for (d, _c), (label, a) in b["by"].items() if d == "out" and a],
        )
        for b in methods.values()
        if b["count"] or b["method"].is_active
    ]
    return {
        "rows": shown,
        "extra_lines": extra,
        "entries": entries,
        "categories": categories,
        "sources": [dict(b, net=b["in"] - b["out"]) for b in sources.values()],
        "methods": lines,
        "total_in": sum(b["in"] for b in lines),
        "total_out": sum(b["out"] for b in lines),
        "total_net": sum(b["net"] for b in lines),
        "count": sum(b["count"] for b in lines),
    }


def categories() -> list[dict]:
    """The Kassa filters in order (SPEC §40): course and book payments, then each cash source."""
    out = [
        {
            "code": COURSE,
            "slug": "kurs",
            "label": gettext_lazy("Course payments"),
            "tone": "violet",
        },
        {"code": BOOKS, "slug": "kitob", "label": gettext_lazy("Book payments"), "tone": "amber"},
    ]
    out += [
        {"code": s.code, "slug": s.slug or s.code, "label": s.label, "tone": s.tone}
        for s in cash_sources()
    ]
    for c in out:
        c["colors"] = TONES.get(c["tone"], TONES["slate"])
    return out


def _book_share(payments: list[Payment]) -> dict[int, int]:
    """{payment id: so'm of it that went to books and other extra charges} (SPEC §40, §43).

    A payment that still counts pays what its allocation says (charges with no group that
    were added by hand or for a book). A cancelled one has no allocation left: its parts
    tell ("Kitoblar va boshqa hisoblar"); without parts, where it had gone is worked out as
    if it had not been cancelled."""
    ids = {p.pk for p in payments}
    if not ids:
        return {}
    share = dict.fromkeys(ids, 0)
    kinds = {}

    def add(pid, charge_id, amount):
        group_id, kind = kinds[charge_id]
        if group_id is None and kind == Charge.Kind.MANUAL:
            share[pid] += amount

    allocated = set()
    for pid, cid, amount, group_id, kind in Allocation.objects.filter(
        payment_id__in=ids
    ).values_list("payment_id", "charge_id", "amount", "charge__group_id", "charge__kind"):
        allocated.add(pid)
        kinds[cid] = (group_id, kind)
        add(pid, cid, amount)
    cancelled = set(
        Payment.objects.filter(
            reverses_id__in=ids - allocated,
            kind=Payment.Kind.REVERSAL,
            status=Payment.Status.CONFIRMED,
        ).values_list("reverses_id", flat=True)
    )
    with_parts = set(
        PaymentPart.objects.filter(payment_id__in=cancelled).values_list("payment_id", flat=True)
    )
    for pid, amount in PaymentPart.objects.filter(
        payment_id__in=with_parts, no_group=True
    ).values_list("payment_id", "amount"):
        share[pid] += amount
    by_student: dict[int, set[int]] = {}
    for p in payments:
        if p.pk in cancelled - with_parts:
            by_student.setdefault(p.student_id, set()).add(p.pk)
    for student_id, pids in by_student.items():
        went = allocation.had_paid(student_id, pids)
        charge_ids = {c for rows in went.values() for c in rows}
        kinds.update(
            (c, (g, k))
            for c, g, k in Charge.objects.filter(pk__in=charge_ids).values_list(
                "id", "group_id", "kind"
            )
        )
        for pid, rows in went.items():
            for cid, amount in rows.items():
                add(pid, cid, amount)
    return share


def _entries(payments: list[Payment], extra: list[CashLine], method_names: dict) -> list[dict]:
    """Every line of the day in time order, each with its Kassa filter (SPEC §40). A payment
    that paid both a course and a book is two lines with the same receipt."""
    bases = {p.reverses if p.kind == Payment.Kind.REVERSAL else p for p in payments}
    bases.discard(None)
    books = _book_share([b for b in bases if b.kind == Payment.Kind.PAYMENT])
    out = []
    for p in payments:
        direction = "in" if p.kind == Payment.Kind.PAYMENT else "out"
        base = p.reverses if p.kind == Payment.Kind.REVERSAL else p
        book = min(books.get(base.pk, 0), p.amount) if base else 0
        pieces = [(COURSE, p.amount - book), (BOOKS, book)]
        pieces = [(c, a) for c, a in pieces if a > 0]
        details = [p.receipt_number, method_names.get(p.method_id, ""), p.received_by.full_name]
        if p.kind != Payment.Kind.PAYMENT:
            details.append(str(p.get_kind_display()))
        for code, amount in pieces:
            out.append(
                {
                    "category": code,
                    "at": p.created_at,
                    "title": p.student.full_name,
                    "details": " · ".join(d for d in details if d),
                    "receipt": p.receipt_number,
                    "method": method_names.get(p.method_id, ""),
                    "method_id": p.method_id,
                    "by": p.received_by.full_name,
                    "kind_label": "" if p.kind == Payment.Kind.PAYMENT else p.get_kind_display(),
                    "direction": direction,
                    "cancels": p.kind == Payment.Kind.REVERSAL,
                    "amount": amount,
                    "signed": amount if direction == "in" else -amount,
                    "split": len(pieces) > 1,
                    "url": reverse("billing:payment", args=[p.pk]),
                }
            )
    for line in extra:
        details = [method_names.get(line.method_id, ""), line.by_name, str(line.kind_label)]
        out.append(
            {
                "category": line.category or line.source,
                "at": line.at,
                "title": line.description,
                "details": " · ".join(d for d in details if d),
                "receipt": "",
                "method": method_names.get(line.method_id, ""),
                "method_id": line.method_id,
                "by": line.by_name,
                "kind_label": line.kind_label,
                "direction": line.direction,
                "cancels": line.cancels,
                "amount": line.amount,
                "signed": line.signed_amount,
                "split": False,
                "url": line.url,
            }
        )
    out.sort(key=lambda e: e["at"])
    return out


def _categories(entries: list[dict]) -> list[dict]:
    """The filters with each one's money in, out and net for the day."""
    cats = categories()
    by_code = {c["code"]: dict(c, **{"in": 0, "out": 0, "count": 0}) for c in cats}
    for e in entries:
        c = by_code.get(e["category"])
        if c is None:  # a line tagged with a filter nobody registered: show it as its own
            meta = {"code": e["category"], "slug": e["category"], "label": e["category"]}
            c = by_code[e["category"]] = dict(meta, tone="slate", colors=TONES["slate"])
            c.update({"in": 0, "out": 0, "count": 0})
        side, sign = _side(e["direction"], e["cancels"])
        c[side] += sign * e["amount"]
        c["count"] += 1
    for c in by_code.values():
        c["net"] = c["in"] - c["out"]
    colors = {c["code"]: c["colors"] for c in by_code.values()}
    labels = {c["code"]: c["label"] for c in by_code.values()}
    for e in entries:
        e["colors"] = colors[e["category"]]
        e["label"] = labels[e["category"]]
    return list(by_code.values())


def _add_by(bucket: dict, direction: str, code: str, label, amount: int) -> None:
    """Per method: how much came in / went out through each Kassa section (course and book
    payments, sales, expenses, salaries...), so the Kassa can say what each "Chiqim" is."""
    key = (direction, code)
    old = bucket["by"].get(key, (label, 0))
    bucket["by"][key] = (label, old[1] + amount)


def _bucket(code: str, label) -> dict:
    return {"code": code, "label": label, "in": 0, "out": 0, "count": 0}


def snapshot(report: dict) -> dict:
    return {
        "methods": [
            {
                "method_id": b["method"].pk,
                "name": b["method"].name,
                "in": b["in"],
                "out": b["out"],
                "net": b["net"],
                "count": b["count"],
            }
            for b in report["methods"]
        ],
        "sources": [
            {k: b[k] for k in ("code", "in", "out", "net", "count")} for b in report["sources"]
        ],
        "total_in": report["total_in"],
        "total_out": report["total_out"],
        "total_net": report["total_net"],
        "count": report["count"],
    }


def close_day(*, actor, branch, day: dt.date, note: str = "") -> CashDayClose:
    """Lock the branch-day: no payment, reversal or refund dated that day afterwards."""
    require_perm(actor, "billing.cash.close")
    ensure_branch_access(actor, branch.pk)
    if day > dates.today():
        raise ValidationError(_("A future day can't be closed."))
    with transaction.atomic():
        lock_day(branch.pk, day)
        if CashDayClose.objects.in_force().filter(branch=branch, date=day).exists():
            raise ValidationError(_("This day is already closed."))
        totals = snapshot(day_report(branch.pk, day))
        close = CashDayClose.objects.create(
            branch=branch, date=day, closed_by=actor, totals=totals, note=note
        )
        audit.record(
            actor, "billing.cash_day.close", close, after={"date": day.isoformat(), **totals}
        )
    return close


def reopen_day(*, actor, branch, day: dt.date, reason: str) -> CashDayReopen:
    """Undo a close (Direktor, with a reason; SPEC §24). Payments, reversals and refunds can
    be dated that day again; closing it again stores a new snapshot. The close row stays."""
    require_perm(actor, "billing.cash.reopen")
    ensure_branch_access(actor, branch.pk)
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError(_("Write why the day is reopened."))
    with transaction.atomic():
        lock_day(branch.pk, day)
        close = CashDayClose.objects.in_force().filter(branch=branch, date=day).first()
        if close is None:
            raise ValidationError(_("This day is not closed."))
        reopen = CashDayReopen.objects.create(close=close, reopened_by=actor, reason=reason)
        audit.record(
            actor,
            "billing.cash_day.reopen",
            close,
            before={"date": day.isoformat(), **close.totals},
            branch_id=branch.pk,
            reason=reason,
        )
    return reopen
