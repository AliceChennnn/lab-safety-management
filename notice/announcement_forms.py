"""Manual announcements only. Scope, author and status belong to the workflow."""
from django import forms

from equipment.forms import RequiredText, StrictForm

from .models import Announcement


class _AnnouncementContent(RequiredText):
    def to_python(self, value):
        text = super().to_python(value)
        return text.replace("\r\n", "\n").replace("\r", "\n")


class _ManualForm(StrictForm):
    def clean(self):
        cleaned = super().clean()
        if self.files or (hasattr(self.data, "getlist") and any(
            len(self.data.getlist(key)) != 1 for key in self.data
        )):
            raise forms.ValidationError("请勿上传文件或重复提交字段。")
        return cleaned


class PublishAnnouncementForm(_ManualForm):
    title = RequiredText(
        label="标题", strip=False, max_length=Announcement._meta.get_field("title").max_length,
    )
    content = _AnnouncementContent(
        label="正文", strip=False, max_length=Announcement._meta.get_field("content").max_length,
        widget=forms.Textarea(attrs={"rows": 8}), help_text="仅支持纯文本，最多 4000 字。",
    )


class EditAnnouncementForm(PublishAnnouncementForm):
    expected_revision_no = forms.RegexField(
        regex=r"\A[1-9][0-9]{0,9}\Z", strip=False, widget=forms.HiddenInput,
    )

    def __init__(self, *args, announcement, **kwargs):
        self.current_revision = announcement["revision_no"]
        super().__init__(*args, initial={
            "title": announcement["title"], "content": announcement["content"],
            "expected_revision_no": self.current_revision,
        }, **kwargs)

    def clean_expected_revision_no(self):
        # Early feedback only. The service checks again under the parent lock.
        version = int(self.cleaned_data["expected_revision_no"])
        if version > 2**32 - 1:
            raise forms.ValidationError("公告版本号超出范围。")
        if version != self.current_revision:
            raise forms.ValidationError("公告已有新版本，请刷新后核对内容。", code="stale")
        return version


class WithdrawAnnouncementForm(_ManualForm):
    confirm = forms.BooleanField(label="确认撤回这条公告。撤回后无法恢复发布。")

    def clean_confirm(self):
        if self.data.get(self.add_prefix("confirm")) != "on":
            raise forms.ValidationError("请勾选确认撤回。")
        return True
