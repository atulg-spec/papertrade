from decimal import Decimal
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


ASSET_CLASS_CHOICES = [
    ("CRYPTO", "Crypto"),
    ("EQUITIES", "Equities"),
    ("FOREX", "Forex"),
    ("FUTURES", "Futures"),
    ("INDICES", "Indices"),
    ("COMMODITIES", "Commodities"),
    ("OPTIONS", "Options"),
]


class Exchange(models.Model):
    """Normalized trading venue / exchange metadata."""

    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=100)
    asset_class = models.CharField(
        max_length=24, choices=ASSET_CLASS_CHOICES, default="CRYPTO"
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "strategies_exchange"
        ordering = ["code"]

    def __str__(self) -> str:
        return self.code


class Symbol(models.Model):
    """Normalized tradable symbol metadata."""

    ticker = models.CharField(max_length=32, db_index=True)
    exchange = models.ForeignKey(
        Exchange, on_delete=models.CASCADE, related_name="symbols"
    )
    asset_class = models.CharField(
        max_length=24, choices=ASSET_CLASS_CHOICES, default="CRYPTO"
    )
    base_asset = models.CharField(max_length=24, blank=True)
    quote_asset = models.CharField(max_length=24, blank=True, default="USDT")
    price_precision = models.PositiveSmallIntegerField(default=2)
    qty_precision = models.PositiveSmallIntegerField(default=6)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "strategies_symbol"
        ordering = ["ticker", "exchange__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["ticker", "exchange"], name="uniq_symbol_ticker_exchange"
            )
        ]

    def __str__(self) -> str:
        return f"{self.exchange.code}:{self.ticker}"


class Strategy(models.Model):
    """TradingView indicator/strategy configuration governing paper execution."""

    DIRECTION_CHOICES = [
        ("LONG", "Long Only"),
        ("SHORT", "Short Only"),
        ("BOTH", "Long & Short"),
    ]
    POSITION_SIZING_CHOICES = [
        ("FIXED_QUANTITY", "Fixed Quantity"),
        ("FIXED_CAPITAL", "Fixed Capital Allocation"),
        ("PERCENT_CAPITAL", "Percentage of Capital"),
    ]
    STATUS_CHOICES = [
        ("ACTIVE", "Active"),
        ("PAUSED", "Paused"),
        ("ARCHIVED", "Archived"),
    ]

    portfolio = models.ForeignKey(
        "accounts.Portfolio", on_delete=models.CASCADE, related_name="strategies"
    )
    strategy_id = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    indicator_name = models.CharField(max_length=150, blank=True)
    version = models.CharField(max_length=32, default="1.0.0")
    tradingview_script_name = models.CharField(max_length=150, blank=True)

    exchange = models.ForeignKey(
        Exchange,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="strategies",
    )
    exchange_code = models.CharField(max_length=32, default="BINANCE")
    asset_class = models.CharField(
        max_length=24, choices=ASSET_CLASS_CHOICES, default="CRYPTO"
    )
    supported_symbols = models.TextField(
        blank=True,
        help_text="Comma-separated list of symbols (leave blank to allow any symbol).",
    )
    default_timeframe = models.CharField(max_length=16, default="15m")
    direction = models.CharField(
        max_length=10, choices=DIRECTION_CHOICES, default="BOTH"
    )

    default_capital_allocation = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        default=Decimal("1000.00000000"),
        validators=[MinValueValidator(Decimal("0.00000000"))],
    )
    default_trade_quantity = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        default=Decimal("0.01000000"),
        validators=[MinValueValidator(Decimal("0.00000000"))],
    )
    position_sizing_method = models.CharField(
        max_length=24, choices=POSITION_SIZING_CHOICES, default="FIXED_CAPITAL"
    )

    stop_loss_pct = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.0000"))],
    )
    take_profit_pct = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.0000"))],
    )
    risk_reward_ratio = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )

    max_open_positions = models.PositiveIntegerField(default=5)
    max_daily_trades = models.PositiveIntegerField(default=20)
    commission_pct = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        default=Decimal("0.1000"),
        validators=[MinValueValidator(Decimal("0.0000"))],
    )
    slippage_pct = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        default=Decimal("0.0500"),
        validators=[MinValueValidator(Decimal("0.0000"))],
    )
    close_on_opposite_signal = models.BooleanField(
        default=False,
        help_text="If enabled, BUY closes an open SHORT and SHORT closes an open LONG before opening.",
    )
    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default="ACTIVE", db_index=True
    )

    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "strategies_strategy"
        ordering = ["-updated_at", "strategy_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["portfolio", "strategy_id"],
                name="uniq_strategy_per_portfolio",
            )
        ]
        indexes = [
            models.Index(fields=["portfolio", "status"]),
            models.Index(fields=["strategy_id"]),
        ]

    def __str__(self) -> str:
        return f"{self.strategy_id} — {self.name}"

    def supported_symbols_list(self) -> list[str]:
        if not self.supported_symbols:
            return []
        return [
            s.strip().upper()
            for s in self.supported_symbols.split(",")
            if s.strip()
        ]

    def supports_symbol(self, symbol: str) -> bool:
        allowed = self.supported_symbols_list()
        if not allowed:
            return True
        return symbol.upper() in allowed

    def supports_direction(self, direction: str) -> bool:
        if self.direction == "BOTH":
            return True
        return self.direction == direction.upper()
