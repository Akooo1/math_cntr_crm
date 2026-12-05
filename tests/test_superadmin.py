"""The Superadmin above every Direktor (owner's request, docs/SPEC.md §33): every right,
every branch, never limited; takes rights away from anyone and limits a Direktor to some
branches. Replaces the owner (Ega, §24)."""

import importlib

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.core.models import AuditLog
from apps.core.permissions import accessible_branch_ids, has_perm, system_reader
from apps.core.roles import Role
from apps.settings import services
from tests.factories import UserFactory, make_group, page_text

pytestmark = pytest.mark.django_db

USERS = "/sozlamalar/foydalanuvchilar/"


def fresh(u):
    return type(u).objects.get(pk=u.pk)


def edit(client, user, *, role=None, branches=(), denied=None, extra=()):
    data = {
        "full_name": user.full_name,
        "phone": user.phone,
        "role": role or user.role,
        "branches": [b.pk for b in branches],
        "extra_permissions": list(extra),
    }
    if denied is not None:
        data["denied_permissions"] = list(denied)
    return client.post(f"{USERS}{user.pk}/", data)


@pytest.fixture
def boss():
    return UserFactory(role=Role.SUPERADMIN, full_name="Bosh Admin")


def test_until_there_is_a_superadmin_directors_manage_users(director, login):
    assert has_perm(director, "accounts.users.manage")
    form = login(director).get(f"{USERS}yangi/").context["form"]
    assert Role.SUPERADMIN in dict(form.fields["role"].choices)  # to start
    assert "denied_permissions" not in form.fields  # only the Superadmin limits people


def test_a_direktor_makes_themselves_superadmin_then_direktors_lose_user_management(
    director, login, admin_a
):
    second = UserFactory(role=Role.DIRECTOR, full_name="Ikkinchi Direktor")
    resp = edit(login(director), director, role=Role.SUPERADMIN)
    assert resp.status_code == 302
    assert fresh(director).role == Role.SUPERADMIN
    second = fresh(second)
    assert not has_perm(second, "accounts.users.manage")
    assert not has_perm(second, "billing.payment.delete")
    assert has_perm(second, "settings.manage")  # keeps everything else
    s = login(second)
    assert s.get(USERS).status_code == 403
    page = page_text(login(fresh(director)).get(USERS))
    assert "Superadmin" in page


def test_superadmin_has_every_direktor_right_but_no_staff_pages(boss):
    assert has_perm(boss, "accounts.users.manage")
    assert has_perm(boss, "billing.reverse")
    assert not has_perm(boss, "staff.checkin")  # not staff
    assert accessible_branch_ids(boss) is None


def test_superadmin_takes_rights_from_a_direktor(boss, director, login):
    c = login(boss)
    form = c.get(f"{USERS}{director.pk}/").context["form"]
    assert "denied_permissions" in form.fields
    assert edit(c, director, denied=["billing.reverse", "salaries.manage"]).status_code == 302
    d = fresh(director)
    assert not has_perm(d, "billing.reverse") and not has_perm(d, "salaries.manage")
    assert has_perm(d, "settings.manage")
    assert login(d).get("/maosh/").status_code == 403
    log = AuditLog.objects.get(action="accounts.user.denials")
    assert log.after == {"denied": ["billing.reverse", "salaries.manage"]}
    edit(login(boss), d, denied=[])  # given back
    assert has_perm(fresh(director), "billing.reverse")


def test_superadmin_limits_a_direktor_to_one_branch(boss, director, login, branch_a, branch_b):
    gb = make_group(boss, branch_b)
    edit(login(boss), director, branches=[branch_a])
    d = fresh(director)
    assert accessible_branch_ids(d) == {branch_a.pk}
    assert not d.all_branches
    c = login(d)
    assert c.get(f"/guruhlar/{gb.pk}/").status_code == 404
    assert "Barcha filiallar" not in page_text(c.get("/profil/"))
    edit(login(boss), d, branches=[])  # all branches again
    assert accessible_branch_ids(fresh(director)) is None


def test_a_direktor_cannot_limit_another_direktor(director, login, branch_a):
    other = UserFactory(role=Role.DIRECTOR, full_name="Boshqa Direktor")
    edit(login(director), other, branches=[branch_a])
    assert accessible_branch_ids(fresh(other)) is None


def test_the_superadmin_cannot_be_limited_or_touched_by_others(boss, director, login):
    from apps.settings.models import UserPermissionDenial

    edit(login(boss), boss, denied=["billing.reverse"])
    assert not UserPermissionDenial.objects.filter(user=boss).exists()
    assert has_perm(fresh(boss), "billing.reverse")
    with pytest.raises(PermissionDenied):
        services.set_user_active(actor=director, user=boss, active=False)
    with pytest.raises(ValidationError):
        services.set_user_active(actor=boss, user=boss, active=False)


def test_the_last_superadmin_stays(boss, login):
    resp = edit(login(boss), boss, role=Role.DIRECTOR)
    assert resp.status_code == 200  # "You can't change your own role."
    assert fresh(boss).role == Role.SUPERADMIN
    other = UserFactory(role=Role.SUPERADMIN, full_name="Ikkinchi Admin")
    edit(login(boss), other, role=Role.DIRECTOR)  # another Superadmin can step them down
    assert fresh(other).role == Role.DIRECTOR


def test_only_the_superadmin_makes_another_superadmin(boss, director, admin_a):
    from types import SimpleNamespace

    form = SimpleNamespace(
        cleaned_data={
            "full_name": admin_a.full_name,
            "phone": admin_a.phone,
            "role": Role.SUPERADMIN,
            "branches": [],
        }
    )
    with pytest.raises(PermissionDenied):
        services.save_staff_user(actor=director, form=form, instance=admin_a)
    services.save_staff_user(actor=boss, form=form, instance=admin_a)
    assert fresh(admin_a).role == Role.SUPERADMIN and fresh(admin_a).branch_ids == []


def test_scheduled_jobs_read_as_the_superadmin(boss, director):
    assert system_reader() == boss


def test_backup_goes_only_to_the_superadmin(boss, director, branch_a):
    import datetime as dt

    from apps.settings.models import UserBranch, UserPermissionDenial
    from apps.telegram.models import Chat
    from apps.telegram.services.backup import director_chats

    limited = UserFactory(role=Role.DIRECTOR, full_name="Filial Direktori")
    UserBranch.objects.create(user=limited, branch=branch_a)
    denied = UserFactory(role=Role.DIRECTOR, full_name="Zaxirasiz Direktor")
    UserPermissionDenial.objects.create(user=denied, code="telegram.backup", denied_by=boss)
    for i, u in enumerate((boss, director, limited, denied)):
        Chat.objects.create(
            chat_id=900 + i,
            kind=Chat.Kind.STAFF,
            user=u,
            connected_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
        )
    assert {c.user for c in director_chats()} == {boss}  # the Superadmin only (SPEC §34)


def test_an_owner_becomes_the_superadmin(director):
    from django.apps import apps as django_apps

    type(director).objects.filter(pk=director.pk).update(is_owner=True)
    step = importlib.import_module("apps.accounts.migrations.0003_superadmin_role")
    step.owners_become_superadmins(django_apps, None)
    assert fresh(director).role == Role.SUPERADMIN
    assert AuditLog.objects.filter(action="accounts.user.superadmin_from_owner").exists()


def test_backup_recipients_never_read_the_new_table(director, branch_a):
    """The backup before an update runs the new code on the old database, where
    accounts_user_permission_denial doesn't exist yet: choosing recipients must not read it
    (it crashed the 05.12.2026 deploy)."""
    import datetime as dt

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.telegram.models import Chat
    from apps.telegram.services.backup import director_chats

    Chat.objects.create(
        chat_id=901,
        kind=Chat.Kind.STAFF,
        user=director,
        connected_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC),
    )
    with CaptureQueriesContext(connection) as queries:
        assert [c.user for c in director_chats()] == [director]
    assert not any("permission_denial" in q["sql"] for q in queries)
