from django.contrib import admin
from .models import TradingSignal, WebhookLog


@admin.register(TradingSignal)
class TradingSignalAdmin(admin.ModelAdmin):
    list_display = ("signal_id", "strategy_id_raw", "symbol", "action", "processing_status", "received_timestamp")
    list_filter = ("processing_status", "action")


@admin.register(WebhookLog)
class WebhookLogAdmin(admin.ModelAdmin):
    list_display = ("id", "request_method", "http_status", "auth_valid", "received_at")
    list_filter = ("http_status", "auth_valid")
