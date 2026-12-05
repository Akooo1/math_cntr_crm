"""Writes owned by the settings module. Everything is audited."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from apps.accounts import services as account_services
from apps.core import audit
from apps.core.permissions import is_superadmin, require_perm, superadmin_exists
from apps.core.roles import Role

from .models import BranchReceiptInfo, CenterInfo, UserBranch


def _set_branches(actor, user, branches) -> list[int]:
    """The Superadmin works everywhere. A Direktor works everywhere unless the Superadmin
    picked some branches (SPEC §33); others keep what was there when a Direktor saves."""
    if user.role == Role.SUPERADMIN:
        ids = []
    elif user.role == Role.DIRECTOR and not is_superadmin(actor):
        ids = sorted(UserBranch.objects.filter(user=user).values_list("branch_id", flat=True))
    else:
        ids = sorted({b.pk for b in branches})
    UserBranch.objects.filter(user=user).exclude(branch_id__in=ids).delete()
    existing = set(UserBranch.objects.filter(user=user).values_list("branch_id", flat=True))
    UserBranch.objects.bulk_create(
        [UserBranch(user=user, branch_id=i) for i in ids if i not in existing]
    )
    user.clear_branch_cache()
    return ids


def _check_role(actor, instance, role) -> None:
    """Only the Superadmin makes or unmakes a Superadmin. While nobody is one, a Direktor may
    make themselves the Superadmin once (the start, like the owner in §24). Nobody changes
    their own role otherwise, so the last Superadmin can't be removed (SPEC §33)."""
    old = instance.role if instance is not None else None
    if role == Role.SUPERADMIN and old != Role.SUPERADMIN:
        starting = not superadmin_exists() and actor.role == Role.DIRECTOR
        if not (is_superadmin(actor) or starting):
            raise PermissionDenied
        if instance is not None and instance.pk == actor.pk and starting:
            return  # "make me the Superadmin"
    if old == Role.SUPERADMIN and role != Role.SUPERADMIN and not is_superadmin(actor):
        raise PermissionDenied
    if instance is not None and instance.pk == actor.pk and role != old:
        raise ValidationError(_("You can't change your own role."))


def save_staff_user(*, actor, form, instance=None):
    require_perm(actor, "accounts.users.manage")
    data = form.cleaned_data
    _check_role(actor, instance, data["role"])
    with transaction.atomic():
        if instance is None:
            user = account_services.create_user(
                actor=actor,
                phone=data["phone"],
                full_name=data["full_name"],
                role=data["role"],
                password=data["password"],
            )
            ids = _set_branches(actor, user, data["branches"])
            audit.record(
                actor, "accounts.user.create", user, after=account_services.snapshot(user, ids)
            )
            _set_grants(actor, user, data.get("extra_permissions") or [])
            _set_denials(actor, user, data.get("denied_permissions"))
            return user
        if instance.role == Role.SUPERADMIN and not is_superadmin(actor):
            raise PermissionDenied
        before = account_services.snapshot(instance, instance.branch_ids)
        user = account_services.update_user(
            actor=actor,
            user=instance,
            full_name=data["full_name"],
            phone=data["phone"],
            role=data["role"],
        )
        ids = _set_branches(actor, user, data["branches"])
        audit.record(
            actor,
            "accounts.user.update",
            user,
            before=before,
            after=account_services.snapshot(user, ids),
        )
        _set_grants(actor, user, data.get("extra_permissions") or [])
        _set_denials(actor, user, data.get("denied_permissions"))
        return user


def _set_grants(actor, user, codes) -> None:
    """Replace the person's extra permissions (grantable codes only; the Direktor needs
    none). Audited as accounts.user.permissions when anything changed."""
    from apps.core.permissions import grantable_permissions
    from apps.core.roles import Role

    from .models import UserPermissionGrant

    allowed = {p.code for p in grantable_permissions()}
    top = user.role in (Role.DIRECTOR, Role.SUPERADMIN)
    wanted = set() if top else {c for c in codes if c in allowed}
    before = set(UserPermissionGrant.objects.filter(user=user).values_list("code", flat=True))
    if wanted == before:
        return
    UserPermissionGrant.objects.filter(user=user).exclude(code__in=wanted).delete()
    for code in sorted(wanted - before):
        UserPermissionGrant.objects.create(user=user, code=code, granted_by=actor)
    user.clear_grants_cache()
    audit.record(
        actor,
        "accounts.user.permissions",
        user,
        before={"permissions": sorted(before)},
        after={"permissions": sorted(wanted)},
    )


def _set_denials(actor, user, codes) -> None:
    """Replace the rights taken away from this person (SPEC §33). Only the Superadmin does
    it (`codes` None = not on the form: leave them); the Superadmin is never limited.
    Audited as accounts.user.denials when anything changed."""
    from apps.core.permissions import all_permissions

    from .models import UserPermissionDenial

    if codes is None or not is_superadmin(actor):
        if user.role != Role.SUPERADMIN:
            return
        codes = []
    allowed = {p.code for p in all_permissions() if not p.owner_only}
    wanted = set() if user.role == Role.SUPERADMIN else {c for c in codes if c in allowed}
    before = set(UserPermissionDenial.objects.filter(user=user).values_list("code", flat=True))
    if wanted == before:
        return
    UserPermissionDenial.objects.filter(user=user).exclude(code__in=wanted).delete()
    for code in sorted(wanted - before):
        UserPermissionDenial.objects.create(user=user, code=code, denied_by=actor)
    user.clear_grants_cache()
    audit.record(
        actor,
        "accounts.user.denials",
        user,
        before={"denied": sorted(before)},
        after={"denied": sorted(wanted)},
    )


def set_user_active(*, actor, user, active: bool):
    require_perm(actor, "accounts.users.manage")
    if user.pk == actor.pk:
        raise ValidationError(_("You can't deactivate yourself."))
    if user.role == Role.SUPERADMIN and not is_superadmin(actor):
        raise PermissionDenied
    with transaction.atomic():
        before = account_services.snapshot(user)
        user.is_active = active
        user.save(update_fields=["is_active"])
        audit.record(
            actor,
            f"accounts.user.{'activate' if active else 'deactivate'}",
            user,
            before=before,
            after=account_services.snapshot(user),
        )


def save_center_info(*, actor, form) -> CenterInfo:
    require_perm(actor, "settings.manage")
    with transaction.atomic():
        existing = CenterInfo.objects.select_for_update().first()
        before = audit.snapshot(existing) if existing else None
        info = form.save(commit=False)
        if existing is not None:
            info.pk = existing.pk
        info.save()
        audit.record(
            actor,
            f"settings.center_info.{'update' if before else 'create'}",
            info,
            before=before,
            after=audit.snapshot(info),
        )
    return info


def save_branch_receipt_info(*, actor, form, branch) -> BranchReceiptInfo:
    require_perm(actor, "settings.manage")
    with transaction.atomic():
        existing = BranchReceiptInfo.objects.select_for_update().filter(branch=branch).first()
        before = audit.snapshot(existing) if existing else None
        info = form.save(commit=False)
        info.branch = branch
        if existing is not None:
            info.pk = existing.pk
        info.save()
        audit.record(
            actor,
            f"settings.branch_receipt_info.{'update' if before else 'create'}",
            info,
            before=before,
            after=audit.snapshot(info),
        )
    return info
