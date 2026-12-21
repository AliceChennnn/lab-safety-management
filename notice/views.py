from django.core.paginator import Paginator
from django.shortcuts import redirect

from accounts.models import User
from common.page_responses import protected_page
from org.selectors import pending_creation_count
from workflows import notice as workflow

from . import selectors, targets


def _navigation(account):
    if account.account_type == User.AccountType.ADMIN:
        return {"pending_count": pending_creation_count()}
    return {}


@protected_page("notice/inbox.html", platform=None)
def inbox(request, *, account):
    unread = request.GET.get("unread") == "1"
    rows = selectors.list_my_notifications(user_id=account.pk, unread_only=unread)
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    summaries = targets.inbox_device_targets(account=account, notification_ids=[row["id"] for row in page])
    for row in page:
        row["device_target"] = summaries.get(row["id"])
    return {"page_obj": page, "unread_only": unread, **_navigation(account)}


@protected_page("notice/notification_detail.html", platform=None)
def notification_detail(request, *, account, notification_id):
    item = selectors.get_my_notification(user_id=account.pk, notification_id=notification_id)
    target = targets.notification_target(account=account, notification_id=notification_id)
    return {"item": item, "target": target, "target_url": target.get("url"), **_navigation(account)}


@protected_page(platform=None, methods=("POST",), result_list="notice:notification_detail",
                result_params=("notification_id",), result_label="查询通知状态")
def mark_read(request, *, request_ctx, notification_id):
    workflow.mark_notification_read(request_ctx=request_ctx, notification_id=notification_id)
    return redirect("notice:notification_detail", notification_id=notification_id)


@protected_page(platform=None, methods=("POST",), result_list="notice:inbox", result_label="查询通知状态")
def mark_all_read(request, *, request_ctx):
    workflow.mark_all_notifications_read(request_ctx=request_ctx)
    return redirect("notice:inbox")
