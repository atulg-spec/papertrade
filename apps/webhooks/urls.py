from django.urls import path, re_path
from apps.webhooks import views

app_name = "webhooks"

urlpatterns = [
    re_path(r"^webhook/tradingview/?$", views.tradingview_webhook_view, name="tradingview_receiver"),
    path("signals/", views.signals_log_view, name="signals_log"),
    path("signals/<int:pk>/", views.signal_detail_view, name="signal_detail"),
    path("webhooks/config/", views.webhook_config_view, name="config"),
    path("webhooks/reveal-secret/", views.reveal_secret_view, name="reveal_secret"),
    path("webhooks/regenerate-secret/", views.regenerate_secret_view, name="regenerate_secret"),
    path("webhooks/manual-test/", views.manual_webhook_test_view, name="manual_test"),
]
