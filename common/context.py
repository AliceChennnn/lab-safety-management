from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import uuid4

from common.enums import ActorRole, Scope


def _validate_id(value: int | None, field_name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _validate_metadata(now: datetime, request_id: str) -> None:
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 64:
        raise ValueError("request_id must contain 1 to 64 characters")


def _validate_scope(scope: Scope, lab_id: int | None) -> None:
    if scope is Scope.LAB:
        _validate_id(lab_id, "lab_id")
    elif scope is not Scope.PLATFORM or lab_id is not None:
        raise ValueError("scope must be LAB with a lab_id or PLATFORM without one")


def _validate_actor(actor_id: int | None, actor_role: ActorRole) -> None:
    if not isinstance(actor_role, ActorRole):
        raise ValueError("actor_role must be an ActorRole")
    if actor_role in (ActorRole.ANONYMOUS, ActorRole.SYSTEM):
        if actor_id is not None:
            raise ValueError("ANONYMOUS and SYSTEM cannot have an actor_id")
    else:
        _validate_id(actor_id, "actor_id")


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Trusted request metadata for Session revalidation. Keep out of audit payloads."""

    actor_id: int
    session_key: str = field(repr=False)
    request_id: str
    source_ip: str | None

    def __post_init__(self) -> None:
        _validate_id(self.actor_id, "actor_id")


@dataclass(frozen=True, slots=True)
class OperationContext:
    """Metadata from a verified workflow or an internal system event.

    Construction checks field consistency only. Callers establish authorization.
    """

    actor_id: int | None
    actor_role: ActorRole
    scope: Scope
    lab_id: int | None
    now: datetime
    request_id: str
    event_key: str
    source_ip: str | None

    def __post_init__(self) -> None:
        _validate_metadata(self.now, self.request_id)
        _validate_scope(self.scope, self.lab_id)
        _validate_actor(self.actor_id, self.actor_role)
        if self.actor_role is ActorRole.ANONYMOUS:
            raise ValueError("ANONYMOUS is only allowed in audit contexts")
        if self.actor_role is ActorRole.SYSTEM and self.source_ip is not None:
            raise ValueError("SYSTEM cannot have a source_ip")
        if not isinstance(self.event_key, str) or not self.event_key.strip():
            raise ValueError("event_key must be a nonempty string")


@dataclass(frozen=True, slots=True)
class AnonymousAuditContext:
    """Audit metadata for failures before login establishes an identity."""

    now: datetime
    request_id: str
    source_ip: str | None
    actor_id: None = field(init=False, default=None)
    actor_role: Literal[ActorRole.ANONYMOUS] = field(init=False, default=ActorRole.ANONYMOUS)
    scope: Literal[Scope.PLATFORM] = field(init=False, default=Scope.PLATFORM)
    lab_id: None = field(init=False, default=None)

    def __post_init__(self) -> None:
        _validate_metadata(self.now, self.request_id)


@dataclass(frozen=True, slots=True)
class DeniedAuditContext:
    """Verified facts available when a protected request is refused."""

    actor_id: int | None
    actor_role: ActorRole
    scope: Scope
    lab_id: int | None
    now: datetime
    request_id: str
    source_ip: str | None

    def __post_init__(self) -> None:
        _validate_metadata(self.now, self.request_id)
        _validate_scope(self.scope, self.lab_id)
        _validate_actor(self.actor_id, self.actor_role)
        if self.actor_role is ActorRole.SYSTEM:
            raise ValueError("SYSTEM is not a protected request identity")
        if self.actor_role is ActorRole.ANONYMOUS and self.scope is not Scope.PLATFORM:
            raise ValueError("ANONYMOUS requires PLATFORM scope")


def system_context(
    *, now: datetime, scope: Scope, lab_id: int | None = None, event_key: str
) -> OperationContext:
    """Build an internal system event with its own request ID and caller's event key."""
    return OperationContext(
        actor_id=None,
        actor_role=ActorRole.SYSTEM,
        scope=scope,
        lab_id=lab_id,
        now=now,
        request_id=uuid4().hex,
        event_key=event_key,
        source_ip=None,
    )
