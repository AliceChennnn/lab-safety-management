from django.urls import path

from . import views

app_name = "leave"
lab = "labs/<int:lab_id>/leave/"
item = lab + "<int:leave_id>/"
review = lab + "review/"
urlpatterns = [
    path("me/leave/", views.history, name="history"),
    path("me/leave/<int:leave_id>/", views.history_detail, name="history_detail"),
    path(lab, views.current, name="mine"),
    path(lab + "new/", views.new, name="new"),
    path(item, views.detail, name="detail"),
    path(item + "withdraw/", views.withdraw, name="withdraw"),
    path(item + "cancel/", views.cancel, name="cancel"),
    path(item + "early/", views.early, name="early"),
    path(review, views.current, {"review": True}, name="reviews"),
    path(review + "<int:leave_id>/", views.detail, {"review": True}, name="review_detail"),
    path(review + "<int:leave_id>/approve/", views.approve, name="approve"),
    path(review + "<int:leave_id>/reject/", views.reject, name="reject"),
]
