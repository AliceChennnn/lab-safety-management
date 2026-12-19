from django.urls import path

from . import views

app_name = "fault"
faults = "labs/<int:lab_id>/faults/"
urlpatterns = [
    path(faults + "report/", views.report, name="report"),
    path(faults + "mine/", views.my_reports, name="my_reports"),
    path(faults + "history/", views.lab_history, name="lab_history"),
    path(faults + "<int:fault_id>/", views.detail, name="detail"),
    path(faults + "<int:fault_id>/handle/", views.handle, name="handle"),
    path(
        "labs/<int:lab_id>/equipment/<int:equipment_id>/fault-status/",
        views.device_status, name="device_status",
    ),
]
