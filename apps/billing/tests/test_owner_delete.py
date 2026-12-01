"""The owner (Ega) deletes a payment, storno or refund out of every calculation (SPEC §30)."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, InternalError, connection, transaction

from apps.accounts import services as accounts
from apps.billing import selectors, services
from apps.billing.models import Allocation, Payment
from apps.billing.services.cash import day_report
from apps.core.models import AuditLog
from apps.core.roles import Role
from apps.students import services as st
from tests.factories import UserFactory

from .helpers import D

pytestmark = pytest.mark.django_db
TODAY = D(2026, 11, 16)
YESTERDAY = D(2026, 11, 15)


@pytest.fixture
def enrolled(admin_a, student, group):
    return st.enroll(actor=admin_a, student=student, group=group, start_date=D(2026, 10, 1))


def pay(actor, student, amount, method, day=TODAY):
    return services.payments.record_payment(
        actor=actor, student=student, amount=amount, method=method, paid_on=day
    )


def test_deleted_payment_counts_nowhere(director, admin_a, student, enrolled, cash, branch_a):
    start = selectors.balance(student.pk)
    p = pay(admin_a, student, 450_000, cash)
    assert day_report(branch_a.pk, TODAY)["total_net"] == 450_000
    services.payments.delete_payment(actor=director, payment=p, reason="Boshqa o'quvchi edi")
    p.refresh_from_db()
    assert p.status == Payment.Status.DELETED and p.deleted_by == director
    assert selectors.balance(student.pk) == start
    assert not Allocation.objects.filter(payment=p).exists()
    assert day_report(branch_a.pk, TODAY)["total_net"] == 0
    assert not selectors.payments_for(director).filter(pk=p.pk).exists()
    assert AuditLog.objects.filter(action="billing.payment.delete").exists()


def test_deleting_only_the_storno_gives_the_payment_back(
    director, admin_a, student, enrolled, cash, branch_a, clock
):
    """The owner's case: a real payment yesterday, a storno today by accident."""
    p = pay(admin_a, student, 450_000, cash, day=YESTERDAY)
    after_pay = selectors.balance(student.pk)
    storno = services.payments.reverse_payment(actor=director, payment=p, reason="xato")
    assert day_report(branch_a.pk, TODAY)["total_net"] == -450_000
    services.payments.delete_payment(actor=director, payment=storno, reason="Storno xato")
    assert day_report(branch_a.pk, TODAY)["total_net"] == 0  # today's minus is gone
    assert selectors.balance(student.pk) == after_pay  # the payment counts again
    assert Allocation.objects.filter(payment=p).exists()
    with pytest.raises(ValidationError):  # can't storno it again (the slot is used)
        services.payments.reverse_payment(actor=director, payment=p, reason="yana")


def test_deleting_a_payment_takes_its_storno(director, admin_a, student, enrolled, cash):
    start = selectors.balance(student.pk)
    p = pay(admin_a, student, 450_000, cash)
    storno = services.payments.reverse_payment(actor=director, payment=p, reason="xato")
    services.payments.delete_payment(actor=director, payment=p, reason="Umuman bo'lmagan")
    storno.refresh_from_db()
    assert storno.status == Payment.Status.DELETED
    assert selectors.balance(student.pk) == start


def test_closed_day_must_be_reopened_first(director, admin_a, student, enrolled, cash, branch_a):
    p = pay(admin_a, student, 450_000, cash)
    services.cash.close_day(actor=director, branch=branch_a, day=TODAY)
    with pytest.raises(ValidationError):
        services.payments.delete_payment(actor=director, payment=p, reason="x")
    services.cash.reopen_day(actor=director, branch=branch_a, day=TODAY, reason="o'chirish")
    services.payments.delete_payment(actor=director, payment=p, reason="x")
    services.cash.close_day(actor=director, branch=branch_a, day=TODAY)
    assert day_report(branch_a.pk, TODAY)["total_net"] == 0


def test_database_still_refuses_other_changes(admin_a, student, enrolled, cash):
    p = pay(admin_a, student, 450_000, cash)
    for sql in (
        "UPDATE billing_payment SET amount = 1 WHERE id = %s",
        "UPDATE billing_payment SET status = 'deleted' WHERE id = %s",  # no who/when/why
        "DELETE FROM billing_payment WHERE id = %s",
    ):
        with pytest.raises((IntegrityError, InternalError)), transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(sql, [p.pk])


def test_only_the_owner(director, admin_a, student, enrolled, cash, branch_a):
    p = pay(admin_a, student, 450_000, cash)
    with pytest.raises(PermissionDenied):
        services.payments.delete_payment(actor=admin_a, payment=p, reason="x")
    other = UserFactory(role=Role.DIRECTOR, branches=[branch_a])
    accounts.set_owner(actor=director, user=director, owner=True)
    director.refresh_from_db()
    with pytest.raises(PermissionDenied):  # once someone is the Ega, other Direktors can't
        services.payments.delete_payment(actor=other, payment=p, reason="x")
    services.payments.delete_payment(actor=director, payment=p, reason="x")
    with pytest.raises(ValidationError):
        services.payments.delete_payment(actor=director, payment=p, reason="x")


def test_screen(director, admin_a, student, enrolled, cash, login):
    p = pay(admin_a, student, 450_000, cash)
    url = f"/tolovlar/{p.pk}/ochirish/"
    assert url not in login(admin_a).get(f"/tolovlar/{p.pk}/").content.decode()
    c = login(director)
    assert url in c.get(f"/tolovlar/{p.pk}/").content.decode()
    resp = c.post(f"/tolovlar/{p.pk}/ochirish/", {"reason": "Xato kiritilgan"})
    assert resp.status_code == 302
    p.refresh_from_db()
    assert p.status == Payment.Status.DELETED
    assert c.get(f"/tolovlar/{p.pk}/").status_code == 404
