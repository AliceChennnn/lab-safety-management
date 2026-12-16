"""Audited manual operations and caller-owned C02 publication."""
from dataclasses import replace

from accounts.services import refresh_locked_session
from audit import services as audit
from audit.announcement_contract import system_created_replay_matches
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import InvalidInput, ServiceUnavailable
from common.transactions import business_savepoint, business_transaction
from notice import announcements as service


def _snapshot(row):
    # Read back the actual parent and latest immutable revision under the parent lock.
    row.refresh_from_db()
    latest = row.revisions.order_by("-revision_no").first()
    if latest is None or (latest.title, latest.content) != (row.title, row.content):
        raise ServiceUnavailable()
    return {"source": row.source, "status": row.status, "revision_no": latest.revision_no}


def _record(ctx, action, row, before):
    after = _snapshot(row)
    if row.lab_id != ctx.lab_id:
        raise ServiceUnavailable()
    if before is None:
        source = "SYSTEM" if ctx.actor_role == ActorRole.SYSTEM else "MANUAL"
        expected = {"source": source, "status": "PUBLISHED", "revision_no": 1}
    elif action == Action.ANNOUNCEMENT_EDITED:
        expected = {**before, "revision_no": before["revision_no"] + 1}
    else:
        expected = {**before, "status": "WITHDRAWN"}
    if after != expected:
        raise ServiceUnavailable()
    log = audit.record_event(
        ctx=ctx, action=action, target_type="ANNOUNCEMENT", target_id=row.pk,
        result=Result.SUCCESS, reason_code=None, before_data=before, after_data=after,
    )
    if log is None or log.pk is None:
        raise ServiceUnavailable()


def _manual(request, lab_id, action, announcement_id=None, **fields):
    if not isinstance(request, RequestContext):
        raise InvalidInput()
    if action != Action.ANNOUNCEMENT_PUBLISHED:
        service._id(announcement_id)
    with business_transaction(request_id=request.request_id):
        with business_savepoint():
            row, now = service._manual_target(request, lab_id, announcement_id)
            ctx = OperationContext(
                actor_id=request.actor_id,
                actor_role=ActorRole.PLATFORM_ADMIN if lab_id is None else ActorRole.LEADER,
                scope=Scope.PLATFORM if lab_id is None else Scope.LAB, lab_id=lab_id, now=now,
                request_id=request.request_id, event_key=action.value.lower(), source_ip=request.source_ip,
            )
            before = _snapshot(row) if row is not None else None
            if action == Action.ANNOUNCEMENT_PUBLISHED:
                row = service._publish(lab_id=lab_id, author_id=ctx.actor_id, now=now, **fields)
            elif action == Action.ANNOUNCEMENT_EDITED:
                service._edit_locked(row, now, ctx.actor_id, **fields)
            elif action == Action.ANNOUNCEMENT_WITHDRAWN:
                service._withdraw_locked(row, now, ctx.actor_id)
            else:
                raise InvalidInput()
            _record(ctx, action, row, before)
            refresh_locked_session(request, now=now)
            return row


def publish_manual_announcement(*, request_ctx, lab_id, title, content):
    return _manual(request_ctx, lab_id, Action.ANNOUNCEMENT_PUBLISHED, title=title, content=content)


def edit_manual_announcement(*, request_ctx, lab_id, announcement_id, expected_revision_no, title, content):
    return _manual(request_ctx, lab_id, Action.ANNOUNCEMENT_EDITED, announcement_id,
                   expected_revision_no=expected_revision_no, title=title, content=content)


def withdraw_manual_announcement(*, request_ctx, lab_id, announcement_id):
    return _manual(request_ctx, lab_id, Action.ANNOUNCEMENT_WITHDRAWN, announcement_id)


def publish_system_announcement(*, lab_id, event_type, event_key, data, ctx):
    """C02 owns locks, caller authentication and the outer business transaction."""
    with business_savepoint():
        row, created = service._publish_system_with_result(
            lab_id=lab_id, event_type=event_type, event_key=event_key, data=data, ctx=ctx,
        )
        if created:
            system = replace(ctx, actor_role=ActorRole.SYSTEM, actor_id=None, source_ip=None)
            _record(system, Action.SYSTEM_ANNOUNCEMENT_CREATED, row, None)
        else:
            # Never backfill an unaudited historical event or silently accept a conflicting receipt.
            logs = list(AuditLog.objects.filter(
                action=Action.SYSTEM_ANNOUNCEMENT_CREATED, target_type="ANNOUNCEMENT", target_id=row.pk,
            )[:2])
            if len(logs) != 1 or not system_created_replay_matches(logs[0], lab_id=lab_id):
                raise service.AnnouncementEventConflict("Missing or conflicting system announcement audit.")
        return row
