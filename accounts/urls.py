from django.urls import path

from . import views
from .models import User

app_name = "accounts"
urlpatterns = [
    path("", views.home, name="home"),
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("platform/login/", views.login_view, {"expected_type": User.AccountType.ADMIN}, name="platform_login"),
    path("logout/", views.logout_view, name="logout"),
    path("password/change/", views.password_view, name="password_change"),
]
