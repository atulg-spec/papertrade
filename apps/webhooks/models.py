from django.db import models
from django.utils import timezone


class TradingSignal(models.Model):
    """Independent record of every TradingView webhook signal with full parameter capture."""

    STATUS_CHOICES = [
        ("PROCESSED", "Processed"),
        ("DUPLICATE", "Duplicate"),
        ("REQUIRES_REVIEW", "Requires Review"),
        ("INVALID", "Invalid"),
        ("REJECTED", "Rejected"),
        ("UNMATCHED", "Unmatched"),
        ("FAILED", "Failed"),
    ]

    portfolio = models.ForeignKey(
        "accounts.Portfolio",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="signals",
    )
    strategy = models.ForeignKey(
        "strategies.Strategy",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signals",
    )

    # A. Instrument Information
    symbol = models.CharField(max_length=32, blank=True, db_index=True)
    ticker = models.CharField(max_length=32, blank=True)
    exchange = models.CharField(max_length=32, blank=True)
    market = models.CharField(max_length=64, blank=True)
    asset_class = models.CharField(max_length=32, blank=True)
    currency = models.CharField(max_length=16, blank=True)
    base_currency = models.CharField(max_length=16, blank=True)
    quote_currency = models.CharField(max_length=16, blank=True)
    trading_pair = models.CharField(max_length=64, blank=True)
    contract_type = models.CharField(max_length=32, blank=True)
    instrument_id = models.CharField(max_length=64, blank=True)

    # B. Signal Information
    action = models.CharField(max_length=24, blank=True, db_index=True)
    signal_type = models.CharField(max_length=32, blank=True)
    signal_id = models.CharField(max_length=128, blank=True, db_index=True)
    alert_id = models.CharField(max_length=128, blank=True)
    idempotency_key = models.CharField(max_length=128, blank=True, db_index=True)
    strategy_id_raw = models.CharField(max_length=128, blank=True)
    strategy_name = models.CharField(max_length=150, blank=True)
    indicator_name = models.CharField(max_length=150, blank=True)
    indicator_version = models.CharField(max_length=32, blank=True)
    strategy_version = models.CharField(max_length=32, blank=True)
    timeframe = models.CharField(max_length=16, blank=True)
    interval = models.CharField(max_length=16, blank=True)
    chart_timeframe = models.CharField(max_length=16, blank=True)
    comment = models.TextField(blank=True)
    signal_description = models.TextField(blank=True)

    tradingview_timestamp = models.DateTimeField(null=True, blank=True)
    bar_timestamp = models.DateTimeField(null=True, blank=True)
    received_timestamp = models.DateTimeField(default=timezone.now, db_index=True)

    # C. Price Information (kept strictly distinct)
    signal_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    current_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    close_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    open_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    high_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    low_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    entry_price_payload = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    exit_price_payload = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    order_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    execution_price_payload = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    bid_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    ask_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    previous_close = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    average_position_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    stop_loss_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    take_profit_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    trailing_stop_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)

    # Selected execution price & policy audit
    selected_execution_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    price_source_field = models.CharField(max_length=64, blank=True)
    execution_policy_used = models.CharField(max_length=32, blank=True)
    price_data = models.JSONField(default=dict)

    # D. Position Information
    signal_quantity = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    contracts = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    market_position = models.CharField(max_length=24, blank=True)
    previous_market_position = models.CharField(max_length=24, blank=True)
    position_size = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    previous_position_size = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    current_position_size = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    position_direction = models.CharField(max_length=16, blank=True)
    position_average_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    position_value_payload = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    leverage = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    margin_payload = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)

    # E. Order Information
    order_id = models.CharField(max_length=128, blank=True)
    order_name = models.CharField(max_length=128, blank=True)
    order_comment = models.TextField(blank=True)
    order_action = models.CharField(max_length=24, blank=True)
    order_type = models.CharField(max_length=32, blank=True)
    order_contracts = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    order_status = models.CharField(max_length=32, blank=True)
    order_fill_info = models.JSONField(default=dict)

    # F. Flexible JSON Metadata (Indicator Values, Risk Params, Unknown Custom Params)
    indicator_values = models.JSONField(default=dict)
    risk_parameters = models.JSONField(default=dict)
    custom_parameters = models.JSONField(default=dict)

    # Processing & Linkage
    processing_status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default="INVALID", db_index=True
    )
    linked_trade = models.ForeignKey(
        "trading.Trade",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signals",
    )
    error_message = models.TextField(blank=True)
    raw_payload = models.JSONField(default=dict)
    processing_steps = models.JSONField(default=list)

    class Meta:
        db_table = "webhooks_trading_signal"
        ordering = ["-received_timestamp", "-id"]
        indexes = [
            models.Index(fields=["portfolio", "signal_id"]),
            models.Index(fields=["portfolio", "processing_status"]),
            models.Index(fields=["symbol", "action"]),
        ]

    def __str__(self) -> str:
        sid = self.signal_id or f"SIG-{self.id}"
        return f"{sid} ({self.action} {self.symbol} - {self.processing_status})"

    def add_step(self, stage: str, status: str, detail: str) -> None:
        steps = list(self.processing_steps or [])
        steps.append(
            {
                "stage": stage,
                "status": status,
                "detail": detail,
                "timestamp": timezone.now().isoformat(),
            }
        )
        self.processing_steps = steps


class WebhookLog(models.Model):
    """Low-level HTTP webhook audit log capturing every incoming request safely."""

    portfolio = models.ForeignKey(
        "accounts.Portfolio",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="webhook_logs",
    )
    signal = models.ForeignKey(
        TradingSignal,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="webhook_logs",
    )
    request_method = models.CharField(max_length=16, default="POST")
    source_ip = models.GenericIPAddressField(null=True, blank=True)
    headers_summary = models.JSONField(default=dict)
    raw_body = models.TextField(blank=True)
    parsed_payload = models.JSONField(null=True, blank=True)
    http_status = models.PositiveIntegerField(default=200)
    auth_valid = models.BooleanField(default=False)
    processing_time_ms = models.FloatField(default=0.0)
    response_payload = models.JSONField(default=dict)
    error_message = models.TextField(blank=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "webhooks_log"
        ordering = ["-received_at", "-id"]
        indexes = [
            models.Index(fields=["portfolio", "-received_at"]),
            models.Index(fields=["http_status"]),
        ]

    def __str__(self) -> str:
        return f"WebhookLog #{self.id} HTTP {self.http_status} @ {self.received_at}"
