"""Announcement audit contract for M3.A03.

The audit layer only records the frozen announcement facts.  Title, body and
other free text are intentionally absent; callers still own announcement
locking, revision persistence, authorization and the system-event replay
gate based on ``Announcement.event_key`` / ``created``.
"""
from common.context import OperationContext
from common.enums import ActorRole, Scope

from .models import Result

_PUBLISHED = "ANNOUNCEMENT_PUBLISHED"
_EDITED = "ANNOUNCEMENT_EDITED"
_WITHDRAWN = "ANNOUNCEMENT_WITHDRAWN"
_SYSTEM_CREATED = "SYSTEM_ANNOUNCEMENT_CREATED"

ANNOUNCEMENT_ACTIONS = frozenset({_PUBLISHED, _EDITED, _WITHDRAWN, _SYSTEM_CREATED})
TARGET_TYPE = "ANNOUNCEMENT"

_MANUAL = "MANUAL"
_SYSTEM = "SYSTEM"
_PUBLISHED_STATUS = "PUBLISHED"
_WITHDRAWN_STATUS = "WITHDRAWN"

_SYSTEM_CREATED_AFTER = {"source": _SYSTEM, "status": _PUBLISHED_STATUS, "revision_no": 1}

_MANUAL_ACTOR_COMBINATIONS = (
    (Scope.PLATFORM, ActorRole.PLATFORM_ADMIN),
    (Scope.LAB, ActorRole.LEADER),
)
_ALLOWED_ACTOR_COMBINATIONS = {
    _PUBLISHED: _MANUAL_ACTOR_COMBINATIONS,
    _EDITED: _MANUAL_ACTOR_COMBINATIONS,
    _WITHDRAWN: _MANUAL_ACTOR_COMBINATIONS,
    _SYSTEM_CREATED: ((Scope.LAB, ActorRole.SYSTEM),),
}


def target_for(action):
    if action not in ANNOUNCEMENT_ACTIONS:
        raise ValueError("Unsupported announcement audit action.")
    return TARGET_TYPE


def _valid_revision(value) -> bool:
    return type(value) is int and not isinstance(value, bool) and value > 0


def _valid_snapshot(value, *, source, status, revision=None) -> bool:
    if type(value) is not dict:
        return False
    if set(value) != {"source", "status", "revision_no"}:
        return False
    if value.get("source") != source or value.get("status") != status:
        return False
    actual_revision = value.get("revision_no")
    if not _valid_revision(actual_revision):
        return False
    return revision is None or actual_revision == revision


def validate_fields(ctx, action, result, reason_code, target_id):
    if action not in ANNOUNCEMENT_ACTIONS:
        raise ValueError("Unsupported announcement audit action.")
    if result != Result.SUCCESS:
        raise ValueError("Announcement audit actions only accept verified success events.")
    if not isinstance(ctx, OperationContext) or reason_code not in (None, ""):
        raise ValueError("Announcement audit requires a verified operation context.")

    combinations = _ALLOWED_ACTOR_COMBINATIONS[action]
    if (ctx.scope, ctx.actor_role) not in combinations:
        raise ValueError("Invalid scope or role for this announcement audit action.")
    if ctx.scope is Scope.LAB and ctx.lab_id is None:
        raise ValueError("Local announcement audit requires a lab scope.")
    if ctx.scope is Scope.PLATFORM and ctx.lab_id is not None:
        raise ValueError("Global announcement audit must use platform scope.")
    if ctx.actor_role is ActorRole.SYSTEM and ctx.actor_id is not None:
        raise ValueError("System announcement audit cannot have a human actor.")
    if target_id is not None and (type(target_id) is not int or target_id <= 0 or target_id >= 2**63):
        raise ValueError("Announcement target must be a positive big integer.")


def system_created_replay_matches(log, *, lab_id) -> bool:
    """Return whether an existing audit row is the canonical system-created event."""
    return (
        log.action == _SYSTEM_CREATED
        and log.result == Result.SUCCESS
        and log.actor_role == ActorRole.SYSTEM
        and log.actor_id is None
        and log.scope == Scope.LAB
        and log.lab_id == lab_id
        and log.target_type == TARGET_TYPE
        and (log.reason_code or "") == ""
        and log.before_data is None
        and log.after_data == _SYSTEM_CREATED_AFTER
    )


def validate_payload(action, before_data, after_data):
    if action == _PUBLISHED:
        valid = (
            before_data is None
            and _valid_snapshot(after_data, source=_MANUAL, status=_PUBLISHED_STATUS, revision=1)
        )
    elif action == _EDITED:
        valid = (
            _valid_snapshot(before_data, source=_MANUAL, status=_PUBLISHED_STATUS)
            and _valid_snapshot(after_data, source=_MANUAL, status=_PUBLISHED_STATUS)
            and after_data["revision_no"] == before_data["revision_no"] + 1
        )
    elif action == _WITHDRAWN:
        valid = (
            _valid_snapshot(before_data, source=_MANUAL, status=_PUBLISHED_STATUS)
            and _valid_snapshot(after_data, source=_MANUAL, status=_WITHDRAWN_STATUS)
            and after_data["revision_no"] == before_data["revision_no"]
        )
    elif action == _SYSTEM_CREATED:
        valid = (
            before_data is None
            and _valid_snapshot(after_data, source=_SYSTEM, status=_PUBLISHED_STATUS, revision=1)
        )
    else:
        raise ValueError("Unsupported announcement audit action.")

    if not valid:
        raise ValueError("Invalid announcement audit snapshot, revision transition or field.")
