from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from django.utils.dateparse import parse_datetime


SENSITIVE_KEYS = {
    "secret",
    "webhook_secret",
    "token",
    "passphrase",
    "api_key",
    "apikey",
    "password",
    "authorization",
}

VALID_ACTIONS = {"BUY", "SELL", "CLOSE", "SHORT", "COVER"}


def sanitize_payload(obj: Any) -> Any:
    """Recursively redact sensitive keys from JSON payloads before logging or rendering."""
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if str(k).strip().lower() in SENSITIVE_KEYS:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = sanitize_payload(v)
        return cleaned
    if isinstance(obj, list):
        return [sanitize_payload(item) for item in obj]
    return obj


def sanitize_raw_body(raw_body: str) -> str:
    """Sanitize raw HTTP request body so secrets are never persisted in logs."""
    if not raw_body:
        return ""
    try:
        parsed = json.loads(raw_body)
        return json.dumps(sanitize_payload(parsed), indent=2)
    except Exception:
        redacted = re.sub(
            r'("?(?:secret|token|passphrase|api_key|password)"?\s*:\s*)"[^"]*"',
            r'\1"[REDACTED]"',
            raw_body,
            flags=re.IGNORECASE,
        )
        return redacted[:8000]


def sanitize_headers(meta: dict) -> dict:
    """Extract only safe request metadata headers for WebhookLog."""
    safe = {}
    for key in ("CONTENT_TYPE", "CONTENT_LENGTH", "HTTP_USER_AGENT", "HTTP_X_FORWARDED_FOR", "HTTP_IDEMPOTENCY_KEY"):
        if key in meta:
            safe[key] = str(meta[key])[:256]
    return safe


def parse_tradingview_timestamp(value: Any) -> Optional[datetime]:
    """Parse ISO-8601 strings, epoch seconds/ms, or standard TradingView timestamps into aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num > 1e12:
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, tz=dt_timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_tradingview_timestamp(int(text))

    dt = parse_datetime(text)
    if dt is not None:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=dt_timezone.utc)
        return dt.astimezone(dt_timezone.utc)

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=dt_timezone.utc)
        except ValueError:
            continue
    return None


def parse_optional_decimal(value: Any, field_name: str, require_positive: bool = True) -> tuple[Optional[Decimal], Optional[str]]:
    if value is None or value == "":
        return None, None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None, f"Field '{field_name}' must be a valid decimal number."
    if not dec.is_finite():
        return None, f"Field '{field_name}' must be finite."
    if require_positive and dec <= 0:
        return None, f"Field '{field_name}' must be greater than zero."
    return dec, None


@dataclass
class NormalizedSignalPayload:
    strategy_id: str
    strategy_name: str
    indicator: str
    symbol: str
    exchange: str
    timeframe: str
    action: str
    price: Optional[Decimal]
    quantity: Optional[Decimal]
    stop_loss: Optional[Decimal]
    take_profit: Optional[Decimal]
    signal_id: str
    timestamp: Optional[datetime]
    market_position: str
    previous_market_position: str
    position_size: Optional[Decimal]
    comment: str


def normalize_and_validate_payload(data: Any) -> tuple[Optional[NormalizedSignalPayload], list[str]]:
    """Validate and normalize a TradingView JSON payload into canonical fields."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return None, ["JSON payload must be an object."]

    strategy_id = str(data.get("strategy_id") or data.get("strategy") or "").strip()
    if not strategy_id:
        errors.append("Missing required field: 'strategy_id'.")

    symbol = str(data.get("symbol") or data.get("ticker") or "").strip().upper()
    if not symbol:
        errors.append("Missing required field: 'symbol' (or 'ticker').")

    raw_action = str(
        data.get("action") or data.get("order_action") or data.get("side") or ""
    ).strip().upper()
    if not raw_action:
        errors.append("Missing required field: 'action'.")
    elif raw_action not in VALID_ACTIONS:
        errors.append(
            f"Unsupported action '{raw_action}'. Must be one of: {', '.join(sorted(VALID_ACTIONS))}."
        )

    price_raw = data.get("price") if "price" in data else data.get("close")
    price, price_err = parse_optional_decimal(price_raw, "price", require_positive=True)
    if price_err:
        errors.append(price_err)

    qty_raw = (
        data.get("quantity")
        if "quantity" in data
        else (data.get("qty") if "qty" in data else data.get("contracts"))
    )
    quantity, qty_err = parse_optional_decimal(qty_raw, "quantity", require_positive=True)
    if qty_err:
        errors.append(qty_err)

    sl_val, sl_err = parse_optional_decimal(data.get("stop_loss"), "stop_loss", require_positive=True)
    if sl_err:
        errors.append(sl_err)

    tp_val, tp_err = parse_optional_decimal(data.get("take_profit"), "take_profit", require_positive=True)
    if tp_err:
        errors.append(tp_err)

    pos_size_val, pos_err = parse_optional_decimal(
        data.get("position_size"), "position_size", require_positive=False
    )
    if pos_err:
        errors.append(pos_err)

    ts_raw = data.get("timestamp") or data.get("timenow") or data.get("time")
    parsed_ts = parse_tradingview_timestamp(ts_raw)
    if ts_raw not in (None, "") and parsed_ts is None:
        errors.append(f"Invalid timestamp format: '{ts_raw}'.")

    if errors:
        return None, errors

    return (
        NormalizedSignalPayload(
            strategy_id=strategy_id,
            strategy_name=str(data.get("strategy_name") or strategy_id).strip()[:150],
            indicator=str(data.get("indicator") or data.get("indicator_name") or "").strip()[:150],
            symbol=symbol[:32],
            exchange=str(data.get("exchange") or "").strip().upper()[:32],
            timeframe=str(data.get("timeframe") or data.get("interval") or "").strip()[:16],
            action=raw_action,
            price=price,
            quantity=quantity,
            stop_loss=sl_val,
            take_profit=tp_val,
            signal_id=str(data.get("signal_id") or data.get("order_id") or "").strip()[:128],
            timestamp=parsed_ts,
            market_position=str(data.get("market_position") or "").strip()[:24],
            previous_market_position=str(data.get("previous_market_position") or "").strip()[:24],
            position_size=pos_size_val,
            comment=str(data.get("comment") or "").strip(),
        ),
        [],
    )
