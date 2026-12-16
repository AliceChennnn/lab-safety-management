from django.urls import path

from . import announcement_views as views

app_name = "announcements"
urlpatterns = []
for prefix in ("announcements/", "labs/<int:lab_id>/announcements/"):
    platform = prefix == "announcements/"
    urlpatterns += [
        path(prefix, views.listing, name="list"),
        path(prefix + "<int:announcement_id>/", views.detail, name="detail"),
        path(prefix + "manage/", views.listing, {"manage": True}, name="manage"),
        path(prefix + "manage/publish/", views.manual_action("publish", platform=platform), name="publish"),
        path(prefix + "manage/<int:announcement_id>/edit/",
             views.manual_action("edit", platform=platform), name="edit"),
        path(prefix + "manage/<int:announcement_id>/withdraw/",
             views.manual_action("withdraw", platform=platform), name="withdraw"),
        path(prefix + "manage/<int:announcement_id>/", views.detail, {"manage": True}, name="manage_detail"),
    ]
