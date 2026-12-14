"""个人通知已读入口。仅接受 AUTH 建立的请求上下文。"""

from contextlib import suppress

from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit.models import Result
from audit.services import Action, record_denial
from common.context import DeniedAuditContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, AuthRequired, InvalidInput, ResourceNotFound, ServiceUnavailable
from common.transactions import TransactionOutcome, business_transaction, lock_users
from notice import services
from notice.models import Notification


def _record_denial(ctx, error, user):
    if isinstance(error, AuthRequired):
        actor_id, role = None, ActorRole.ANONYMOUS
    elif user is not None:
        actor_id = user.pk
        role = ActorRole.PLATFORM_ADMIN if user.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
    else:
        return
    facts = DeniedAuditContext(
        actor_id, role, Scope.PLATFORM, None, timezone.now(), ctx.request_id, ctx.source_ip,
    )
    record_denial(ctx=facts, action=Action.PROTECTED_ACCESS, result=Result.DENIED, reason_code=error.code)


def _lock_notifications(recipient_id, notification_id):
    rows = Notification.objects.select_for_update().filter(recipient_id=recipient_id)
    if notification_id is not None:
        return rows.filter(pk=notification_id).exists()

    # 必须实际读取行来加锁，COUNT 聚合不能替代 FOR UPDATE。
    unread = rows.filter(read_at__isnull=True).order_by("pk").values_list("pk", flat=True)
    return sum(1 for _ in unread.iterator())


def _mark_read(ctx, notification_id):
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    receipt = user = None
    try:
        with business_transaction(request_id=ctx.request_id) as receipt:
            try:
                lock_users(user_ids=(ctx.actor_id,))
            except ResourceNotFound:
                raise AuthRequired() from None
            lock_session(ctx)
            locked = _lock_notifications(ctx.actor_id, notification_id)
            now = timezone.now()
            user = revalidate_session(ctx, now=now)
            # 仅在锁后重验通过后报告本人范围内的缺失，不探查其他收件人。
            if notification_id is not None and not locked:
                raise ResourceNotFound()
            refresh_locked_session(ctx, now=now)
            if notification_id is not None:
                return services.mark_notification_read(
                    recipient_id=user.pk, notification_id=notification_id, now=now,
                )
            changed = services.mark_all_notifications_read(recipient_id=user.pk, now=now)
            if changed != locked:
                raise ServiceUnavailable()
            return changed
    except (AuthRequired, AccessDenied) as error:
        if receipt is not None and receipt.outcome is TransactionOutcome.ROLLED_BACK:
            with suppress(Exception):
                _record_denial(ctx, error, user)
        raise


def mark_notification_read(*, request_ctx: RequestContext, notification_id: int) -> bool:
    """首次标记返回 True，已读返回 False。无效 ID 不得落入批量入口。"""
    if type(notification_id) is not int or not 0 < notification_id < 2**63:
        raise ResourceNotFound()
    return _mark_read(request_ctx, notification_id)


def mark_all_notifications_read(*, request_ctx: RequestContext) -> int:
    """返回本次实际标记的本人未读通知数。"""
    return _mark_read(request_ctx, None)
