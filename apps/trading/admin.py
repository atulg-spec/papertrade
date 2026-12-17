from django.contrib import admin
from .models import PriceSnapshot, Trade, TradeExecution


@admin.register(PriceSnapshot)
class PriceSnapshotAdmin(admin.ModelAdmin):
    list_display = ("symbol", "exchange", "price", "source", "recorded_at")


@admin.register(Trade)
class TradeAdmin(admin.ModelAdmin):
    list_display = ("trade_id", "strategy_id_snapshot", "symbol", "direction", "status", "net_pnl", "entry_timestamp")
    list_filter = ("status", "direction", "exchange")


@admin.register(TradeExecution)
class TradeExecutionAdmin(admin.ModelAdmin):
    list_display = ("execution_id", "trade", "execution_type", "action", "quantity", "execution_price", "net_pnl")
