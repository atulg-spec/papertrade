import secrets
from decimal import Decimal
from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


def generate_webhook_secret() -> str:
    """Generate a cryptographically random URL-safe webhook secret token."""
    return secrets.token_urlsafe(32)


def default_entry_priority() -> list[str]:
    return ["strategy_order_price", "execution_price", "entry_price", "order_price", "price"]


def default_exit_priority() -> list[str]:
    return ["strategy_order_price", "execution_price", "exit_price", "order_price", "price"]


def default_permitted_price_sources() -> list[str]:
    return [
        "strategy_order_price",
        "execution_price",
        "entry_price",
        "exit_price",
        "order_price",
        "price",
    ]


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
    """Portfolio-level paper trading, risk limits, execution policy, and TradingView data settings."""

    POSITION_SIZING_CHOICES = [
        ("FIXED_QUANTITY", "Fixed Quantity"),
        ("FIXED_CAPITAL", "Fixed Capital Allocation"),
        ("PERCENT_CAPITAL", "Percentage of Equity"),
    ]
    EXECUTION_POLICY_CHOICES = [
        ("STRATEGY_FILL_PRICE", "Strategy Fill Price (strategy.order.price / order_price)"),
        ("EXPLICIT_EXECUTION_PRICE", "Explicit Execution Price (execution_price / entry_price / exit_price)"),
        ("CANDLE_CLOSE", "Candle Close Simulation (close / close_price)"),
        ("CUSTOM_PRIORITY", "Custom Priority Order"),
    ]
    QUANTITY_SOURCE_CHOICES = [
        ("PAYLOAD_THEN_STRATEGY", "TradingView Payload, else Strategy Sizing Rule"),
        ("PAYLOAD_ONLY", "TradingView Payload Required (no strategy sizing fallback)"),
        ("STRATEGY_ONLY", "Always Use Strategy Sizing Rule"),
    ]
    TIMESTAMP_SOURCE_CHOICES = [
        ("TV_SIGNAL_THEN_BAR", "TradingView Signal Timestamp, else Bar Timestamp (fallback receipt)"),
        ("TV_REQUIRED", "Require TradingView Event Timestamp"),
        ("SERVER_RECEIPT", "Server Receipt Timestamp"),
    ]
    MISSING_PRICE_BEHAVIOR_CHOICES = [
        ("FLAG_FOR_REVIEW", "Flag Signal as Requires Review"),
        ("REJECT", "Reject Signal Immediately"),
    ]

    portfolio = models.OneToOneField(
        Portfolio, on_delete=models.CASCADE, related_name="configuration"
    )
    webhook_secret = models.CharField(
        max_length=128, default=generate_webhook_secret, unique=True
    )
    require_webhook_secret = models.BooleanField(default=True)
    auto_create_strategy = models.BooleanField(default=False)
    allow_fallback_price = models.BooleanField(
        default=False,
        help_text="Deprecated: TradingView payloads must supply execution prices directly.",
    )
    auto_trigger_sl_tp = models.BooleanField(default=True)

    # TradingView Data & Execution Policies
    entry_price_policy = models.CharField(
        max_length=32, choices=EXECUTION_POLICY_CHOICES, default="CUSTOM_PRIORITY"
    )
    exit_price_policy = models.CharField(
        max_length=32, choices=EXECUTION_POLICY_CHOICES, default="CUSTOM_PRIORITY"
    )
    entry_price_priority = models.JSONField(default=default_entry_priority)
    exit_price_priority = models.JSONField(default=default_exit_priority)
    permitted_price_sources = models.JSONField(default=default_permitted_price_sources)
    allow_candle_close_execution = models.BooleanField(
        default=False,
        help_text="Allow candle close price to simulate execution when policy permits.",
    )
    quantity_source = models.CharField(
        max_length=32, choices=QUANTITY_SOURCE_CHOICES, default="PAYLOAD_THEN_STRATEGY"
    )
    timestamp_source = models.CharField(
        max_length=32, choices=TIMESTAMP_SOURCE_CHOICES, default="TV_SIGNAL_THEN_BAR"
    )
    custom_field_mapping = models.JSONField(
        default=dict,
        blank=True,
        help_text="Optional JSON map of custom incoming keys to canonical TradingView fields.",
    )
    missing_price_behavior = models.CharField(
        max_length=24, choices=MISSING_PRICE_BEHAVIOR_CHOICES, default="FLAG_FOR_REVIEW"
    )
    stale_price_minutes = models.PositiveIntegerField(
        default=60,
        help_text="Mark latest webhook price as stale after this many minutes without an update.",
    )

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
