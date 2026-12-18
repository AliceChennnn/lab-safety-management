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
    path("platform/accounts/", views.platform_accounts, name="platform_accounts"),
    path("platform/accounts/<int:user_id>/disable/", views.platform_account_disable, name="platform_account_disable"),
    path("platform/accounts/<int:user_id>/restore/", views.platform_account_restore, name="platform_account_restore"),
]
