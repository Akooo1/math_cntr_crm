"""Reads for the students module. Every selector applies role and branch scope.

O'qituvchi sees only groups they teach and the students currently in those groups.
"""

import datetime as dt
from dataclasses import dataclass, field

from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.http import Http404

from apps.core import dates
from apps.core.permissions import (
    accessible_branch_ids,
    apply_branch_filter,
    has_perm,
    require_perm,
    scope_by_branch,
)
from apps.core.roles import Role
from apps.core.search import text_search

from .domain.schedule import Slot, is_active_on, is_frozen_on, lesson_plan
from .models import Enrollment, Group, Lesson, Student

OPEN = Enrollment.OPEN


def _is_teacher(user) -> bool:
    return user.role == Role.TEACHER


# --- Students -----------------------------------------------------------------------


def _in_branches(ids) -> Q:
    """Students of these branches (SPEC §38): their home branch, or a group (any time) in
    one of them. A student can study in several branches; each branch sees them."""
    groups_there = Enrollment.objects.filter(student=OuterRef("pk"), group__branch_id__in=ids)
    return Q(branch_id__in=ids) | Q(Exists(groups_there))


def _scoped(user, branch_filter=None):
    require_perm(user, "students.view")
    qs = Student.objects.select_related("branch")
    ids = accessible_branch_ids(user)
    if ids is not None:
        qs = qs.filter(_in_branches(ids))
    if branch_filter is not None:
        qs = qs.filter(_in_branches([branch_filter]))
    if _is_teacher(user):
        mine = Enrollment.objects.filter(
            student=OuterRef("pk"), group__teacher=user, status__in=OPEN
        )
        qs = qs.filter(Exists(mine))
    return qs


def students_for(user, branch_filter=None):
    """The students a person may see, without cards hidden as duplicates (SPEC §36): every
    list, search, payment screen and choice list starts here."""
    return _scoped(user, branch_filter).filter(duplicate_of__isnull=True)


def get_student(user, pk) -> Student:
    """One student page; a duplicate still opens (it points to the real card)."""
    student = _scoped(user).select_related("duplicate_of").filter(pk=pk).first()
    if student is None:
        raise Http404
    return student


def search_students(qs, query: str):
    return text_search(
        qs,
        query,
        ["last_name", "first_name", "parent_name"],
        ["phone", "parent_phone", "extra_phone"],
    )


def with_open_groups(qs):
    return qs.prefetch_related(
        Prefetch(
            "enrollments",
            queryset=Enrollment.objects.filter(status__in=OPEN).select_related(
                "group", "group__course"
            ),
            to_attr="open_enrollments",
        )
    )


def awaiting_enrollment(user, branch_filter=None):
    """Students who have never been enrolled into a group (e.g. just converted leads)."""
    return students_for(user, branch_filter).filter(enrollments__isnull=True)


def find_by_phones(phones: list[str]):
    """Students in any branch with one of these phones (for duplicate warnings).

    Deliberately not branch-scoped: callers decide what to reveal about other branches.
    """
    phones = [p for p in phones if p]
    if not phones:
        return Student.objects.none()
    return Student.objects.filter(
        Q(phone__in=phones) | Q(parent_phone__in=phones) | Q(extra_phone__in=phones),
        duplicate_of__isnull=True,
    ).select_related("branch")


def student_status(student: Student) -> str:
    """'active' | 'frozen' | 'left' | 'new' — derived from enrollments, never stored."""
    statuses = set(student.enrollments.values_list("status", flat=True))
    if Enrollment.Status.ACTIVE in statuses:
        return "active"
    if Enrollment.Status.FROZEN in statuses:
        return "frozen"
    if statuses:
        return "left"
    return "new"


# --- Groups ---------------------------------------------------------------------------


def groups_for(user, branch_filter=None):
    require_perm(user, "groups.view")
    qs = Group.objects.select_related("course", "teacher", "room", "branch")
    qs = apply_branch_filter(scope_by_branch(qs, user), branch_filter)
    if _is_teacher(user):
        qs = qs.filter(teacher=user)
    return qs.annotate(
        open_count=Count("enrollments", filter=Q(enrollments__status__in=OPEN), distinct=True)
    )


def get_group(user, pk) -> Group:
    group = groups_for(user).filter(pk=pk).first()
    if group is None:
        raise Http404
    return group


def enrollable_groups(user, student: Student):
    """Any open group the person may manage, in any branch (SPEC §38: a student can study in
    several branches; the card keeps its home branch)."""
    return groups_for(user).exclude(status=Group.Status.FINISHED)


def can_see_student(user, student: Student) -> bool:
    ids = accessible_branch_ids(user)
    return ids is None or Student.objects.filter(_in_branches(ids), pk=student.pk).exists()


def get_student_for_enroll(user, pk, phone: str = "") -> Student:
    """The enrol page: a student this person sees, or one of another branch whose phone
    they typed on the new-student form (SPEC §38: knowing the phone is the proof; nobody
    browses other branches' students)."""
    from apps.core import phone as phones

    try:
        return get_student(user, pk)
    except Http404:
        number = phones.normalize_or_none(phone or "")
        student = (
            Student.objects.select_related("branch", "duplicate_of")
            .filter(pk=pk, duplicate_of__isnull=True)
            .first()
        )
        if (
            number
            and student is not None
            and number in (student.phone, student.parent_phone, student.extra_phone)
            and has_perm(user, "students.manage")
        ):
            return student
        raise


def branch_for(user, student: Student):
    """The branch a person works with this student in: the home branch if they work there,
    else the branch of one of the student's groups that they work in (payments, books)."""
    ids = accessible_branch_ids(user)
    if ids is None or student.branch_id in ids:
        return student.branch
    there = Enrollment.objects.filter(student=student, group__branch_id__in=ids).select_related(
        "group__branch"
    )
    e = (
        there.filter(status__in=OPEN).order_by("-start_date").first()
        or there.order_by("-start_date").first()
    )
    return e.group.branch if e else None


# --- Lessons and attendance -----------------------------------------------------------


def student_attendance(user, student):
    """One student's attendance marks, newest first (SPEC §44). A teacher sees only the marks
    of their own groups; the caller has already checked that the user may see the student."""
    from .models import Attendance

    marks = Attendance.objects.filter(student=student).select_related("lesson__group")
    if user.role == Role.TEACHER:
        marks = marks.filter(lesson__group__teacher=user)
    return marks.order_by("-lesson__date", "-lesson__start_time", "-id")


def attendance_by_month(marks) -> list[dict]:
    """Marks grouped under their month, newest month first, with each month's counts."""
    months: dict[dt.date, dict] = {}
    for a in marks:
        key = a.lesson.date.replace(day=1)
        m = months.setdefault(key, {"month": key, "marks": [], "present": 0, "absent": 0})
        m["marks"].append(a)
        m["present" if a.status == "present" else "absent"] += 1
    return list(months.values())


def lessons_for(user, branch_filter=None):
    groups = groups_for(user, branch_filter)
    return Lesson.objects.filter(group__in=groups.values("pk")).select_related(
        "group", "group__course", "room"
    )


def get_lesson(user, pk) -> Lesson:
    lesson = lessons_for(user).filter(pk=pk).first()
    if lesson is None:
        raise Http404
    return lesson


def lessons_on(user, day: dt.date, branch_filter=None):
    return lessons_for(user, branch_filter).filter(date=day).order_by("start_time", "group__name")


def roster(lesson: Lesson) -> list[Enrollment]:
    """Enrollments that attend this lesson: open on the date and not frozen that day."""
    candidates = (
        Enrollment.objects.filter(group_id=lesson.group_id, start_date__lte=lesson.date)
        .filter(Q(end_date__isnull=True) | Q(end_date__gt=lesson.date))
        .select_related("student")
        .prefetch_related("freezes")
        .order_by("student__last_name", "student__first_name")
    )
    return [
        e
        for e in candidates
        if is_active_on(e.start_date, e.end_date, lesson.date)
        and not is_frozen_on([(f.from_date, f.to_date) for f in e.freezes.all()], lesson.date)
    ]


def upcoming_lessons(group: Group, limit=10):
    return group.lessons.filter(date__gte=dates.today()).order_by("date", "start_time")[:limit]


def recent_lessons(group: Group, limit=10):
    return (
        group.lessons.filter(date__lt=dates.today())
        .annotate(
            present=Count("attendance", filter=Q(attendance__status="present")),
            marked=Count("attendance"),
        )
        .order_by("-date", "-start_time")[:limit]
    )


def planned_lesson_dates(group: Group, first: dt.date, last: dt.date) -> list[dt.date]:
    """Lesson dates the weekly schedule gives between `first` and `last` (inclusive), minus
    lessons cancelled by hand. Billing prorates by these (SPEC 6.4.2)."""
    slots = [Slot(s.weekday, s.start_time, s.end_time) for s in group.slots.all()]
    cancelled = set(
        Lesson.objects.filter(
            group=group, date__gte=first, date__lte=last, status=Lesson.Status.CANCELLED
        ).values_list("date", "start_time")
    )
    return [
        p.date for p in lesson_plan(slots, first, last) if (p.date, p.start_time) not in cancelled
    ]


def leave_reasons_report(user, p):
    """Report "Why students leave": students who left a group in the period, by reason."""
    from django.utils.translation import gettext as _

    from apps.core.reports import Col, Result

    from .models import EnrollmentEvent

    require_perm(user, "students.view")
    events = EnrollmentEvent.objects.filter(
        kind=EnrollmentEvent.Kind.LEFT,
        effective_date__gte=p.date_from,
        effective_date__lte=p.date_to,
    )
    events = scope_by_branch(events, user, field="enrollment__group__branch")
    if p.branch_id:
        events = events.filter(enrollment__group__branch_id=p.branch_id)
    counts = list(events.values("leave_reason__name").annotate(n=Count("id")).order_by("-n"))
    total = sum(r["n"] for r in counts)
    rows = [
        [r["leave_reason__name"] or _("Not given"), r["n"], (r["n"] / total) if total else 0]
        for r in counts
    ]
    return Result(
        columns=[Col(_("Reason")), Col(_("Students"), "int"), Col(_("Share"), "percent")],
        rows=rows,
        totals=[_("Total"), total, 1 if total else 0],
        note=_(
            "Students who left a group in the period (a student who left two groups counts twice)."
        ),
    )


def teacher_flow_report(user, p):
    """Report "Teachers' students" (SPEC §42): per teacher, branch and month in the period,
    how many students the month started with, how many came, how many left and how many it
    ended with. Days after today are not counted yet."""
    from collections import defaultdict

    from django.utils.translation import gettext as _

    from apps.core.datemath import add_months, month_start
    from apps.core.reports import Col, Result

    from .domain.flow import flow

    require_perm(user, "students.view")
    last_day = min(p.date_to, dates.today())
    enrollments = Enrollment.objects.filter(
        start_date__lte=last_day, student__duplicate_of__isnull=True
    ).filter(Q(end_date__isnull=True) | Q(end_date__gte=p.date_from - dt.timedelta(days=1)))
    enrollments = scope_by_branch(enrollments, user, field="group__branch")
    if p.branch_id:
        enrollments = enrollments.filter(group__branch_id=p.branch_id)
    stays = defaultdict(lambda: defaultdict(list))  # (teacher, branch) -> student -> intervals
    names = {}
    for e in enrollments.select_related("group__teacher", "group__branch"):
        key = (e.group.teacher_id, e.group.branch_id)
        names[key] = (e.group.teacher.full_name, e.group.branch.name)
        stays[key][e.student_id].append((e.start_date, e.end_date))
    rows, sums = [], [0, 0, 0, 0]
    for key in sorted(stays, key=lambda k: names[k]):
        month = month_start(p.date_from)
        while month <= last_day:
            first = max(month, p.date_from)
            last = min(add_months(month, 1) - dt.timedelta(days=1), last_day)
            f = flow(list(stays[key].values()), first, last)
            if f.at_start or f.added or f.left or f.at_end:
                rows.append([*names[key], month, f.at_start, f.added, f.left, f.at_end])
                sums[1] += f.added
                sums[2] += f.left
            month = add_months(month, 1)
    return Result(
        columns=[
            Col(_("Teacher")),
            Col(_("Branch")),
            Col(_("Month"), "month"),
            Col(_("At the start of the month"), "int"),
            Col(_("Joined"), "int"),
            Col(_("Went away"), "int"),
            Col(_("At the end of the month"), "int"),
        ],
        rows=rows,
        totals=[_("Total"), "", "", "", sums[1], sums[2], ""],
        note=_(
            "Students in the teacher's groups. A student moved between two groups of the same "
            "teacher is no change; moved to another teacher, they leave one and come to the "
            'other. Frozen students still count. For the current month, "at the end" is today.'
        ),
    )


# --- Already registered? (docs/SPEC.md §24) -------------------------------------------------


@dataclass
class Match:
    reason: str  # "phone" (the same student phone: refused), "parent_phone", "name"
    student: Student | None  # None when the student is in a branch the user can't see
    branch_name: str
    # Another branch's student found by a phone the user typed (SPEC §38): its id and that
    # phone, for "add to a group of my branch". Not for name matches (no proof).
    other_id: int | None = None
    phone: str = ""
    name: str = ""


@dataclass
class Matches:
    blocking: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def __bool__(self):
        return bool(self.blocking or self.warnings)


def own_phone_owner(phone: str, exclude_id=None) -> Student | None:
    """The student whose own phone this already is (a phone belongs to one student)."""
    if not phone:
        return None
    qs = Student.objects.filter(phone=phone, duplicate_of__isnull=True).select_related("branch")
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return qs.first()


def matches(user, data: dict, exclude_id=None) -> Matches:
    """Students already registered who look like `data`, in ALL branches. The same own
    phone is refused; the same parent's phone (often a brother or sister) or the same name
    and date of birth only warn. Outside the user's branches only the branch is shown."""
    from apps.core.text import search_key

    out, seen = Matches(), set()
    typed = {p for p in (data.get("phone"), data.get("parent_phone"), data.get("extra_phone")) if p}

    def add(kind, s, bucket):
        if s.pk in seen or s.pk == exclude_id:
            return
        seen.add(s.pk)
        if can_see_student(user, s):
            bucket.append(Match(kind, s, s.branch.name))
            return
        # Another branch's student found by a phone the user typed: they may add them to a
        # group of their own branch (SPEC §38). A name match alone reveals only the branch.
        hit = next((p for p in (s.phone, s.parent_phone, s.extra_phone) if p in typed), "")
        if kind != "name" and hit:
            bucket.append(
                Match(kind, None, s.branch.name, other_id=s.pk, phone=hit, name=s.full_name)
            )
        else:
            bucket.append(Match(kind, None, s.branch.name))

    phone, parent = data.get("phone") or "", data.get("parent_phone") or ""
    owner = own_phone_owner(phone, exclude_id)
    if owner:
        add("phone", owner, out.blocking)
    phones = [p for p in (phone, parent, data.get("extra_phone") or "") if p]
    if phones:
        for s in find_by_phones(phones).exclude(pk=exclude_id or 0):
            add("parent_phone", s, out.warnings)
    last, first, birth = data.get("last_name"), data.get("first_name"), data.get("birth_date")
    if last and first and birth:
        key = (search_key(last), search_key(first))
        for s in Student.objects.filter(birth_date=birth, duplicate_of__isnull=True).select_related(
            "branch"
        ):
            if (search_key(s.last_name), search_key(s.first_name)) == key:
                add("name", s, out.warnings)
    return out


def duplicate_candidates(user, student: Student) -> list[Student]:
    """Cards the copy may belong to (SPEC §36): visible, not duplicates, not itself, with one
    of its phones or the same last and first name."""
    from apps.core.text import search_key

    phones = [p for p in (student.phone, student.parent_phone, student.extra_phone) if p]
    key = (search_key(student.last_name), search_key(student.first_name))
    out = {}
    base = students_for(user).exclude(pk=student.pk)
    if phones:
        for s in base.filter(
            Q(phone__in=phones) | Q(parent_phone__in=phones) | Q(extra_phone__in=phones)
        ):
            out[s.pk] = s
    for s in base.filter(last_name__iexact=student.last_name):
        if (search_key(s.last_name), search_key(s.first_name)) == key:
            out[s.pk] = s
    return sorted(out.values(), key=lambda s: (s.full_name, s.pk))
