"""Read-only audit trace pages for platform administrators and lab leaders."""
from django.core.paginator import Paginator
from django.utils import timezone

from accounts.middleware import request_context
from common.exceptions import InvalidInput
from common.page_responses import business_read_page, protected_page
from org.models import Lab
from org.permissions import require_lab_leader
from . import selectors
from .access import record_query_access

SNAPSHOT_PARAM = "as_of"


def _page(request, rows):
    paginator = Paginator(rows, selectors.DEFAULT_PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))
    # Evaluate both the count and page rows before inserting this request's
    # own AUDIT_QUERIED event. The stable snapshot also keeps later pages from
    # counting access events generated while navigating the same result set.
    _ = paginator.count
    page.object_list = list(page.object_list)
    return page


def _filter_kwargs(request):
    return {
        "occurred_from": request.GET.get("occurred_from", ""),
        "occurred_to": request.GET.get("occurred_to", ""),
        "action": request.GET.get("action", ""),
        "actor": request.GET.get("actor", ""),
        "result": request.GET.get("result", ""),
        "lab": request.GET.get("lab", ""),
    }


def _snapshot_at(request):
    raw = request.GET.get(SNAPSHOT_PARAM, "")
    if raw:
        snapshot = selectors.parse_datetime(raw)
        if snapshot is None:
            raise InvalidInput("分页时间快照无效。")
    else:
        snapshot = timezone.now()
    return min(snapshot, timezone.now())


def _ensure_snapshot_param(request, snapshot):
    if SNAPSHOT_PARAM in request.GET:
        return
    query = request.GET.copy()
    query[SNAPSHOT_PARAM] = snapshot.isoformat()
    request.GET = query


def _prepare_filters(request):
    snapshot = _snapshot_at(request)
    _ensure_snapshot_param(request, snapshot)
    filters = selectors.normalize_filters(**_filter_kwargs(request))
    if filters["occurred_to"] is None or filters["occurred_to"] > snapshot:
        filters["occurred_to"] = snapshot
    return filters


def _common_context(request, page, filters):
    return {
        "page_obj": page,
        "filters": filters,
        "raw_filters": _filter_kwargs(request),
        "action_choices": selectors.action_choices(),
        "result_choices": selectors.result_choices(),
    }


@protected_page("audit/list.html", platform=True)
def platform_audit_logs(request, *, user_id):
    filters = _prepare_filters(request)
    page = _page(request, selectors.list_platform_audit_logs(filters))
    record_query_access(
        request_ctx=request_context(request),
        actor_id=user_id,
        platform=True,
        lab_id=None,
        returned_count=len(page.object_list),
    )
    return _common_context(request, page, filters)


@business_read_page("audit/list.html")
def lab_audit_logs(request, *, user_id, lab_id):
    require_lab_leader(user_id, lab_id)
    filters = _prepare_filters(request)
    page = _page(request, selectors.list_lab_audit_logs(lab_id=lab_id, filters=filters))
    record_query_access(
        request_ctx=request_context(request),
        actor_id=user_id,
        platform=False,
        lab_id=lab_id,
        returned_count=len(page.object_list),
    )
    lab = Lab.objects.get(pk=lab_id)
    return {
        **_common_context(request, page, filters),
        "lab": {"id": lab_id, "name": lab.name, "is_member": True},
        "review_lab": lab,
        "lab_id": lab_id,
        "lab_name": lab.name,
        "leader": True,
    }
