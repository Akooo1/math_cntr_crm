"""A student who studies in several branches (owner's request, docs/SPEC.md §38): one card
with a home branch, groups in any branch. Branch B's staff reach a branch-A student only by
typing their phone; after that they see them, enrol them, take payments into branch B's Kassa
and give books from branch B's stock. Clock: Monday 16.11.2026 10:00 Tashkent."""

# ruff: noqa: F811
import pytest
from django.http import Http404

from apps.billing import services as billing_services
from apps.billing.models import Charge
from apps.billing.tests.helpers import MWF, D, cash, clock, monthly  # noqa: F401
from apps.core.roles import Role
from apps.students import selectors
from apps.students import services as st
from tests.factories import UserFactory, make_group, make_student, page_text

pytestmark = pytest.mark.django_db
PHONE = "+998901112233"


@pytest.fixture
def admin_b(branch_b):
    return UserFactory(role=Role.BRANCH_ADMIN, branches=[branch_b], full_name="Admin B")


@pytest.fixture
def setup(clock, admin_a, admin_b, branch_a, branch_b, monthly):
    student = make_student(admin_a, branch_a, phone=PHONE, last_name="Ikkifilial")
    group_a = make_group(admin_a, branch_a, course=monthly, start=D(2026, 9, 1), days=MWF)
    group_b = make_group(admin_b, branch_b, course=monthly, start=D(2026, 9, 1), days=(2, 4))
    return {"student": student, "a": group_a, "b": group_b}


def test_branch_b_reaches_the_student_only_by_phone(setup, admin_b, login):
    s = setup["student"]
    c = login(admin_b)
    assert c.get(f"/oquvchilar/{s.pk}/").status_code == 404
    assert c.get(f"/oquvchilar/{s.pk}/guruhga-qoshish/").status_code == 404
    assert c.get(f"/oquvchilar/{s.pk}/guruhga-qoshish/?telefon=901234567").status_code == 404
    box = c.get("/oquvchilar/dublikat/?phone=90+111+22+33").content.decode()
    link = f"/oquvchilar/{s.pk}/guruhga-qoshish/?telefon=%2B998901112233"
    assert link in box and "Ikkifilial" in box
    page = c.get(link)
    assert page.status_code == 200
    assert list(page.context["form"].fields["group"].queryset) == [setup["b"]]


def test_enrolled_in_branch_b_charged_there_and_seen_by_both(setup, admin_a, admin_b, login):
    s, group_b = setup["student"], setup["b"]
    st.enroll(actor=admin_b, student=s, group=group_b, start_date=D(2026, 11, 17))
    charge = Charge.objects.get(student=s, group=group_b)
    assert charge.branch_id == group_b.branch_id  # branch B's money
    assert s in selectors.students_for(admin_b)
    assert s in selectors.students_for(admin_a)  # still the home branch's card
    assert login(admin_b).get(f"/oquvchilar/{s.pk}/").status_code == 200


def test_branch_b_takes_payment_into_its_own_kassa(setup, admin_a, admin_b, cash):
    s, group_b = setup["student"], setup["b"]
    st.enroll(actor=admin_b, student=s, group=group_b, start_date=D(2026, 11, 17))
    p = billing_services.payments.record_payment(
        actor=admin_b, student=s, amount=100_000, method=cash, paid_on=D(2026, 11, 16)
    )
    assert p.branch_id == group_b.branch_id and p.receipt_number.startswith("YU")
    home = billing_services.payments.record_payment(
        actor=admin_a, student=s, amount=50_000, method=cash, paid_on=D(2026, 11, 16)
    )
    assert home.branch_id == s.branch_id


def test_without_a_group_there_branch_b_takes_no_money(setup, admin_b, cash):
    with pytest.raises(Http404):
        billing_services.payments.record_payment(
            actor=admin_b,
            student=setup["student"],
            amount=1000,
            method=cash,
            paid_on=D(2026, 11, 16),
        )


def test_book_from_branch_b_stock(setup, director, admin_b):
    from apps.store import services as store
    from apps.store.models import Product, Sale
    from apps.store.tests.factories import make_product, receive

    s, group_b = setup["student"], setup["b"]
    st.enroll(actor=admin_b, student=s, group=group_b, start_date=D(2026, 11, 17))
    book = make_product(director, "Kitob", 60_000, kind=Product.Kind.BOOK)
    receive(director, group_b.branch, book, 5)
    store.give_book(actor=admin_b, student=s, product=book)
    sale = Sale.objects.get(student=s)
    assert sale.branch_id == group_b.branch_id
    assert Charge.objects.get(pk=sale.charge_id).branch_id == group_b.branch_id


def test_teacher_of_the_branch_b_group_sees_the_student(setup, admin_b, branch_b):
    teacher_b = UserFactory(role=Role.TEACHER, branches=[branch_b])
    group_b = setup["b"]
    group_b.teacher = teacher_b
    group_b.save(update_fields=["teacher"])
    st.enroll(actor=admin_b, student=setup["student"], group=group_b, start_date=D(2026, 11, 17))
    assert list(selectors.students_for(teacher_b)) == [setup["student"]]


def test_move_to_another_branch_group(setup, admin_a, director):
    s = setup["student"]
    e = st.enroll(actor=admin_a, student=s, group=setup["a"], start_date=D(2026, 11, 2))
    with pytest.raises(Http404):  # admin A doesn't work in branch B
        st.move(
            actor=admin_a,
            enrollment=e,
            target_group=setup["b"],
            effective_date=D(2026, 11, 17),
            reason="x",
        )
    new = st.move(
        actor=director,
        enrollment=e,
        target_group=setup["b"],
        effective_date=D(2026, 11, 17),
        reason="boshqa filialga",
    )
    assert new.group.branch_id != s.branch_id


def test_branch_switcher_shows_the_student_in_both_branches(
    setup, admin_b, director, branch_a, branch_b, login
):
    s = setup["student"]
    st.enroll(actor=admin_b, student=s, group=setup["b"], start_date=D(2026, 11, 17))
    assert s in selectors.students_for(director, branch_filter=branch_a.pk)
    assert s in selectors.students_for(director, branch_filter=branch_b.pk)
    assert "Ikkifilial" in page_text(login(admin_b).get("/oquvchilar/"))


class TestChangeBranch:
    """SPEC §39: the Direktor moves the card to another home branch; only the card moves."""

    def test_the_card_moves_money_stays(self, setup, director, admin_a, admin_b, branch_b, cash):
        from apps.core.models import AuditLog

        s = setup["student"]
        st.enroll(actor=admin_a, student=s, group=setup["a"], start_date=D(2026, 11, 2))
        paid = billing_services.payments.record_payment(
            actor=admin_a, student=s, amount=100_000, method=cash, paid_on=D(2026, 11, 16)
        )
        st.change_branch(actor=director, student=s, branch=branch_b, reason="ko'chdi")
        s.refresh_from_db()
        assert s.branch == branch_b
        paid.refresh_from_db()
        assert paid.branch_id != branch_b.pk  # a payment keeps the branch that took it
        assert Charge.objects.filter(student=s).first().branch_id == setup["a"].branch_id
        assert s in selectors.students_for(admin_b)  # now branch B's card
        assert s in selectors.students_for(admin_a)  # still in a branch-A group
        log = AuditLog.objects.get(action="students.student.change_branch")
        assert log.reason == "ko'chdi"

    def test_rules(self, setup, director, admin_a, branch_a, branch_b, login):
        from django.core.exceptions import PermissionDenied, ValidationError

        s = setup["student"]
        with pytest.raises(PermissionDenied):
            st.change_branch(actor=admin_a, student=s, branch=branch_b, reason="x")
        with pytest.raises(ValidationError):
            st.change_branch(actor=director, student=s, branch=branch_a, reason="x")
        with pytest.raises(ValidationError):
            st.change_branch(actor=director, student=s, branch=branch_b, reason=" ")
        assert login(admin_a).get(f"/oquvchilar/{s.pk}/filial/").status_code == 403

    def test_screen(self, setup, director, branch_a, branch_b, login):
        s = setup["student"]
        c = login(director)
        form = c.get(f"/oquvchilar/{s.pk}/filial/").context["form"]
        assert list(form.fields["branch"].queryset) == [branch_b]
        resp = c.post(f"/oquvchilar/{s.pk}/filial/", {"branch": branch_b.pk, "reason": "ko'chdi"})
        assert resp.status_code == 302
        s.refresh_from_db()
        assert s.branch == branch_b
        assert branch_b.name in page_text(c.get(f"/oquvchilar/{s.pk}/"))
