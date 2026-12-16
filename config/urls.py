from django.urls import include, path

urlpatterns = [
    path("", include("reservation.urls")),
    path("", include("usage.urls")),
    path("", include("fault.urls")),
    path("", include("notice.announcement_urls")),
    path("", include("leave.urls")),
    path("labs/<int:lab_id>/equipment/", include("equipment.urls")),
    path("", include("qualification.urls")),
    path("", include("accounts.urls")),
    path("", include("org.urls")),
    path("", include("audit.urls")),
    path("me/notifications/", include("notice.urls")),
]
