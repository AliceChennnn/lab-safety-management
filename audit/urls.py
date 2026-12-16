from django.urls import path

from . import views

app_name = "audit"

urlpatterns = [
    path("platform/audit/", views.platform_audit_logs, name="platform_list"),
    path("labs/<int:lab_id>/audit/", views.lab_audit_logs, name="lab_list"),
]
