import logging
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from re import fullmatch

from django.contrib.auth import password_validation
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import ValidationError
from django.db import Error, IntegrityError, connection, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from audit.services import Action, Result, record_denial, record_event
from common.context import AnonymousAuditContext, DeniedAuditContext, OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AuthRequired, CommitOutcomeUnknown, InvalidInput, ServiceUnavailable, StateConflict

from .forms import BusinessRegistrationForm
from .models import User
from .permissions import SESSION_IDLE, _session_for_key, _session_owner, _validate_session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LoginRequest:
    request_id: str
    source_ip: str | None
    previous_session_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class LoginResult:
    session_key: str | None = field(default=None, repr=False)


@contextmanager
def _account_transaction(request_id):
    """Own the commit boundary for an account-only write."""
    if connection.in_atomic_block:
        raise TransactionManagementError("Account writes require an outermost transaction.")
    try:
        autocommit = connection.get_autocommit()
    except Error:
        raise ServiceUnavailable() from None
    if not autocommit:
        raise TransactionManagementError("Account writes require autocommit on entry.")

    reached_commit = False
    try:
        with transaction.atomic(durable=True):
            yield
            if connection.needs_rollback:
                raise ServiceUnavailable()
            reached_commit = True
    except Error:
        if reached_commit:
            # An error at commit or connection cleanup cannot establish rollback.
            with suppress(Error):
                connection.close()
            if isinstance(request_id, str) and fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id):
                logger.error("COMMIT_OUTCOME_UNKNOWN request_id=%s", request_id)
            else:
                logger.error("COMMIT_OUTCOME_UNKNOWN")
            raise CommitOutcomeUnknown() from None
        raise ServiceUnavailable() from None


def _role(user):
    if user.account_type == User.AccountType.ADMIN:
        return ActorRole.PLATFORM_ADMIN
    return ActorRole.BUSINESS_USER


def _success(action, user, request_ctx, now):
    system = action is Action.CREATE_ADMIN
    ctx = OperationContext(
        actor_id=None if system else user.pk, actor_role=ActorRole.SYSTEM if system else _role(user),
        scope=Scope.PLATFORM, lab_id=None, now=now, request_id=request_ctx.request_id,
        event_key=request_ctx.request_id, source_ip=None if system else request_ctx.source_ip,
    )
    record_event(ctx=ctx, action=action, result=Result.SUCCESS, target_type="USER", target_id=user.pk)


def _denied_context(request_ctx, user=None):
    return DeniedAuditContext(
        actor_id=user.pk if user is not None else None,
        actor_role=_role(user) if user is not None else ActorRole.ANONYMOUS,
        scope=Scope.PLATFORM, lab_id=None, now=timezone.now(),
        request_id=request_ctx.request_id, source_ip=request_ctx.source_ip,
    )


def _record_account_failure(action, request_ctx, verified_ctx=None):
    ctx = verified_ctx if verified_ctx is not None else _denied_context(request_ctx)
    record_denial(ctx=ctx, action=action, result=Result.FAILED, reason_code="SERVICE_UNAVAILABLE")


@sensitive_variables("password", "form", "user")
def _create_account(*, username, password, account_type, request_ctx):
    form = BusinessRegistrationForm({"username": username, "password1": password, "password2": password})
    if not form.is_valid():
        raise InvalidInput("用户名或密码不符合要求。")
    username = form.cleaned_data["username"]
    user = User(username=username, account_type=account_type)
    user.set_password(password)
    action = Action.REGISTER if account_type == User.AccountType.BUSINESS else Action.CREATE_ADMIN
    with _account_transaction(request_ctx.request_id):
        try:
            with transaction.atomic():
                user.save(force_insert=True)
        except IntegrityError:
            if User.objects.filter(username=username).exists():
                raise StateConflict("用户名已被使用。") from None
            raise
        _success(action, user, request_ctx, timezone.now())
    return user


@sensitive_variables("password", "request_ctx")
def register_business(*, username, password, request_ctx):
    try:
        return _create_account(username=username, password=password, account_type=User.AccountType.BUSINESS,
                               request_ctx=request_ctx)
    except (InvalidInput, StateConflict) as error:
        ctx = _denied_context(request_ctx)
        record_denial(ctx=ctx, action=Action.REGISTER, result=Result.DENIED, reason_code=error.code)
        raise
    except ServiceUnavailable:
        _record_account_failure(Action.REGISTER, request_ctx)
        raise


@sensitive_variables("password")
def create_platform_admin(*, username, password, request_ctx):
    try:
        return _create_account(username=username, password=password, account_type=User.AccountType.ADMIN,
                               request_ctx=request_ctx)
    except ServiceUnavailable:
        ctx = OperationContext(None, ActorRole.SYSTEM, Scope.PLATFORM, None, timezone.now(),
                               request_ctx.request_id, request_ctx.request_id, None)
        record_event(ctx=ctx, action=Action.CREATE_ADMIN, result=Result.FAILED,
                     reason_code="SERVICE_UNAVAILABLE", target_type="", target_id=None)
        raise


def _login_denial(user, password_matches, expected_type, now):
    if not user.is_active:
        return "ACCOUNT_DISABLED"
    if user.locked_until is not None and user.locked_until > now:
        return "LOGIN_LOCKED"
    if user.locked_until is not None:
        user.locked_until = None
        user.failed_login_count = 0
    if password_matches and user.account_type == expected_type:
        user.failed_login_count = 0
        reason = None
    else:
        user.failed_login_count += 1
        if user.failed_login_count >= 5:
            user.locked_until = now + timedelta(minutes=10)
        reason = "LOGIN_REJECTED" if user.account_type == expected_type else "WRONG_ENTRY"
    user.save(update_fields=["failed_login_count", "locked_until"])
    return reason


def _session_data(user, now):
    return {"user_id": user.pk, "session_version": user.session_version, "last_activity_at": now.isoformat()}


@sensitive_variables("store")
def _create_session(user, now):
    store = SessionStore()
    store.update(_session_data(user, now))
    store.set_expiry(now + SESSION_IDLE)
    store.create()
    return store.session_key


def _audit_failed_login(request_ctx, reason, candidate_id=None, *, result=Result.DENIED):
    ctx = AnonymousAuditContext(timezone.now(), request_ctx.request_id, request_ctx.source_ip)
    record_event(ctx=ctx, action=Action.LOGIN, result=result, reason_code=reason,
                 target_type="USER" if candidate_id is not None else "", target_id=candidate_id)


@sensitive_variables("password", "request_ctx")
def authenticate_login(*, username, password, expected_type, request_ctx):
    if expected_type not in User.AccountType.values:
        raise ValueError("Unknown login entry.")
    if (not isinstance(username, str) or not 1 <= len(username) <= 150
            or not isinstance(password, str) or not 1 <= len(password) <= 128):
        _audit_failed_login(request_ctx, "LOGIN_REJECTED")
        return LoginResult()
    try:
        return _login_in_transaction(username, password, expected_type, request_ctx)
    except ServiceUnavailable:
        _audit_failed_login(request_ctx, "SERVICE_UNAVAILABLE", result=Result.FAILED)
        raise


@sensitive_variables("password", "key", "previous_key", "previous", "user", "locked_users", "request_ctx")
def _login_in_transaction(username, password, expected_type, request_ctx):
    previous_key = request_ctx.previous_session_key
    with _account_transaction(request_ctx.request_id):
        candidate_id = User.objects.filter(username=User.normalize_username(username)).values_list(
            "pk", flat=True
        ).first()
        previous_owner = _session_owner(_session_for_key(previous_key))
        ids = {value for value in (candidate_id, previous_owner) if value is not None}
        locked_users = {pk: User.objects.select_for_update().filter(pk=pk).first() for pk in sorted(ids)}
        user = locked_users.get(candidate_id)
        if user is None:
            make_password(password)
            reason, candidate_id = "LOGIN_REJECTED", None
        else:
            previous = _session_for_key(previous_key, lock=True) if locked_users.get(previous_owner) else None
            password_matches = check_password(password, user.password)
            now = timezone.now()
            reason = _login_denial(user, password_matches, expected_type, now)
            if reason is None:
                key = _create_session(user, now)
                if previous is not None and _session_owner(previous) == previous_owner:
                    previous.delete()
                _success(Action.LOGIN, user, request_ctx, now)
    if reason is not None:
        _audit_failed_login(request_ctx, reason, candidate_id)
        return LoginResult()
    return LoginResult(session_key=key)


def _locked_identity(ctx):
    user = User.objects.select_for_update().filter(pk=ctx.actor_id).first()
    if user is None:
        raise AuthRequired()
    session = _session_for_key(ctx.session_key, lock=True)
    now = timezone.now()
    last_activity = _validate_session(user, session, now)
    return user, session, now, last_activity


def _save_session_activity(user, session, now, last_activity):
    if now > last_activity:
        session.session_data = SessionStore().encode(_session_data(user, now))
        session.expire_date = now + SESSION_IDLE
        session.save(update_fields=["session_data", "expire_date"], force_update=True)


def refresh_session(ctx: RequestContext) -> User:
    """Refresh a foreground interaction that does not already own a transaction."""
    with _account_transaction(ctx.request_id):
        user, session, now, last_activity = _locked_identity(ctx)
        _save_session_activity(user, session, now, last_activity)
    return user


def refresh_locked_session(ctx: RequestContext, *, now: datetime) -> User:
    """Refresh an authorized foreground interaction inside the caller's locked transaction.

    The workflow owns the User and Session locks and supplies its current lock-time sample.
    This call revalidates the persisted session before saving activity.
    """
    if not connection.in_atomic_block:
        raise TransactionManagementError("Session activity update requires the caller's locked transaction.")
    user = User.objects.filter(pk=ctx.actor_id).first()
    session = _session_for_key(ctx.session_key)
    last_activity = _validate_session(user, session, now)
    _save_session_activity(user, session, now, last_activity)
    return user


def logout_current(ctx):
    denial_ctx = None
    try:
        with _account_transaction(ctx.request_id):
            user, session, now, _ = _locked_identity(ctx)
            denial_ctx = _denied_context(ctx, user)
            session.delete()
            _success(Action.LOGOUT, user, ctx, now)
    except ServiceUnavailable:
        _record_account_failure(Action.LOGOUT, ctx, denial_ctx)
        raise


@sensitive_variables("old_password", "new_password", "ctx", "user", "session")
def change_password(ctx, *, old_password, new_password):
    denial_ctx = None
    try:
        with _account_transaction(ctx.request_id):
            user, session, now, _ = _locked_identity(ctx)
            denial_ctx = _denied_context(ctx, user)
            if not isinstance(old_password, str) or len(old_password) > 128 or not check_password(
                old_password, user.password,
            ):
                raise InvalidInput("原密码不正确。")
            if not isinstance(new_password, str):
                raise InvalidInput("新密码不符合要求。")
            try:
                password_validation.validate_password(new_password, user=user)
            except ValidationError:
                raise InvalidInput("新密码不符合要求。") from None
            user.set_password(new_password)
            # Hashing and validators take time even while both rows are locked.
            now = timezone.now()
            _validate_session(user, session, now)
            user.session_version += 1
            user.save(update_fields=["password", "session_version"])
            session.delete()
            _success(Action.CHANGE_PASSWORD, user, ctx, now)
    except InvalidInput as error:
        record_denial(ctx=denial_ctx, action=Action.CHANGE_PASSWORD, result=Result.DENIED,
                      reason_code=error.code)
        raise
    except ServiceUnavailable:
        _record_account_failure(Action.CHANGE_PASSWORD, ctx, denial_ctx)
        raise
