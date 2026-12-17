from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import Portfolio, TradingConfiguration, User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        ("Preferences", {"fields": ("display_timezone", "default_currency")}),
    )


@admin.register(Portfolio)
class PortfolioAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "currency", "initial_capital", "available_balance", "realized_pnl", "is_active")


@admin.register(TradingConfiguration)
class TradingConfigurationAdmin(admin.ModelAdmin):
    list_display = ("portfolio", "require_webhook_secret", "default_position_sizing", "max_open_positions", "updated_at")
    exclude = ("webhook_secret",)
