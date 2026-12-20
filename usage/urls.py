from django.urls import path

from . import views

app_name = "usage"
lab = "labs/<int:lab_id>/"
mine = lab + "my-usages/"
managed = lab + "usages/"
object_id = "<int:usage_id>/"

urlpatterns = [
    path("me/usages/current/", views.current, name="current"),
    path(lab + "my-reservations/<int:reservation_id>/start/", views.start, name="start"),
    path(mine, views.mine, name="mine"),
    path(mine + object_id, views.my_detail, name="my_detail"),
    path(mine + object_id + "finish/", views.finish, name="finish"),
    path(managed, views.manage_list, name="manage_list"),
    path(managed + object_id, views.manage_detail, name="manage_detail"),
    path(managed + object_id + "finish/", views.manage_finish, name="manage_finish"),
    path("me/history/usages/", views.my_history, name="my_history"),
]
