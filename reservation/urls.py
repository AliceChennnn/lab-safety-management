from django.urls import path

from . import views

app_name = "reservation"
lab = "labs/<int:lab_id>/"
equipment = lab + "equipment/<int:equipment_id>/"
mine = lab + "my-reservations/"
managed = lab + "reservations/"
object_id = "<int:reservation_id>/"

urlpatterns = [
    path(equipment + "availability/", views.availability, name="availability"),
    path(equipment + "week/", views.week, name="week"),
    path(equipment + "reservations/new/", views.create, name="create"),
    path(mine, views.mine, name="mine"),
    path(mine + object_id, views.my_detail, name="my_detail"),
    path(mine + object_id + "cancel/", views.cancel, name="cancel"),
    path(managed, views.manage_list, name="manage_list"),
    path(managed + object_id, views.manage_detail, name="manage_detail"),
    path(managed + object_id + "approve/", views.approve, name="approve"),
    path(managed + object_id + "reject/", views.reject, name="reject"),
    path(managed + object_id + "cancel/", views.manage_cancel, name="manage_cancel"),
    path("me/history/reservations/", views.my_history, name="my_history"),
]
