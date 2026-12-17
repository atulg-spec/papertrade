import uuid
from decimal import Decimal
from django.db import models
from django.utils import timezone


def generate_trade_id() -> str:
    """Generate a unique readable trade identifier."""
    stamp = timezone.now().strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"TRD-{stamp}-{suffix}"


def generate_execution_id() -> str:
    """Generate a unique readable execution identifier."""
    stamp = timezone.now().strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"EXE-{stamp}-{suffix}"


class PriceSnapshot(models.Model):
    """Latest TradingView webhook price snapshot for a (symbol, exchange)."""

    SOURCE_CHOICES = [
        ("WEBHOOK", "TradingView Webhook"),
    ]

    symbol = models.CharField(max_length=32, db_index=True)
    exchange = models.CharField(max_length=32, default="BINANCE", db_index=True)
    symbol_ref = models.ForeignKey(
        "strategies.Symbol",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="price_snapshots",
    )
    signal = models.ForeignKey(
        "webhooks.TradingSignal",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="price_snapshots",
    )
    price = models.DecimalField(max_digits=20, decimal_places=8)
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default="WEBHOOK")
    source_field = models.CharField(max_length=64, blank=True)
    tradingview_timestamp = models.DateTimeField(null=True, blank=True)
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "trading_price_snapshot"
        ordering = ["-recorded_at"]
        indexes = [
            models.Index(fields=["symbol", "exchange", "-recorded_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.exchange}:{self.symbol} @ {self.price}"


class Trade(models.Model):
    """Complete paper-trade lifecycle record covering entry, partial/full exits, and P&L."""

    DIRECTION_CHOICES = [
        ("LONG", "Long"),
        ("SHORT", "Short"),
    ]
    STATUS_CHOICES = [
        ("OPEN", "Open"),
        ("PARTIALLY_CLOSED", "Partially Closed"),
        ("CLOSED", "Closed"),
        ("CANCELLED", "Cancelled"),
        ("REJECTED", "Rejected"),
    ]
    EXIT_REASON_CHOICES = [
        ("SIGNAL", "Webhook Signal"),
        ("STOP_LOSS", "Stop Loss Triggered"),
        ("TAKE_PROFIT", "Take Profit Triggered"),
        ("MANUAL", "Manual Close"),
        ("REVERSAL", "Opposite Signal Reversal"),
    ]

    # Identification
    trade_id = models.CharField(max_length=32, unique=True, default=generate_trade_id)
    portfolio = models.ForeignKey(
        "accounts.Portfolio", on_delete=models.CASCADE, related_name="trades"
    )
    strategy = models.ForeignKey(
        "strategies.Strategy",
        on_delete=models.PROTECT,
        related_name="trades",
    )
    strategy_id_snapshot = models.CharField(max_length=64, db_index=True)
    strategy_name_snapshot = models.CharField(max_length=150)
    signal_id = models.CharField(max_length=128, blank=True, db_index=True)
    entry_signal = models.ForeignKey(
        "webhooks.TradingSignal",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="opened_trades",
    )
    symbol = models.CharField(max_length=32, db_index=True)
    exchange = models.CharField(max_length=32, default="BINANCE", db_index=True)
    asset_class = models.CharField(max_length=24, default="CRYPTO")
    timeframe = models.CharField(max_length=16, default="15m", db_index=True)
    direction = models.CharField(
        max_length=8, choices=DIRECTION_CHOICES, default="LONG", db_index=True
    )

    # Entry Information (with explicit price-source provenance)
    entry_price = models.DecimalField(max_digits=20, decimal_places=8)
    entry_quantity = models.DecimalField(max_digits=20, decimal_places=8)
    remaining_quantity = models.DecimalField(max_digits=20, decimal_places=8)
    entry_timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    entry_signal_type = models.CharField(max_length=16, default="BUY")
    entry_order_type = models.CharField(max_length=24, default="MARKET")
    entry_execution_price = models.DecimalField(max_digits=20, decimal_places=8)
    entry_price_source = models.CharField(max_length=64, blank=True)
    entry_execution_policy = models.CharField(max_length=32, blank=True)
    entry_signal_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    entry_candle_close_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    entry_strategy_fill_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    entry_fees = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    entry_slippage = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    initial_stop_loss = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    initial_take_profit = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    entry_comments = models.TextField(blank=True)

    # Exit Information (with explicit price-source provenance)
    exit_price = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    exit_quantity = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    exit_timestamp = models.DateTimeField(null=True, blank=True, db_index=True)
    exit_signal_type = models.CharField(max_length=16, blank=True)
    exit_order_type = models.CharField(max_length=24, blank=True)
    exit_execution_price = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    exit_price_source = models.CharField(max_length=64, blank=True)
    exit_execution_policy = models.CharField(max_length=32, blank=True)
    exit_signal_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    exit_candle_close_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    exit_strategy_fill_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    exit_fees = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    exit_slippage = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    exit_comments = models.TextField(blank=True)
    exit_reason = models.CharField(
        max_length=24, choices=EXIT_REASON_CHOICES, blank=True
    )

    # Financial Information
    invested_capital = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    position_value = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    margin_pct_used = models.DecimalField(
        max_digits=8, decimal_places=4, default=Decimal("100.0000")
    )
    gross_pnl = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    total_fees = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    total_slippage_cost = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    net_pnl = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    pnl_percentage = models.DecimalField(
        max_digits=12, decimal_places=4, default=Decimal("0.0000")
    )
    return_on_invested_capital = models.DecimalField(
        max_digits=12, decimal_places=4, default=Decimal("0.0000")
    )
    risk_reward_ratio = models.DecimalField(
        max_digits=10, decimal_places=4, null=True, blank=True
    )
    mfe = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    mae = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    highest_price_seen = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    lowest_price_seen = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )

    # Indicator & Custom Metadata from TradingView
    indicator_values = models.JSONField(default=dict)
    risk_parameters = models.JSONField(default=dict)
    custom_parameters = models.JSONField(default=dict)

    # Trade Status
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default="OPEN", db_index=True
    )

    # Additional Metadata
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    tradingview_alert_timestamp = models.DateTimeField(null=True, blank=True)
    server_received_timestamp = models.DateTimeField(default=timezone.now)
    processing_status = models.CharField(max_length=24, default="PROCESSED")
    raw_webhook_payload = models.JSONField(default=dict)

    class Meta:
        db_table = "trading_trade"
        ordering = ["-entry_timestamp", "-id"]
        indexes = [
            models.Index(fields=["portfolio", "status"]),
            models.Index(fields=["portfolio", "strategy", "symbol", "status"]),
            models.Index(fields=["portfolio", "exit_timestamp"]),
            models.Index(fields=["symbol", "exchange"]),
        ]

    def __str__(self) -> str:
        return f"{self.trade_id} ({self.direction} {self.symbol})"

    @property
    def holding_duration_seconds(self) -> int:
        end_time = self.exit_timestamp if self.status == "CLOSED" and self.exit_timestamp else timezone.now()
        delta = end_time - self.entry_timestamp
        return max(0, int(delta.total_seconds()))

    @property
    def holding_duration_display(self) -> str:
        secs = self.holding_duration_seconds
        days, rem = divmod(secs, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        if days > 0:
            return f"{days}d {hours}h {minutes}m"
        if hours > 0:
            return f"{hours}h {minutes}m"
        if minutes > 0:
            return f"{minutes}m {seconds}s"
        return f"{seconds}s"

    @property
    def remaining_invested_capital(self) -> Decimal:
        if self.entry_quantity <= 0 or self.remaining_quantity <= 0:
            return Decimal("0.00000000")
        ratio = self.remaining_quantity / self.entry_quantity
        return (self.invested_capital * ratio).quantize(Decimal("0.00000001"))

    def compute_unrealized_pnl(self, latest_price: Decimal | None) -> tuple[Decimal | None, Decimal | None]:
        """
        Return (unrealized_pnl, unrealized_pnl_pct) for remaining open quantity.
        Returns (None, None) when no valid TradingView webhook price exists.
        """
        if latest_price is None or self.remaining_quantity <= 0:
            return None, None
        if self.direction == "LONG":
            gross_unrealized = (latest_price - self.entry_execution_price) * self.remaining_quantity
        else:
            gross_unrealized = (self.entry_execution_price - latest_price) * self.remaining_quantity
        entry_fee_portion = (
            self.entry_fees * (self.remaining_quantity / self.entry_quantity)
            if self.entry_quantity > 0
            else Decimal("0")
        )
        net_unrealized = (gross_unrealized - entry_fee_portion).quantize(Decimal("0.00000001"))
        rem_capital = self.remaining_invested_capital
        pct = (
            ((net_unrealized / rem_capital) * Decimal("100")).quantize(Decimal("0.0001"))
            if rem_capital > 0
            else Decimal("0.0000")
        )
        return net_unrealized, pct

    def update_excursion(self, market_price: Decimal) -> None:
        """Update highest/lowest prices seen and MFE/MAE in currency terms."""
        if self.highest_price_seen is None or market_price > self.highest_price_seen:
            self.highest_price_seen = market_price
        if self.lowest_price_seen is None or market_price < self.lowest_price_seen:
            self.lowest_price_seen = market_price

        if self.direction == "LONG":
            favorable = (self.highest_price_seen - self.entry_execution_price) * self.entry_quantity
            adverse = (self.lowest_price_seen - self.entry_execution_price) * self.entry_quantity
        else:
            favorable = (self.entry_execution_price - self.lowest_price_seen) * self.entry_quantity
            adverse = (self.entry_execution_price - self.highest_price_seen) * self.entry_quantity

        self.mfe = max(Decimal("0"), favorable).quantize(Decimal("0.00000001"))
        self.mae = min(Decimal("0"), adverse).quantize(Decimal("0.00000001"))


class TradeExecution(models.Model):
    """Individual entry or partial/full exit execution linked to a parent Trade."""

    EXECUTION_TYPE_CHOICES = [
        ("ENTRY", "Entry"),
        ("PARTIAL_EXIT", "Partial Exit"),
        ("FULL_EXIT", "Full Exit"),
    ]

    execution_id = models.CharField(
        max_length=32, unique=True, default=generate_execution_id
    )
    trade = models.ForeignKey(
        Trade, on_delete=models.CASCADE, related_name="executions"
    )
    signal = models.ForeignKey(
        "webhooks.TradingSignal",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="executions",
    )
    execution_type = models.CharField(
        max_length=16, choices=EXECUTION_TYPE_CHOICES, default="ENTRY"
    )
    action = models.CharField(max_length=16)
    price = models.DecimalField(max_digits=20, decimal_places=8)
    execution_price = models.DecimalField(max_digits=20, decimal_places=8)
    price_source_field = models.CharField(max_length=64, blank=True)
    execution_policy = models.CharField(max_length=32, blank=True)
    signal_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    candle_close_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    strategy_fill_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    quantity = models.DecimalField(max_digits=20, decimal_places=8)
    fees = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    slippage_cost = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    gross_pnl = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    net_pnl = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    invested_capital_delta = models.DecimalField(
        max_digits=20, decimal_places=8, default=Decimal("0.00000000")
    )
    notes = models.TextField(blank=True)
    tradingview_timestamp = models.DateTimeField(null=True, blank=True)
    executed_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "trading_trade_execution"
        ordering = ["executed_at", "id"]

    def __str__(self) -> str:
        return f"{self.execution_id} ({self.execution_type} {self.quantity} @ {self.execution_price})"
