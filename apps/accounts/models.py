import secrets
from decimal import Decimal
from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


def generate_webhook_secret() -> str:
    """Generate a cryptographically random URL-safe webhook secret token."""
    return secrets.token_urlsafe(32)


class User(AbstractUser):
    """Custom platform user with display timezone and currency preferences."""

    display_timezone = models.CharField(max_length=64, default="UTC")
    default_currency = models.CharField(max_length=16, default="USDT")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "accounts_user"

    def get_active_portfolio(self):
        """Return the user's active portfolio, creating a default one if none exists."""
        portfolio = self.portfolios.filter(is_active=True).first()
        if portfolio is None:
            portfolio = self.portfolios.first()
        if portfolio is None:
            portfolio = Portfolio.objects.create(
                user=self,
                name="Primary Paper Portfolio",
                initial_capital=Decimal("100000.00000000"),
                available_balance=Decimal("100000.00000000"),
                is_active=True,
            )
            TradingConfiguration.objects.create(portfolio=portfolio)
        elif not hasattr(portfolio, "configuration"):
            TradingConfiguration.objects.create(portfolio=portfolio)
        return portfolio


class Portfolio(models.Model):
    """Virtual paper-trading portfolio holding virtual capital and realized P&L."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="portfolios")
    name = models.CharField(max_length=120, default="Primary Paper Portfolio")
    currency = models.CharField(max_length=16, default="USDT")
    initial_capital = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        default=Decimal("100000.00000000"),
        validators=[MinValueValidator(Decimal("0.00000001"))],
    )
    available_balance = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        default=Decimal("100000.00000000"),
    )
    realized_pnl = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        default=Decimal("0.00000000"),
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_portfolio"
        ordering = ["-is_active", "id"]
        indexes = [
            models.Index(fields=["user", "is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.user.username})"


class TradingConfiguration(models.Model):
    """Portfolio-level paper trading, risk limits, and webhook security settings."""

    POSITION_SIZING_CHOICES = [
        ("FIXED_QUANTITY", "Fixed Quantity"),
        ("FIXED_CAPITAL", "Fixed Capital Allocation"),
        ("PERCENT_CAPITAL", "Percentage of Equity"),
    ]

    portfolio = models.OneToOneField(
        Portfolio, on_delete=models.CASCADE, related_name="configuration"
    )
    webhook_secret = models.CharField(
        max_length=128, default=generate_webhook_secret, unique=True
    )
    require_webhook_secret = models.BooleanField(default=True)
    auto_create_strategy = models.BooleanField(default=False)
    allow_fallback_price = models.BooleanField(default=True)
    auto_trigger_sl_tp = models.BooleanField(default=True)

    default_position_sizing = models.CharField(
        max_length=24, choices=POSITION_SIZING_CHOICES, default="FIXED_CAPITAL"
    )
    default_capital_allocation = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("1000.00000000")
    )
    default_trade_quantity = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.01000000")
    )
    default_commission_pct = models.DecimalField(
        max_digits=8, decimal_places=4, default=Decimal("0.1000")
    )
    default_slippage_pct = models.DecimalField(
        max_digits=8, decimal_places=4, default=Decimal("0.0500")
    )
    default_stop_loss_pct = models.DecimalField(
        max_digits=8, decimal_places=4, null=True, blank=True, default=Decimal("2.0000")
    )
    default_take_profit_pct = models.DecimalField(
        max_digits=8, decimal_places=4, null=True, blank=True, default=Decimal("4.0000")
    )

    # Risk limits enforced by the paper trading engine
    max_risk_per_trade_pct = models.DecimalField(
        max_digits=8, decimal_places=4, default=Decimal("5.0000")
    )
    max_daily_loss_pct = models.DecimalField(
        max_digits=8, decimal_places=4, default=Decimal("10.0000")
    )
    max_open_positions = models.PositiveIntegerField(default=10)
    max_daily_trades = models.PositiveIntegerField(default=50)
    short_margin_pct = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        default=Decimal("100.0000"),
        validators=[MinValueValidator(Decimal("1.0000"))],
        help_text="Collateral margin % reserved on SHORT positions (e.g. 100 = 1x notional).",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_trading_configuration"

    def __str__(self) -> str:
        return f"Config for {self.portfolio.name}"

    def masked_secret(self) -> str:
        """Return a masked representation of the webhook secret for safe UI display."""
        if not self.webhook_secret:
            return ""
        if len(self.webhook_secret) <= 8:
            return "•" * len(self.webhook_secret)
        return f"{self.webhook_secret[:4]}{'•' * 16}{self.webhook_secret[-4:]}"
