from django.db.models import QuerySet

from common.exceptions import ResourceNotFound

from .models import Notification


def _inbox(user_id: int) -> QuerySet:
    """调用方从已验证的当前账号取 ID。历史通知不依赖当地成员关系。"""
    if type(user_id) is not int or not 0 < user_id < 2**63:
        return Notification.objects.none()
    return Notification.objects.filter(recipient_id=user_id, recipient__is_active=True)


def list_my_notifications(*, user_id: int, unread_only: bool = False) -> QuerySet:
    rows = _inbox(user_id)
    if unread_only:
        rows = rows.filter(read_at__isnull=True)
    return rows.order_by("-created_at", "-pk").values("id", "title", "created_at", "read_at")


def get_my_notification(*, user_id: int, notification_id: int) -> dict:
    if type(notification_id) is not int or not 0 < notification_id < 2**63:
        raise ResourceNotFound()
    try:
        return _inbox(user_id).values("id", "title", "content", "created_at", "read_at").get(pk=notification_id)
    except Notification.DoesNotExist:
        raise ResourceNotFound() from None


def get_unread_count(user_id) -> int:
    """Count unread notifications for an account selected by a trusted caller."""
    return _inbox(user_id).filter(read_at__isnull=True).count()
