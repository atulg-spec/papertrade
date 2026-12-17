from django.db import models
from django.utils import timezone


class TradingSignal(models.Model):
    """Independent record of every parsed signal received, regardless of trade creation."""

    STATUS_CHOICES = [
        ("PROCESSED", "Processed"),
        ("DUPLICATE", "Duplicate"),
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
    signal_id = models.CharField(max_length=128, blank=True, db_index=True)
    idempotency_key = models.CharField(max_length=128, blank=True, db_index=True)
    strategy_id_raw = models.CharField(max_length=128, blank=True)
    symbol = models.CharField(max_length=32, blank=True, db_index=True)
    exchange = models.CharField(max_length=32, blank=True)
    timeframe = models.CharField(max_length=16, blank=True)
    action = models.CharField(max_length=24, blank=True, db_index=True)

    signal_price = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    signal_quantity = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    market_position = models.CharField(max_length=24, blank=True)
    previous_market_position = models.CharField(max_length=24, blank=True)
    position_size = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    comment = models.TextField(blank=True)

    tradingview_timestamp = models.DateTimeField(null=True, blank=True)
    received_timestamp = models.DateTimeField(default=timezone.now, db_index=True)

    processing_status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default="INVALID", db_index=True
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
