"""Read-only, explicit scope. lab_id=None selects platform announcements only."""
from django.core.paginator import Paginator
from django.db.models import Max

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
    fields = _MANAGEMENT if manage else _SUMMARY
    rows = _visible(ctx, lab_id, manage=manage).values(*fields)
    page = Paginator(rows, 20).get_page(number)
    # Evaluate while the protected page still holds the read session.
    page.object_list = list(page.object_list)
    return page


def list_announcements(*, ctx: RequestContext, lab_id):
    return list(_visible(ctx, lab_id, manage=False).values(*_SUMMARY))


def recent_announcements(*, ctx: RequestContext, lab_id):
    return list(_visible(ctx, lab_id, manage=False).values(*_SUMMARY)[:3])


def get_announcement(*, ctx: RequestContext, lab_id, announcement_id):
    return _detail(_visible(ctx, lab_id, manage=False), announcement_id)


def list_manageable_announcements(*, ctx: RequestContext, lab_id):
    return list(_visible(ctx, lab_id, manage=True).values(*_MANAGEMENT))


def get_manageable_announcement(*, ctx: RequestContext, lab_id, announcement_id):
    return _detail(_visible(ctx, lab_id, manage=True), announcement_id, _MANAGEMENT)
