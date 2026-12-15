"""Audit access recording for B04 query pages."""
from __future__ import annotations

from django.utils import timezone

from audit.models import Result
from audit.services import Action, record_event
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope


def record_query_access(
    *,
    request_ctx: RequestContext,
    actor_id: int,
    platform: bool,
    lab_id: int | None,
    returned_count: int,
):
    """Write one successful query-access event in the caller's GET transaction.

    The query rows are read first; this event intentionally does not recursively
    call the query selector and does not identify a single target object.
    """
    now = timezone.now()
    if platform:
        scope = Scope.PLATFORM
        event_lab_id = None
        role = ActorRole.PLATFORM_ADMIN
    else:
        if type(lab_id) is not int or lab_id <= 0:
            raise ValueError("Lab audit access requires a valid lab_id.")
        scope = Scope.LAB
        event_lab_id = lab_id
        role = ActorRole.LEADER

    ctx = OperationContext(
        actor_id=actor_id,
        actor_role=role,
        scope=scope,
        lab_id=event_lab_id,
        now=now,
        request_id=request_ctx.request_id,
        event_key=f"audit-query:{request_ctx.request_id}",
        source_ip=request_ctx.source_ip,
    )
    return record_event(
        ctx=ctx,
        action=Action.AUDIT_QUERIED,
        target_type=None,
        target_id=None,
        result=Result.SUCCESS,
        before_data=None,
        after_data={"returned_count": returned_count},
    )
