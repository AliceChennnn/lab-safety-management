"""Read-only audit trace pages for platform administrators and lab leaders."""
from django.core.paginator import Paginator

from accounts.middleware import request_context
from common.page_responses import business_read_page, protected_page
from org.models import Lab
from org.permissions import require_lab_leader
from . import selectors
from .access import record_query_access


def _page(request, rows):
    page = Paginator(rows, selectors.DEFAULT_PAGE_SIZE).get_page(request.GET.get("page"))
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
    filters = selectors.normalize_filters(**_filter_kwargs(request))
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
    filters = selectors.normalize_filters(**_filter_kwargs(request))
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
