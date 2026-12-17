from django.contrib import admin
from .models import Exchange, Strategy, Symbol


@admin.register(Exchange)
class ExchangeAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "asset_class", "is_active")


@admin.register(Symbol)
class SymbolAdmin(admin.ModelAdmin):
    list_display = ("ticker", "exchange", "asset_class", "is_active")


@admin.register(Strategy)
class StrategyAdmin(admin.ModelAdmin):
    list_display = ("strategy_id", "name", "portfolio", "direction", "status", "default_timeframe")
    list_filter = ("status", "direction", "asset_class")
