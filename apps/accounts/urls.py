from django.urls import path
from apps.accounts import views

app_name = "accounts"

urlpatterns = [
    path("accounts/login/", views.login_view, name="login"),
    path("accounts/register/", views.register_view, name="register"),
    path("accounts/logout/", views.logout_view, name="logout"),
    path("settings/", views.settings_view, name="settings"),
    path("settings/reset-portfolio/", views.reset_portfolio_view, name="reset_portfolio"),
    path("settings/load-demo/", views.load_demo_data_view, name="load_demo"),
]
