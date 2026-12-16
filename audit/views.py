"""Read-only audit trace pages for platform administrators and lab leaders."""
from accounts.middleware import request_context
from common.page_responses import business_read_page, protected_page
from org.models import Lab
from org.permissions import require_lab_leader
from . import selectors
from .access import record_query_access

CURSOR_PARAM = "cursor"


def _filter_kwargs(request):
    return {
        "occurred_from": request.GET.get("occurred_from", ""),
        "occurred_to": request.GET.get("occurred_to", ""),
        "action": request.GET.get("action", ""),
        "actor": request.GET.get("actor", ""),
        "result": request.GET.get("result", ""),
        "lab": request.GET.get("lab", ""),
    }


def _prepare_filters(request):
    return selectors.normalize_filters(**_filter_kwargs(request))


def _first_page_query(request):
    query = request.GET.copy()
    query.pop(CURSOR_PARAM, None)
    return query.urlencode()


def _common_context(request, rows, next_cursor, filters):
    return {
        "page_obj": rows,
        "next_cursor": next_cursor,
        "has_next": bool(next_cursor),
        "has_cursor": bool(request.GET.get(CURSOR_PARAM, "").strip()),
        "first_page_query": _first_page_query(request),
        "filters": filters,
        "raw_filters": _filter_kwargs(request),
        "action_choices": selectors.action_choices(),
        "result_choices": selectors.result_choices(),
    }


@protected_page("audit/list.html", platform=True)
def platform_audit_logs(request, *, user_id):
    filters = _prepare_filters(request)
    rows, next_cursor = selectors.list_platform_audit_logs(
        filters, cursor=request.GET.get(CURSOR_PARAM, ""),
    )
    record_query_access(
        request_ctx=request_context(request),
        actor_id=user_id,
        platform=True,
        lab_id=None,
        returned_count=len(rows),
    )
    return _common_context(request, rows, next_cursor, filters)


@business_read_page("audit/list.html", not_found_denial=True)
def lab_audit_logs(request, *, user_id, lab_id):
    require_lab_leader(user_id, lab_id)
    filters = _prepare_filters(request)
    rows, next_cursor = selectors.list_lab_audit_logs(
        lab_id=lab_id, filters=filters, cursor=request.GET.get(CURSOR_PARAM, ""),
    )
    record_query_access(
        request_ctx=request_context(request),
        actor_id=user_id,
        platform=False,
        lab_id=lab_id,
        returned_count=len(rows),
    )
    lab = Lab.objects.get(pk=lab_id)
    return {
        **_common_context(request, rows, next_cursor, filters),
        "lab": {"id": lab_id, "name": lab.name, "is_member": True},
        "review_lab": lab,
        "lab_id": lab_id,
        "lab_name": lab.name,
        "leader": True,
    }