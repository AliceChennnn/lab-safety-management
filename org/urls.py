from django.urls import path

from . import views

app_name = "org"
mine = "me/lab-creation-requests/"
reviews = "platform/lab-creation-requests/"
detail = reviews + "<int:request_id>/"
my_joins = "me/lab-join-requests/"
local_reviews = "labs/<int:lab_id>/join-requests/"
local_detail = local_reviews + "<int:request_id>/"
urlpatterns = [
    path(my_joins, views.my_join_requests, name="my_join_requests"),
    path(my_joins + "<int:request_id>/", views.my_join_request_detail, name="my_join_request_detail"),
    path("labs/<int:lab_id>/join/", views.join_request_create, name="join_request_create"),
    path(local_reviews, views.join_review_list, name="join_review_list"),
    path(local_detail, views.join_review_detail, name="join_review_detail"),
    path(local_detail + "approve/", views.join_review_approve, name="join_review_approve"),
    path(local_detail + "reject/", views.join_review_reject, name="join_review_reject"),
    path(mine, views.my_creation_requests, name="my_creation_requests"),
    path(mine + "new/", views.creation_request_create, name="creation_request_create"),
    path(mine + "<int:request_id>/", views.my_creation_request_detail, name="my_creation_request_detail"),
    path(reviews, views.creation_review_list, name="creation_review_list"),
    path(detail, views.creation_review_detail, name="creation_review_detail"),
    path(detail + "approve/", views.creation_review_approve, name="creation_review_approve"),
    path(detail + "reject/", views.creation_review_reject, name="creation_review_reject"),
    path("me/labs/", views.my_labs, name="my_labs"),
    path("labs/", views.lab_discovery, name="lab_discovery"),
    path("labs/<int:lab_id>/overview/", views.lab_overview, name="lab_overview"),
    path("labs/<int:lab_id>/", views.lab_home, name="lab_home"),
]
