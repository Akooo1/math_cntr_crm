# CRM module (`apps/crm`) — Lidlar

## Tables
`crm_lead_source`, `crm_lead_stage`, `crm_refusal_reason` (reference data, edited in Sozlamalar),
`crm_lead`, `crm_lead_activity` (history, kept forever), `crm_follow_up_task`, `crm_trial_lesson`.

## Rules (docs/SPEC.md 6.2)
- New leads start in the `new` stage. Every change writes a `crm_lead_activity` row.
- Duplicate check on create/edit: normalized phone and extra phone against leads and
  students in all branches. Other branches are named only. Saving needs "Baribir saqlash".
- `won` only through conversion; `lost` only with a refusal reason (open tasks are closed);
  a lost lead can be reopened (to `contacted`). Converted leads can't change stage.
- Booking a trial moves `new` / `contacted` / custom stages to `trial_booked`; marking it
  attended moves to `trial_attended`. Trial lessons are free.
- `next_follow_up_at` = earliest open task, recalculated on every task change.
- Conversion creates the student via `students.services.create_student`, links it, moves the
  lead to `won`, closes its tasks and writes the audit row `crm.lead.convert`.

## Permissions
| Code | Roles |
|---|---|
| `crm.leads.view`, `crm.leads.edit`, `crm.leads.convert` | Direktor, Filial administratori, Sotuv menejeri |
| `crm.tasks.view_all` | Direktor, Filial administratori |

O'qituvchi has no CRM access. Everything is branch-scoped; other branches return 404.

## Events published (outbox)
`crm.lead_created`, `crm.trial_lesson_booked`, `crm.lead_converted`. A future Telegram module
can send "trial lesson tomorrow" reminders from `crm.trial_lesson_booked`.

## URLs
`/lidlar/` board (phone: stage chips + list), `/lidlar/yangi/`, `/lidlar/<id>/` card,
`/vazifalar/` my tasks, `/sinov-darslari/` trial lessons. All are in the permission matrix.


## Closing a task with a note (SPEC §26.3)

`crm_follow_up_task.done_note`: required on "Bajarildi"; also written to the lead history (activity `task`). Undo clears it. Tasks closed by refusing a lead need no note.

## Website sign-ups (`POST /api/veb-sayt/lid/`)

The public site (matematikamarkazi.uz, repo `Akooo1/matmarkaz_website`) sends its sign-up form
here, through its own Railway service (`website`, `server.cjs`), which holds the token. No login: a shared token replaces it.

- Request: `Authorization: Bearer <WEBSITE_LEAD_TOKEN>`, JSON body
  `{parent_name, phone, grade (2|3|4), branch, comment, language ("uz"|"ru"), source}`.
  `branch` is the website's branch id (`dagbetskiy`, `pavarot`, `qorasuv`).
- New phone: a lead in the `new` stage, source `Veb-sayt` (created on first use), the mapped
  branch, no manager; grade, website language and comment go into `notes`. Publishes
  `crm.lead_created` like any lead.
- Phone with an open lead (not converted, not lost): no new lead; a `note` activity
  "Veb-saytdan yana ariza." goes on that lead. A lost or converted lead (e.g. a sibling of a
  student) gets a new lead.
- Answers: `201 {"ok": true, "created": true}`, `200 {... "created": false}` (note added),
  `400` invalid JSON or fields (`fields` lists them), `401` wrong token, `404` token not set
  (endpoint off), `413` body over 8 KB, `503` branch or creator not configured (logged).
- Settings (environment, `web` service): `WEBSITE_LEAD_TOKEN` (long random string, the same
  value the `website` service reads as `${{web.WEBSITE_LEAD_TOKEN}}`), `WEBSITE_LEAD_BRANCHES` (`dagbetskiy=<CRM branch name>;pavarot=…;
  qorasuv=…`, names as in Sozlamalar → Filiallar, case ignored), `WEBSITE_LEAD_USER_PHONE`
  (the active staff account shown as creator of website leads).
- `python manage.py website_leads_check` prints what is set and what is missing.

