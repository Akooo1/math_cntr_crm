"""Sign-ups from the public website: POST /api/veb-sayt/lid/ (docs/modules/crm.md)."""

import json

import pytest
from django.core.management import call_command

from apps.core.roles import Role
from apps.crm import selectors
from apps.crm.models import Lead, LeadActivity, LeadStage
from tests.factories import BranchFactory, UserFactory, make_lead

URL = "/api/veb-sayt/lid/"
TOKEN = "t0ken-for-tests-only"
pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(settings):
    branch = BranchFactory(name="Pavarot")
    BranchFactory(name="Dagbetskiy")
    creator = UserFactory(role=Role.SALES_MANAGER, phone="+998901112233", branches=[branch])
    settings.WEBSITE_LEAD_TOKEN = TOKEN
    settings.WEBSITE_LEAD_BRANCHES = "dagbetskiy=Dagbetskiy; pavarot=pavarot"
    settings.WEBSITE_LEAD_USER_PHONE = "+998 90 111 22 33"
    return {"branch": branch, "creator": creator}


def payload(**over):
    data = {
        "parent_name": "Dilnoza",
        "phone": "+998901234567",
        "grade": 3,
        "branch": "pavarot",
        "comment": "Kechqurun qulay",
        "language": "ru",
        "source": "website",
    }
    data.update(over)
    return data


def post(client, data, token=TOKEN, raw=None):
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
    body = raw if raw is not None else json.dumps(data)
    return client.post(URL, body, content_type="application/json", **headers)


def test_creates_a_new_lead(client, setup):
    resp = post(client, payload())
    assert resp.status_code == 201
    assert resp.json() == {"ok": True, "created": True}
    lead = Lead.objects.get()
    assert lead.branch == setup["branch"]
    assert lead.full_name == "Dilnoza"
    assert lead.phone == "+998901234567"
    assert lead.phone_normalized == "998901234567"
    assert lead.source.name == "Veb-sayt"
    assert lead.stage.kind == LeadStage.Kind.NEW
    assert lead.created_by == setup["creator"]
    assert lead.manager is None
    assert "3" in lead.notes and "Kechqurun qulay" in lead.notes
    assert lead.activities.filter(kind=LeadActivity.Kind.CREATED).count() == 1


def test_repeat_sign_up_becomes_a_note_on_the_open_lead(client, setup):
    assert post(client, payload()).status_code == 201
    resp = post(client, payload(phone="90 123 45 67", grade=4, comment="Yana"))
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "created": False}
    lead = Lead.objects.get()
    note = lead.activities.get(kind=LeadActivity.Kind.NOTE)
    assert "4" in note.text and "Yana" in note.text
    assert note.created_by == setup["creator"]


def test_lost_or_converted_lead_gets_a_new_lead(client, setup):
    old = make_lead(setup["creator"], setup["branch"], phone="+998901234567")
    Lead.objects.filter(pk=old.pk).update(stage=selectors.stage_of_kind(LeadStage.Kind.LOST))
    assert post(client, payload()).status_code == 201
    assert Lead.objects.count() == 2


def test_source_is_reused(client, setup):
    post(client, payload())
    post(client, payload(phone="+998935426352"))
    assert Lead.objects.values("source").distinct().count() == 1


@pytest.mark.parametrize("token", [None, "wrong", TOKEN + "x"])
def test_bad_token_is_refused(client, setup, token):
    assert post(client, payload(), token=token).status_code == 401
    assert not Lead.objects.exists()


def test_off_without_a_token(client, setup, settings):
    settings.WEBSITE_LEAD_TOKEN = ""
    assert post(client, payload(), token="").status_code == 404


def test_get_is_not_allowed(client, setup):
    assert client.get(URL, HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code == 405


@pytest.mark.parametrize(
    "over, field",
    [
        ({"phone": "12345"}, "phone"),
        ({"phone": "+7 900 123 45 67"}, "phone"),
        ({"grade": 5}, "grade"),
        ({"parent_name": "A"}, "parent_name"),
        ({"language": "en"}, "language"),
        ({"branch": ""}, "branch"),
    ],
)
def test_invalid_fields(client, setup, over, field):
    resp = post(client, payload(**over))
    assert resp.status_code == 400
    assert field in resp.json()["fields"]
    assert not Lead.objects.exists()


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", ""])
def test_bad_json(client, setup, raw):
    assert post(client, None, raw=raw).status_code == 400


def test_too_large(client, setup):
    assert post(client, payload(comment="x" * 9000)).status_code == 413


def test_unmapped_branch_or_missing_creator_is_503(client, setup, settings):
    assert post(client, payload(branch="qorasuv")).status_code == 503
    settings.WEBSITE_LEAD_USER_PHONE = "+998900000000"
    assert post(client, payload()).status_code == 503
    assert not Lead.objects.exists()


def test_check_command(setup, capsys):
    call_command("website_leads_check")
    out = capsys.readouterr().out
    assert "Website sign-ups are ready." in out
