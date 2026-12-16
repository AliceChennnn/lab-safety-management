"""Internal NOTICE operations. The caller owns business_transaction and audit."""
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from common.context import OperationContext, RequestContext
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint, lock_users
from org.models import Lab, LabMembership
from org.permissions import require_lab_leader

from .announcement_events import AnnouncementEventConflict, fault_message, incompatible_keys
from .models import Announcement, AnnouncementRevision


def _id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidInput()
    return value


def _text(field, value):
    limit = Announcement._meta.get_field(field).max_length
    if not isinstance(value, str) or len(value) > limit or not value.strip():
        raise InvalidInput()
    # Keep plain text in storage. Templates must use normal autoescaping.
    return value.strip()


def _manual_target(ctx, lab_id, announcement_id=None):
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    if lab_id is not None:
        _id(lab_id)
    lock_users(user_ids=[_id(ctx.actor_id)])
    lock_session(ctx)
    if lab_id is not None:
        Lab.objects.select_for_update().filter(pk=lab_id).first()
        LabMembership.objects.select_for_update().filter(
            lab_id=lab_id, user_id=ctx.actor_id, status=LabMembership.Status.ACTIVE,
        ).first()
    row = None
    if announcement_id is not None:
        row = Announcement.objects.select_for_update().filter(
            pk=_id(announcement_id), lab_id=lab_id, source=Announcement.Source.MANUAL,
        ).first()
    now = timezone.now()
    actor = revalidate_session(ctx, now=now)
    if lab_id is None:
        if actor.account_type != User.AccountType.ADMIN:
            raise AccessDenied()
    else:
        require_lab_leader(actor.pk, lab_id)
    if announcement_id is not None:
        if row is None:
            raise ResourceNotFound()
        if row.status != Announcement.Status.PUBLISHED:
            raise StateConflict()
    return row, now


def _append(row, number, author_id, now):
    AnnouncementRevision.objects.create(
        announcement=row, revision_no=number, title=row.title, content=row.content,
        created_by_id=author_id, created_at=now,
    )


def _publish(*, lab_id, title, content, now, author_id=None, event_key=None):
    # INSERT holds the new parent's exclusive lock through the caller's commit.
    row = Announcement.objects.create(
        lab_id=lab_id, title=_text("title", title), content=_text("content", content),
        source=Announcement.Source.SYSTEM if event_key else Announcement.Source.MANUAL,
        published_by_id=author_id, published_at=now, event_key=event_key,
    )
    _append(row, 1, author_id, now)
    return row


def publish_manual_announcement(*, ctx: RequestContext, lab_id, title, content) -> Announcement:
    with business_savepoint():
        _, now = _manual_target(ctx, lab_id)
        return _publish(lab_id=lab_id, title=title, content=content, now=now, author_id=ctx.actor_id)


def edit_manual_announcement(
    *, ctx: RequestContext, lab_id, announcement_id, expected_revision_no, title, content,
) -> Announcement:
    with business_savepoint():
        row, now = _manual_target(ctx, lab_id, _id(announcement_id))
        return _edit_locked(row, now, ctx.actor_id, expected_revision_no=expected_revision_no,
                            title=title, content=content)


def _edit_locked(row, now, actor_id, *, expected_revision_no, title, content):
    if type(expected_revision_no) is not int or not 1 <= expected_revision_no <= 2**32 - 1:
        raise InvalidInput()
    previous = row.revisions.order_by("-revision_no").first()
    if (previous is None or previous.revision_no != expected_revision_no
            or (previous.title, previous.content) != (row.title, row.content)):
        raise StateConflict()
    row.title = _text("title", title)
    row.content = _text("content", content)
    row.updated_by_id = actor_id
    row.updated_at = now
    row.save(update_fields=["title", "content", "updated_by", "updated_at"])
    _append(row, previous.revision_no + 1, actor_id, now)
    return row


def withdraw_manual_announcement(*, ctx: RequestContext, lab_id, announcement_id) -> Announcement:
    with business_savepoint():
        row, now = _manual_target(ctx, lab_id, _id(announcement_id))
        return _withdraw_locked(row, now, ctx.actor_id)


def _withdraw_locked(row, now, actor_id):
    row.status = Announcement.Status.WITHDRAWN
    row.withdrawn_by_id = actor_id
    row.withdrawn_at = now
    row.save(update_fields=["status", "withdrawn_by", "withdrawn_at"])
    return row


def publish_system_announcement(
    *, lab_id, event_type, event_key, data, ctx: OperationContext,
) -> Announcement:
    """C02 only. Caller locks and verifies actor, Session, fault and equipment,
    persists the transition, then supplies that same lock-time context.
    Required message failures must abort the enclosing workflow.
    """
    row, _ = _publish_system_with_result(
        lab_id=lab_id, event_type=event_type, event_key=event_key, data=data, ctx=ctx,
    )
    return row


def _publish_system_with_result(*, lab_id, event_type, event_key, data, ctx):
    with business_savepoint():
        title, content, validate = fault_message(
            lab_id=lab_id, event_type=event_type, event_key=event_key, data=data, ctx=ctx,
        )
        conflicts = incompatible_keys(data["fault_id"], event_type)
        if conflicts and Announcement.objects.filter(event_key__in=conflicts).exists():
            raise AnnouncementEventConflict("Resolution already announced.")
        existing = Announcement.objects.select_for_update().filter(event_key=event_key).first()
        if existing is not None:
            if (existing.event_key != event_key or existing.source != Announcement.Source.SYSTEM
                    or existing.lab_id != lab_id or existing.published_by_id is not None
                    or existing.revisions.count() != 1
                    or existing.title != title or existing.status != Announcement.Status.PUBLISHED):
                raise AnnouncementEventConflict("Announcement event does not match stored history.")
            validate(existing)
            return existing, False
        validate()
        return _publish(lab_id=lab_id, title=title, content=content, now=ctx.now, event_key=event_key), True
