from django.urls import include, path

urlpatterns = [
    path("", include("accounts.urls")),
    path("", include("org.urls")),
    path("me/notifications/", include("notice.urls")),
]
