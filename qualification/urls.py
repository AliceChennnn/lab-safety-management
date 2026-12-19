from django.urls import path

from . import views

app_name = "qualification"

urlpatterns = [
    # BR-ORG-10 account-wide own limited history (not lab-scoped).
    path("me/history/qualifications/", views.my_history, name="my_history"),

    # Current membership-scoped own qualifications.
    path("labs/<int:lab_id>/my-qualifications/", views.mine, name="mine"),
    path("labs/<int:lab_id>/my-qualifications/<int:qualification_id>/",
         views.my_detail, name="my_detail"),

    # First-acquisition requests: applicant submission and leader review.
    path("labs/<int:lab_id>/qualification-requests/new/",
         views.request_create, name="request_create"),
    path("labs/<int:lab_id>/qualification-requests/",
         views.request_list, name="request_list"),
    path("labs/<int:lab_id>/qualification-requests/<int:request_id>/",
         views.request_detail, name="request_detail"),
    path("labs/<int:lab_id>/qualification-requests/<int:request_id>/approve/",
         views.request_approve, name="request_approve"),
    path("labs/<int:lab_id>/qualification-requests/<int:request_id>/reject/",
         views.request_reject, name="request_reject"),

    # Leader qualification management: current list, history, revoke and regrant.
    path("labs/<int:lab_id>/qualifications/", views.leader_list, name="leader_list"),
    path("labs/<int:lab_id>/qualifications/<int:qualification_id>/",
         views.leader_detail, name="leader_detail"),
    path("labs/<int:lab_id>/qualifications/<int:qualification_id>/revoke/",
         views.revoke, name="revoke"),
    path("labs/<int:lab_id>/qualifications/<int:qualification_id>/regrant/",
         views.regrant, name="regrant"),

    # Leader direct first grant (sole-leader self-grant exception enforced in B11).
    path("labs/<int:lab_id>/qualifications/grant/", views.grant, name="grant"),
]
