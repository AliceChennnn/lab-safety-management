"""Strict manual form adapter for the audited workflow."""
from common.exceptions import InvalidInput, StateConflict
from workflows import announcements as workflow

from .announcement_forms import EditAnnouncementForm, PublishAnnouncementForm, WithdrawAnnouncementForm
from .announcement_queries import get_manageable_announcement
from .models import Announcement


def apply_manual_form(*, request_ctx, lab_id, operation, data, files, announcement_id=None):
    """The protected POST handler supplies operation and IDs from its route."""
    args = dict(request_ctx=request_ctx, lab_id=lab_id)
    if operation == "publish" and announcement_id is None:
        form = PublishAnnouncementForm(data, files)
        submit = workflow.publish_manual_announcement
    elif operation in ("edit", "withdraw") and announcement_id is not None:
        row = get_manageable_announcement(
            ctx=request_ctx, lab_id=lab_id, announcement_id=announcement_id,
        )
        if row["status"] != Announcement.Status.PUBLISHED:
            raise StateConflict()
        args["announcement_id"] = row["id"]
        if operation == "edit":
            form = EditAnnouncementForm(data, files, announcement=row)
            submit = workflow.edit_manual_announcement
        else:
            form = WithdrawAnnouncementForm(data, files)
            submit = workflow.withdraw_manual_announcement
    else:
        raise InvalidInput()
    if not form.is_valid():
        if form.has_error("expected_revision_no", "stale"):
            raise StateConflict("公告已有新版本，请刷新后核对内容。")
        raise InvalidInput()
    fields = {} if operation == "withdraw" else form.cleaned_data
    return submit(**args, **fields)
