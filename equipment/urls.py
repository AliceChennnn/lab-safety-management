from django.urls import path

from . import views

app_name = "equipment"
urlpatterns = [
    path("categories/", views.category_list, name="category_list"),
    path("categories/new/", views.category_create, name="category_create"),
    path("categories/<int:category_id>/", views.category_detail, name="category_detail"),
    path("categories/<int:category_id>/edit/", views.category_edit, name="category_edit"),
    path("categories/<int:category_id>/equipment/new/", views.equipment_create, name="equipment_create"),
    path("devices/", views.equipment_list, name="equipment_list"),
    path("devices/<int:equipment_id>/", views.equipment_detail, name="equipment_detail"),
    path("devices/<int:equipment_id>/edit/", views.equipment_edit, name="equipment_edit"),
    path("devices/<int:equipment_id>/archive/", views.equipment_archive, name="equipment_archive"),
    path("policies/new/", views.policy_create, name="policy_create"),
    path("categories/<int:category_id>/policies/<slug:field>/", views.scoped_policy_create, name="category_policy"),
    path("devices/<int:equipment_id>/policies/<slug:field>/", views.scoped_policy_create, name="equipment_policy"),
    path("requests/", views.request_list, name="request_list"),
    path("requests/<int:request_id>/", views.request_detail, name="request_detail"),
    path("requests/<int:request_id>/approve/", views.request_approve, name="request_approve"),
    path("requests/<int:request_id>/reject/", views.request_reject, name="request_reject"),
]
