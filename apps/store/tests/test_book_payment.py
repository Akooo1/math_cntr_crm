"""SPEC §35: a book given on account can be paid by itself. The payment screen shows a
"Kitoblar va boshqa hisoblar" row (also for a student in one group); money put there pays
only charges without a group, never an older monthly fee. Clock: Monday 16.11.2026."""

import pytest

from apps.billing import selectors as billing_selectors
from apps.billing import services as billing
from apps.billing.models import PaymentMethod, PaymentPart
from apps.billing.services.payments import NO_GROUP
from apps.billing.tests.helpers import MWF, D
from apps.store import selectors, services
from apps.store.models import Product
from apps.store.tests.factories import make_product, receive
from apps.students import services as st
from tests.factories import make_group, make_student, page_text

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(clock, director, admin_a, branch_a, monthly):
    book = make_product(director, "Matematika kitobi", 60_000, kind=Product.Kind.BOOK)
    receive(director, branch_a, book, 10)
    g1 = make_group(admin_a, branch_a, course=monthly, start=D(2026, 9, 1), days=MWF)
    g2 = make_group(admin_a, branch_a, course=monthly, start=D(2026, 9, 1), days=(2, 4))
    return {"book": book, "g1": g1, "g2": g2}


def student_with_book(admin_a, branch_a, groups, book, give=True):
    s = make_student(admin_a, branch_a)
    for g in groups:
        st.enroll(actor=admin_a, student=s, group=g, start_date=D(2026, 11, 2))
    if give:
        services.give_book(actor=admin_a, student=s, product=book)
    return s


def book_status(director, student):
    return selectors.student_books(director, student)[0]["status"]


def cash():
    return PaymentMethod.objects.get(name="Naqd")


def test_one_group_student_sees_and_pays_the_book(setup, director, admin_a, branch_a, login):
    s = student_with_book(admin_a, branch_a, [setup["g1"]], setup["book"])
    c = login(admin_a)
    page = page_text(c.get(f"/tolovlar/yangi/?oquvchi={s.pk}")).replace(" ", " ")
    assert "Kitoblar va boshqa hisoblar" in page and "60 000" in page
    resp = c.post(
        f"/tolovlar/yangi/?oquvchi={s.pk}",
        {
            "student": s.pk,
            "pick_kitob": "on",
            "part_kitob": "60 000",
            "method": cash().pk,
            "paid_on": "16.11.2026",
        },
    )
    assert resp.status_code == 302
    assert book_status(director, s) == "paid"
    acct = billing_selectors.account(director, s)
    assert acct.open_total == 450_000  # the monthly fee is still unpaid
    part = PaymentPart.objects.get()
    assert part.no_group and part.group is None
    receipt = page_text(c.get(f"/tolovlar/{part.payment_id}/chek/"))
    assert "Kitoblar va boshqa hisoblar" in receipt


def test_before_the_fix_the_money_went_to_the_older_fee(setup, director, admin_a, branch_a):
    s = student_with_book(admin_a, branch_a, [setup["g1"]], setup["book"])
    billing.payments.record_payment(
        actor=admin_a, student=s, amount=60_000, method=cash(), paid_on=D(2026, 11, 16)
    )
    assert book_status(director, s) == "open"  # oldest first: the fee due 02.11


def test_books_money_never_pays_a_monthly_fee(setup, director, admin_a, branch_a):
    s = student_with_book(admin_a, branch_a, [setup["g1"]], setup["book"])
    billing.payments.record_payment(
        actor=admin_a,
        student=s,
        amount=100_000,
        method=cash(),
        paid_on=D(2026, 11, 16),
        parts=[(NO_GROUP, 100_000)],
    )
    assert book_status(director, s) == "paid"
    assert billing_selectors.account(director, s).open_total == 450_000
    # Owes 450 000 + 60 000, paid 100 000; the 40 000 left waits for the next book.
    assert billing_selectors.balance(s.pk) == -410_000


def test_two_groups_and_a_book_in_one_payment(setup, director, admin_a, branch_a, login):
    s = student_with_book(admin_a, branch_a, [setup["g1"], setup["g2"]], setup["book"])
    page = page_text(login(admin_a).get(f"/tolovlar/yangi/?oquvchi={s.pk}"))
    assert "Kitoblar va boshqa hisoblar" in page
    billing.payments.record_payment(
        actor=admin_a,
        student=s,
        amount=510_000,
        method=cash(),
        paid_on=D(2026, 11, 16),
        parts=[(setup["g1"], 450_000), (NO_GROUP, 60_000)],
    )
    assert book_status(director, s) == "paid"
    assert billing_selectors.account(director, s).open_total == 450_000  # the second group


def test_oldest_first_and_books_parts_together(setup, director, admin_a, branch_a):
    s = student_with_book(admin_a, branch_a, [setup["g1"]], setup["book"])
    billing.payments.record_payment(
        actor=admin_a,
        student=s,
        amount=110_000,
        method=cash(),
        paid_on=D(2026, 11, 16),
        parts=[(None, 50_000), (NO_GROUP, 60_000)],
    )
    assert PaymentPart.objects.count() == 2
    assert book_status(director, s) == "paid"


def test_no_book_no_change(setup, admin_a, branch_a, login):
    s = student_with_book(admin_a, branch_a, [setup["g1"]], setup["book"], give=False)
    form = login(admin_a).get(f"/tolovlar/yangi/?oquvchi={s.pk}").context["form"]
    assert not form.split and "amount" in form.fields
