"""Duplicate student cards (owner's request, SPEC §36): an empty copy can be deleted; a copy
with history (put in a group and charged, nobody paid) is cleaned up and hidden behind the
real card. Clock: Monday 16.11.2026 10:00 Tashkent (billing helpers)."""

# ruff: noqa: F811 (billing's fixtures are imported by name)
import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.billing import selectors as billing
from apps.billing import services as billing_services
from apps.billing.tests.helpers import D, cash, clock, group, monthly  # noqa: F401
from apps.core.models import AuditLog
from apps.students import selectors
from apps.students import services as st
from apps.students.models import Student
from tests.factories import page_text

pytestmark = pytest.mark.django_db

PHONE = "+998901112233"
PARENT = "+998935556677"


@pytest.fixture
def real(admin_a, branch_a):
    return st.create_student(
        actor=admin_a,
        branch=branch_a,
        data={
            "first_name": "Aziz",
            "last_name": "Karimov",
            "phone": PHONE,
            "parent_phone": PARENT,
        },
    )


@pytest.fixture
def copy(admin_a, branch_a, real):
    """Entered again by mistake: same name and parent's phone (own phone left empty)."""
    return st.create_student(
        actor=admin_a,
        branch=branch_a,
        data={"first_name": "Aziz", "last_name": "Karimov", "parent_phone": PARENT},
    )


def charged_copy(admin_a, copy, group):
    """The copy was put in a group (a charge appeared), nobody paid; then taken out from its
    first day, so the charge goes to 0."""
    e = st.enroll(actor=admin_a, student=copy, group=group, start_date=D(2026, 11, 2))
    assert billing.balance(copy.pk) < 0
    st.leave(actor=admin_a, enrollment=e, end_date=D(2026, 11, 2), reason="takror")
    assert billing.balance(copy.pk) == 0
    return copy


class TestDelete:
    def test_an_empty_copy_is_deleted_and_audited(self, director, copy, login):
        resp = login(director).post(f"/oquvchilar/{copy.pk}/ochirish/", {"reason": "Takror"})
        assert resp.status_code == 302
        assert not Student.objects.filter(pk=copy.pk).exists()
        log = AuditLog.objects.get(action="students.student.delete")
        assert log.entity_id == str(copy.pk) and log.reason == "Takror"

    def test_a_card_with_history_is_refused(self, clock, director, admin_a, copy, group):
        charged_copy(admin_a, copy, group)
        with pytest.raises(ValidationError):
            st.delete_student(actor=director, student=copy, reason="x")
        assert Student.objects.filter(pk=copy.pk).exists()

    def test_only_with_the_right(self, admin_a, copy):
        with pytest.raises(PermissionDenied):
            st.delete_student(actor=admin_a, student=copy, reason="x")


class TestDuplicate:
    def test_cleaned_copy_is_hidden_everywhere(
        self,
        clock,
        director,
        admin_a,
        real,
        copy,
        group,
        login,
        cash,
    ):
        charged_copy(admin_a, copy, group)
        c = login(director)
        form = c.get(f"/oquvchilar/{copy.pk}/takror/").context["form"]
        assert list(form.fields["original"].queryset) == [real]
        resp = c.post(f"/oquvchilar/{copy.pk}/takror/", {"original": real.pk, "reason": "x"})
        assert resp.status_code == 302
        copy.refresh_from_db()
        assert copy.duplicate_of == real
        assert AuditLog.objects.filter(action="students.student.duplicate").exists()
        # Gone from the list, search, the parent bot's phone match and the payment search.
        assert list(selectors.students_for(director)) == [real]
        assert list(selectors.find_by_phones([PARENT])) == [real]
        assert real.full_name in page_text(c.get("/tolovlar/qidirish/?q=Karimov"))
        assert page_text(c.get("/tolovlar/qidirish/?q=Karimov")).count("Karimov Aziz") == 1
        # Its own page still opens and points to the real card.
        page = c.get(f"/oquvchilar/{copy.pk}/").content.decode()
        assert f"/oquvchilar/{real.pk}/" in page
        # No money and no group on a duplicate.
        with pytest.raises(ValidationError):
            billing_services.payments.record_payment(
                actor=admin_a, student=copy, amount=1000, method=cash, paid_on=D(2026, 11, 16)
            )
        with pytest.raises(ValidationError):
            st.enroll(actor=admin_a, student=copy, group=group, start_date=D(2026, 11, 16))
        # Undo.
        c.post(f"/oquvchilar/{copy.pk}/takror-emas/")
        copy.refresh_from_db()
        assert copy.duplicate_of is None
        assert set(selectors.students_for(director)) == {real, copy}

    def test_refused_while_in_a_group_or_owing(self, clock, director, admin_a, real, copy, group):
        e = st.enroll(actor=admin_a, student=copy, group=group, start_date=D(2026, 11, 2))
        with pytest.raises(ValidationError):  # still in the group
            st.mark_duplicate(actor=director, student=copy, original=real)
        st.leave(actor=admin_a, enrollment=e, end_date=D(2026, 11, 9), reason="x")
        assert billing.balance(copy.pk) < 0  # one week was charged
        with pytest.raises(ValidationError):  # still owes
            st.mark_duplicate(actor=director, student=copy, original=real)

    def test_no_chains_and_not_itself(self, director, real, copy):
        with pytest.raises(ValidationError):
            st.mark_duplicate(actor=director, student=copy, original=copy)
        st.mark_duplicate(actor=director, student=copy, original=real)
        with pytest.raises(ValidationError):  # the real card can't become someone's copy now
            st.mark_duplicate(actor=director, student=real, original=copy)

    def test_only_with_the_right(self, admin_a, real, copy, login):
        with pytest.raises(PermissionDenied):
            st.mark_duplicate(actor=admin_a, student=copy, original=real)
        assert login(admin_a).get(f"/oquvchilar/{copy.pk}/takror/").status_code == 403
