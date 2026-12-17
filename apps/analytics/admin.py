from django.contrib import admin
from .models import DailyPerformance


@admin.register(DailyPerformance)
class DailyPerformanceAdmin(admin.ModelAdmin):
    list_display = ("date", "portfolio", "strategy", "trades_closed", "net_pnl", "ending_equity")
