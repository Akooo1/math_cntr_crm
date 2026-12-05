from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django import forms
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from . import audit_display, excel, global_search, listing
from .forms import StyledForm, UzDateField
from .middleware import BRANCH_FILTER_SESSION_KEY, BRANCH_PARAM
from .models import AuditLog
from .permissions import (
    accessible_branch_ids,
    has_perm,
    login_required,
    perm_required,
    scope_by_branch,
)
from .registry import registry


def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


@perm_required("dashboard.view")
def home(request):
    widgets = sorted(
        (w for w in registry.widgets.values() if has_perm(request.user, w.permission)),
        key=lambda w: w.order,
    )
    rendered = []
    for w in widgets:
        ctx = w.context(request) if w.context else {}
        rendered.append({"widget": w, "context": ctx})
    return render(request, "core/home.html", {"widgets": rendered})


@login_required
def search(request):
    """Global search results: a partial for the Ctrl+K palette, a full page without JS."""
    q = request.GET.get("q", "").strip()
    groups = global_search.run(request, q)
    template = (
        "core/_search_results.html" if request.headers.get("HX-Request") else "core/search.html"
    )
    return render(
        request, template, {"q": q, "groups": groups, "min_query": global_search.MIN_QUERY}
    )


@login_required
@require_POST
def switch_branch(request):
    raw = request.POST.get("branch") or ""
    allowed = accessible_branch_ids(request.user)
    if raw == "":
        request.session[BRANCH_FILTER_SESSION_KEY] = None
    else:
        try:
            branch_id = int(raw)
        except ValueError:
            branch_id = None
        if branch_id is not None and (allowed is None or branch_id in allowed):
            request.session[BRANCH_FILTER_SESSION_KEY] = branch_id
    target = request.POST.get("next") or "/"
    if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
        target = "/"
    return redirect(_without_branch_params(target))


def _without_branch_params(url: str) -> str:
    """The page to go back to after a switch, minus what pinned it to the old branch: its
    own ?filial= and the page number (page 3 of another branch's list means nothing)."""
    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k not in (BRANCH_PARAM, "page")
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))


class AuditFilterForm(StyledForm):
    actor = forms.ModelChoiceField(
        label=_("User"), queryset=get_user_model().objects.none(), required=False
    )
    branch = forms.TypedChoiceField(label=_("Branch"), required=False, coerce=int, empty_value=None)
    entity_type = forms.ChoiceField(label=_("Object type"), required=False)
    date_from = UzDateField(label=_("From"), required=False)
    date_to = UzDateField(label=_("To"), required=False)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        ids = accessible_branch_ids(user) if user is not None else None
        people = get_user_model().objects.order_by("full_name")
        if ids is not None:  # a branch-limited Direktor: people of those branches (§33)
            people = people.filter(branch_links__branch_id__in=ids).distinct()
        self.fields["actor"].queryset = people
        self.fields["actor"].empty_label = _("All users")
        branches = registry.branch_options_provider(ids) if registry.branch_options_provider else []
        self.fields["branch"].choices = [("", _("All branches"))] + [
            (b.id, b.name) for b in branches
        ]
        types = AuditLog.objects.order_by().values_list("entity_type", flat=True).distinct()
        self.fields["entity_type"].choices = [("", _("All objects"))] + sorted(
            ((t, str(audit_display.entity_label(t))) for t in types), key=lambda c: c[1]
        )


def _blank(value) -> str:
    return "" if value is None else str(value)


@perm_required("audit.view")
def audit_log(request):
    data = request.GET.copy()
    if "branch" not in data and request.branch_filter:
        data["branch"] = str(request.branch_filter)  # no branch chosen here: the top bar's
    # A Direktor limited to some branches sees only those branches' entries; center-wide
    # entries (no branch) stay with the people who see every branch (SPEC §33).
    base = scope_by_branch(AuditLog.objects.all(), request.user, field="branch_id")
    form = AuditFilterForm(data or None, user=request.user)
    qs = base.select_related("actor")
    if form.is_valid():
        data = form.cleaned_data
        if data["actor"]:
            qs = qs.filter(actor=data["actor"])
        if data["branch"]:
            qs = qs.filter(branch_id=data["branch"])
        if data["entity_type"]:
            qs = qs.filter(entity_type=data["entity_type"])
        if data["date_from"]:
            qs = qs.filter(created_at__date__gte=data["date_from"])
        if data["date_to"]:
            qs = qs.filter(created_at__date__lte=data["date_to"])
    ids = accessible_branch_ids(request.user)
    branches = registry.branch_options_provider(ids) if registry.branch_options_provider else []
    branch_names = {b.id: b.name for b in branches}
    if request.GET.get("excel"):
        rows = []
        for e in qs[:20000]:
            details = "; ".join(
                f"{c['label']}: {_blank(c['before'])} → {_blank(c['after'])}"
                for c in audit_display.changes(e)
            )
            rows.append(
                [
                    timezone.localtime(e.created_at).strftime("%d.%m.%Y %H:%M"),
                    e.actor.full_name if e.actor else str(_("System")),
                    str(audit_display.verb_label(e.action)),
                    str(audit_display.entity_label(e.entity_type)),
                    e.entity_id,
                    branch_names.get(e.branch_id, ""),
                    e.reason,
                    details,
                ]
            )
        headers = [
            _("Time"),
            _("User"),
            _("Action"),
            _("Object type"),
            _("Object ID"),
            _("Branch"),
            _("Reason"),
            _("Details"),
        ]
        return excel.response(
            "harakatlar-jurnali", excel.workbook(_("Audit log"), headers, rows, ["text"] * 8)
        )
    filtered = listing.active_filters(
        request, ["actor", "branch", "entity_type", "date_from", "date_to"]
    )
    totals = listing.totals(base, qs if filtered else None)
    page, query = listing.paginate(request, qs)
    entries = [
        {
            "obj": e,
            "verb": audit_display.verb_label(e.action),
            "entity": audit_display.entity_label(e.entity_type),
            "branch": branch_names.get(e.branch_id, ""),
            "changes": audit_display.changes(e),
        }
        for e in page.object_list
    ]
    return render(
        request,
        "core/audit_log.html",
        {"form": form, "page": page, "entries": entries, "query": query, "totals": totals},
    )


# --- Error pages (Uzbek; Django's defaults are English) ---------------------------


def bad_request(request, exception=None):
    return render(request, "errors/400.html", status=400)


def permission_denied(request, exception=None):
    return render(request, "errors/403.html", status=403)


def page_not_found(request, exception=None):
    return render(request, "errors/404.html", status=404)


def server_error(request):
    return render(request, "errors/500.html", status=500)


def csrf_failure(request, reason=""):
    return render(request, "errors/csrf.html", status=403)
