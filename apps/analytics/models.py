from decimal import Decimal
from django.db import models


class DailyPerformance(models.Model):
    """Aggregated daily performance snapshot per portfolio (and optionally per strategy)."""

    portfolio = models.ForeignKey(
        "accounts.Portfolio", on_delete=models.CASCADE, related_name="daily_performance"
    )
    strategy = models.ForeignKey(
        "strategies.Strategy",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="daily_performance",
    )
    date = models.DateField(db_index=True)
    trades_opened = models.PositiveIntegerField(default=0)
    trades_closed = models.PositiveIntegerField(default=0)
    winning_trades = models.PositiveIntegerField(default=0)
    losing_trades = models.PositiveIntegerField(default=0)
    gross_pnl = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    total_fees = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    net_pnl = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    ending_equity = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    daily_return_pct = models.DecimalField(
        max_digits=10, decimal_places=4, default=Decimal("0.0000")
    )

    class Meta:
        db_table = "analytics_daily_performance"
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(
                fields=["portfolio", "strategy", "date"],
                name="uniq_daily_perf_portfolio_strategy_date",
            )
        ]

    def __str__(self) -> str:
        strat = self.strategy.strategy_id if self.strategy else "ALL"
        return f"{self.date} [{strat}] Net: {self.net_pnl}"
