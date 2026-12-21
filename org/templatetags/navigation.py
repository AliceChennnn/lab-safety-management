"""Render navigation for protected pages only. Links grant no authority."""

from django import template
from django.urls import reverse

from org.selectors import list_my_labs, selected_lab

register = template.Library()


@register.simple_tag(takes_context=True)
def workspace_navigation(context):
    request = context.get("request")
    match = getattr(request, "resolver_match", None)
    route = match.view_name if match else ""
    path_lab = match.kwargs.get("lab_id") if match else None
    platform = context.get("platform", False)
    user = getattr(request, "user", None)
    labs = []
    current = None
    if user and user.is_authenticated and user.is_active:
        platform = user.account_type == "ADMIN"
        if user.account_type == "BUSINESS":
            labs = context.get("home_labs") if route == "accounts:home" else None
            if labs is None:
                labs = list(list_my_labs(user_id=user.pk))
            # Path scope always wins. Ignore duplicate or non-canonical query IDs.
            selected = [str(path_lab)] if path_lab is not None else request.GET.getlist("lab_id")
            current = selected_lab(labs, selected)

    lab_id = current["lab_id"] if current else None
    groups = []

    def group(key, label, entries, *, local=False, global_entries=()):
        links = []
        scoped_entries = [(entry, False) for entry in global_entries]
        if not local or current:
            scoped_entries.extend((entry, local) for entry in entries)
        for (name, text, *aliases), lab_scoped in scoped_entries:
            url = reverse(name, args=[lab_id] if lab_scoped else [])
            if current and not lab_scoped:
                url += f"?lab_id={lab_id}"
            active = route in (name, *aliases)
            # Only announcements reuse the same view names for both scopes.
            if name.startswith("announcements:") and lab_scoped != (path_lab is not None):
                active = False
            links.append({
                "label": text, "url": url, "active": active,
                "badge": name in ("org:creation_review_list", "org:join_review_list"),
            })
        groups.append({"key": key, "label": label, "links": links,
                       "active": any(link["active"] for link in links)})

    if platform:
        group("platform", "平台治理", [
            ("accounts:home", "工作台"),
            ("org:governance_labs", "实验室治理", "org:leaders"),
            ("org:creation_review_list", "实验室创建审批", "org:creation_review_detail"),
            ("accounts:platform_accounts", "账号管理"),
            ("audit:platform_list", "审计查询"),
        ])
    else:
        group("labs", "实验室", [
            ("accounts:home", "工作台"),
            ("org:my_labs", "我的实验室"),
            ("org:lab_discovery", "实验室发现", "org:lab_overview", "org:join_request_create"),
            ("org:my_creation_requests", "我的创建申请", "org:my_creation_request_detail",
             "org:creation_request_create"),
            ("org:my_join_requests", "我的加入申请", "org:my_join_request_detail"),
        ])
        group("equipment", "设备与预约", [
            ("equipment:equipment_list", "设备列表", "equipment:equipment_detail",
             "equipment:equipment_edit", "equipment:equipment_create", "fault:device_status"),
            ("equipment:category_list", "设备类别与设备", "equipment:category_detail",
             "equipment:category_create", "equipment:category_edit"),
            ("qualification:mine", "我的资格", "qualification:my_detail", "qualification:request_create"),
            ("reservation:mine", "我的预约", "reservation:my_detail", "reservation:availability",
             "reservation:week", "reservation:create", "usage:start"),
            ("usage:mine", "本实验室使用记录", "usage:my_detail", "usage:finish"),
        ], local=True, global_entries=[("usage:current", "我的当前使用")])
        if current:
            group("local", "实验室事务", [
                ("org:lab_home", "实验室首页"),
                ("org:members", "成员关系"),
                ("announcements:list", "实验室公告", "announcements:detail"),
                ("leave:mine", "我的请假", "leave:new", "leave:detail"),
                ("fault:report", "快速故障报告"),
                ("fault:my_reports", "我的故障报告", "fault:detail"),
            ], local=True)
            if current["role"] == "LEADER":
                group("manage", "实验室管理", [
                    ("org:join_review_list", "加入审批", "org:join_review_detail"),
                    ("qualification:leader_list", "资格管理", "qualification:leader_detail",
                     "qualification:grant", "qualification:regrant", "qualification:revoke"),
                    ("qualification:request_list", "资格审批", "qualification:request_detail"),
                    ("equipment:request_list", "设备策略审批", "equipment:request_detail", "equipment:policy_create"),
                    ("reservation:manage_list", "预约管理", "reservation:manage_detail"),
                    ("usage:manage_list", "本实验室实际占用", "usage:manage_detail", "usage:manage_finish"),
                    ("fault:lab_history", "故障历史", "fault:handle"),
                    ("leave:reviews", "请假审批", "leave:review_detail"),
                    ("announcements:manage", "实验室公告管理", "announcements:manage_detail"),
                    ("audit:lab_list", "审计查询"),
                ], local=True)
        group("history", "个人历史", [
            ("org:membership_history", "我的历史成员关系"),
            ("leave:history", "我的请假历史", "leave:history_detail"),
            ("qualification:my_history", "资格历史"),
            ("reservation:my_history", "预约历史"),
            ("usage:my_history", "使用历史"),
        ])
    messages = [
        ("notice:inbox", "我的通知", "notice:notification_detail"),
        ("announcements:list", "平台公告", "announcements:detail"),
    ]
    if platform:
        messages.append(("announcements:manage", "平台公告管理", "announcements:manage_detail"))
    group("messages", "消息与公告", messages)
    if not any(item["active"] for item in groups):
        groups[0]["default_open"] = True
    return {"groups": groups, "labs": labs, "current": current}
