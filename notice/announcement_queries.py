"""Read-only, explicit scope. lab_id=None selects platform announcements only."""
from django.core.paginator import Paginator
from django.db.models import Case, F, Max, TextField, When

from accounts.models import User
from accounts.permissions import require_authenticated
from common.context import RequestContext
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound
from org.permissions import require_lab_leader, require_lab_member

from .models import Announcement


def _visible(ctx, lab_id, *, manage):
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    user = require_authenticated(ctx)
    if lab_id is not None:
        if type(lab_id) is not int or not 0 < lab_id < 2**63:
            raise InvalidInput()
        permission = require_lab_leader if manage else require_lab_member
        permission(user.pk, lab_id)
    elif manage and user.account_type != User.AccountType.ADMIN:
        raise AccessDenied()
    rows = Announcement.objects.filter(lab_id=lab_id)
    if manage:
        rows = rows.filter(source=Announcement.Source.MANUAL).annotate(revision_no=Max("revisions__revision_no"))
    else:
        rows = rows.filter(status=Announcement.Status.PUBLISHED)
    return rows.order_by("-published_at", "-pk")


_SUMMARY = ("id", "lab_id", "source", "title", "published_at", "updated_at")


_MANAGEMENT = (*_SUMMARY, "status", "revision_no", "withdrawn_at")


def _detail(rows, announcement_id, fields=_SUMMARY):
    if type(announcement_id) is not int or not 0 < announcement_id < 2**63:
        raise InvalidInput()
    try:
        return rows.values(*fields, "content").get(pk=announcement_id)
    except Announcement.DoesNotExist:
        raise ResourceNotFound() from None


def announcement_page(*, ctx: RequestContext, lab_id, manage, number):
    rows = _visible(ctx, lab_id, manage=manage)
    rows = rows.values(*_MANAGEMENT) if manage else _public_summaries(rows)
    page = Paginator(rows, 20).get_page(number)
    # Evaluate while the protected page still holds the read session.
    page.object_list = list(page.object_list)
    return page


def list_announcements(*, ctx: RequestContext, lab_id):
    return list(_visible(ctx, lab_id, manage=False).values(*_SUMMARY))


def _public_summaries(rows):
    # The immutable system text identifies the device as it was named when published.
    return rows.values(*_SUMMARY, system_summary=Case(
        When(source=Announcement.Source.SYSTEM, then=F("content")), output_field=TextField(),
    ))


def recent_announcements(*, ctx: RequestContext, lab_id):
    return list(_public_summaries(_visible(ctx, lab_id, manage=False))[:3])


def get_announcement(*, ctx: RequestContext, lab_id, announcement_id):
    return _detail(_visible(ctx, lab_id, manage=False), announcement_id)


def list_manageable_announcements(*, ctx: RequestContext, lab_id):
    return list(_visible(ctx, lab_id, manage=True).values(*_MANAGEMENT))


def get_manageable_announcement(*, ctx: RequestContext, lab_id, announcement_id):
    return _detail(_visible(ctx, lab_id, manage=True), announcement_id, _MANAGEMENT)
