from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("apps.dashboard.urls")),
    path("", include("apps.accounts.urls")),
    path("", include("apps.strategies.urls")),
    path("", include("apps.trading.urls")),
    path("", include("apps.webhooks.urls")),
    path("", include("apps.analytics.urls")),
]
