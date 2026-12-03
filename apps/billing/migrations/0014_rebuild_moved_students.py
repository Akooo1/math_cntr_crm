"""SPEC §32: money paid for one group now also pays the groups the student was moved to or
from within the same course. Recompute the derived allocation (who paid what) for students
moved before this rule; the ledger (charges, payments) is not touched. One audit entry
lists each student's open amount before and after."""

from django.db import migrations


def rebuild_moved(apps, schema_editor):
    from django.db.models import F, Sum

    from apps.billing.models import ChargeNet
    from apps.billing.services.allocation import rebuild_for_student
    from apps.core import audit

    Event = apps.get_model("students", "EnrollmentEvent")
    moves = Event.objects.filter(kind="moved_out", related_enrollment__isnull=False).values_list(
        "enrollment__student_id",
        "enrollment__group__course_id",
        "related_enrollment__group__course_id",
    )
    ids = sorted({sid for sid, old, new in moves if old == new})
    if not ids:
        return

    def open_by_student():
        rows = (
            ChargeNet.objects.filter(student_id__in=ids, net__gt=F("paid"))
            .values("student_id")
            .annotate(o=Sum(F("net") - F("paid")))
        )
        return {r["student_id"]: int(r["o"]) for r in rows}

    before = open_by_student()
    for sid in ids:
        rebuild_for_student(sid)
    after = open_by_student()
    changed = {
        str(sid): [before.get(sid, 0), after.get(sid, 0)]
        for sid in ids
        if before.get(sid, 0) != after.get(sid, 0)
    }
    audit.record(
        None,
        "billing.allocation.rebuild_moves",
        entity_type="billing.allocation",
        after={"students": len(ids), "changed": changed},
    )


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0013_payment_owner_delete"),
        ("students", "0005_default_leave_reasons"),
    ]

    operations = [migrations.RunPython(rebuild_moved, migrations.RunPython.noop)]
