# Students module (`apps/students`) — O'quvchilar, Guruhlar, Davomat, Import

## Tables
`students_student`, `students_group`, `students_schedule_slot`, `students_lesson`,
`students_enrollment`, `students_enrollment_event`, `students_freeze`, `students_attendance`,
`students_import_batch`.

## Rules (docs/SPEC.md 6.3, 6.5, 12)
- A student belongs to one branch and can only join groups of that branch.
- Enroll / move / freeze / unfreeze / leave: each records an effective date and a reason
  (optional only for enroll), writes `students_enrollment_event` and an audit row, and
  publishes an event. Windows are `[start, end)`.
- Lessons are generated from the weekly schedule (`generate_lessons`, idempotent). Open-ended
  groups get 90 days ahead, which the daily job rolls forward from phase 5.
- Attendance is informational only. Teachers mark their own groups within the edit window.
- The Excel import validates the whole file, reports errors per row in Uzbek, and commits
  everything in one transaction or nothing.

## Reports
`ketish-sabablari` (why students leave) and `oqituvchi-oquvchilari` (teachers' students:
at the start of the month, joined, went away, at the end; SPEC §42, rule in
`domain/flow.py`). Both need `reports.view`.

## Permissions
| Code | Roles |
|---|---|
| `students.view`, `groups.view` | all four roles (O'qituvchi: own groups and their students only) |
| `students.create` | Direktor, Filial administratori, Sotuv menejeri (manager: via lead conversion only) |
| `students.manage`, `groups.manage`, `import.run` | Direktor, Filial administratori |
| `attendance.mark` | Direktor, Filial administratori, O'qituvchi |

## Extension points (for billing and later modules)
- `register_enrollment_extension(ext)`: confirmation step + action inside the transaction.
- `register_profile_panel(ProfilePanel(...))`: a panel on the student profile.
- `register_list_badge(fn)`: a badge in the student list (billing: payment status).
- `register_import_kind(ImportKind(...))`: e.g. opening balances (billing).

## Events (outbox)
`students.student_created`, `students.enrollment_created`, `students.enrollment_moved`,
`students.enrollment_frozen`, `students.enrollment_unfrozen`, `students.enrollment_left`,
`students.lesson_held`.

## URLs
`/oquvchilar/`, `/guruhlar/`, `/davomat/` (today's lessons), `/import/`. All are in the
permission matrix.

## Duplicates (SPEC §36)

`Student.duplicate_of`: a copy hidden behind the real card. `selectors.students_for` leaves
duplicates out (every list starts there); `get_student` still opens them. Services
`delete_student` (only without history: PROTECT decides), `mark_duplicate`,
`unmark_duplicate`; higher modules add conditions with `register_duplicate_check(fn)`
(billing: no debt, no credit).

## Several branches (SPEC §38)

A student keeps one card and a home branch but may be in groups of any branch.
`selectors._in_branches(ids)`: home branch in `ids` or an enrollment in a group there; it
drives `students_for` / `get_student` and the branch switcher. `enrollable_groups` lists all
groups the user may manage; `enroll` checks access to the group's branch.
`get_student_for_enroll(user, pk, phone)` lets another branch's staff enrol a student whose
phone they typed. `branch_for(user, student)` is the branch a person works with the student
in (payments, books).

## Changing the home branch (SPEC §39)

`services.change_branch(actor, student, branch, reason)`: right `students.change_branch`,
access to both branches, audited. Only `Student.branch` changes.

