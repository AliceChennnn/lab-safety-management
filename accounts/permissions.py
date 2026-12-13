from datetime import datetime, timedelta
from re import fullmatch

from django.contrib.sessions.models import Session
from django.db import connection
from django.db.transaction import TransactionManagementError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from common.context import RequestContext
from common.exceptions import AccessDenied, AuthRequired

from .models import User

SESSION_IDLE = timedelta(minutes=30)


def _session_for_key(session_key, *, lock=False):
    if not isinstance(session_key, str) or not fullmatch(r"[a-z0-9]{32}", session_key):
        return None
    rows = Session.objects.select_for_update() if lock else Session.objects
    return rows.filter(pk=session_key).first()


def _session_owner(session):
    if session is None:
        return None
    user_id = session.get_decoded().get("user_id")
    return user_id if type(user_id) is int and 0 < user_id < 2**63 else None


def _validate_session(user, session, now):
    if (user is None or not user.is_active or user.account_type not in User.AccountType.values
            or session is None or session.expire_date <= now):
        raise AuthRequired()
    data = session.get_decoded()
    user_id, version = data.get("user_id"), data.get("session_version")
    if type(user_id) is not int or user_id != user.pk:
        raise AuthRequired()
    if type(version) is not int or version != user.session_version:
        raise AuthRequired()
    try:
        raw_activity = data.get("last_activity_at")
        activity = parse_datetime(raw_activity) if isinstance(raw_activity, str) else None
    except (ValueError, OverflowError):
        raise AuthRequired() from None
    if activity is None or timezone.is_naive(activity) or now - activity >= SESSION_IDLE:
        raise AuthRequired()
    return activity


def _current_user(ctx, now=None):
    user = User.objects.filter(pk=ctx.actor_id).first()
    session = _session_for_key(ctx.session_key)
    _validate_session(user, session, timezone.now() if now is None else now)
    return user


def require_authenticated(ctx: RequestContext) -> User:
    return _current_user(ctx)


def require_business_account(ctx: RequestContext) -> User:
    user = require_authenticated(ctx)
    if user.account_type != User.AccountType.BUSINESS:
        raise AccessDenied()
    return user


def require_platform_admin(ctx: RequestContext) -> User:
    user = require_authenticated(ctx)
    if user.account_type != User.AccountType.ADMIN:
        raise AccessDenied()
    return user


def lock_session(ctx: RequestContext) -> None:
    """Lock the current Session after the caller has taken the necessary User locks.

    The caller must sample time and call revalidate_session after acquiring locks.
    """
    if not connection.in_atomic_block:
        raise TransactionManagementError("Session locking requires the caller's transaction.")
    row = _session_for_key(ctx.session_key, lock=True)
    if _session_owner(row) != ctx.actor_id:
        raise AuthRequired()


def revalidate_session(ctx: RequestContext, *, now: datetime) -> User:
    """Re-read current state after caller has locked the User and Session rows."""
    if not connection.in_atomic_block:
        raise TransactionManagementError("Session revalidation requires the caller's locked transaction.")
    return _current_user(ctx, now)
