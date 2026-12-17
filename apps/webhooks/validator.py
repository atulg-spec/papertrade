from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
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

KNOWN_TOP_LEVEL_INDICATOR_KEYS = {
    "rsi", "macd", "macd_signal", "macd_histogram", "ema", "sma", "vwap",
    "bollinger_upper", "bollinger_lower", "bb_upper", "bb_lower",
    "atr", "adx", "stochastic", "supertrend", "volume", "relative_volume",
}

RECOGNIZED_CANONICAL_KEYS = {
    # Instrument
    "symbol", "ticker", "exchange", "market", "asset_class", "currency",
    "base_currency", "quote_currency", "trading_pair", "contract_type", "instrument_id",
    # Signal
    "action", "signal_type", "signal_id", "alert_id", "strategy_id", "strategy",
    "strategy_name", "indicator", "indicator_name", "indicator_version",
    "strategy_version", "timestamp", "timenow", "time", "signal_timestamp",
    "bar_timestamp", "bar_time", "timeframe", "interval", "chart_timeframe",
    "comment", "signal_description", "description",
    # Prices
    "price", "signal_price", "current_price", "last_price", "close", "close_price",
    "open", "open_price", "high", "high_price", "low", "low_price",
    "entry_price", "exit_price", "order_price", "strategy_order_price",
    "strategy_fill_price", "fill_price", "execution_price", "bid", "bid_price",
    "ask", "ask_price", "previous_close", "prev_close", "average_position_price",
    "stop_loss", "stop_loss_price", "take_profit", "take_profit_price",
    "trailing_stop", "trailing_stop_price",
    # Position
    "market_position", "previous_market_position", "prev_market_position",
    "position_size", "previous_position_size", "current_position_size",
    "position_direction", "direction", "position_average_price", "position_value",
    "contracts", "quantity", "qty", "leverage", "margin",
    # Order
    "order_id", "order_name", "order_comment", "order_action", "side",
    "order_type", "order_contracts", "order_status", "order_fill_info",
    # Nested metadata containers
    "indicator_values", "risk_parameters", "risk_reward",
}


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
        return redacted[:16000]


def sanitize_headers(meta: dict) -> dict:
    """Extract only safe request metadata headers for WebhookLog."""
    safe = {}
    for key in (
        "CONTENT_TYPE",
        "CONTENT_LENGTH",
        "HTTP_USER_AGENT",
        "HTTP_X_FORWARDED_FOR",
        "HTTP_IDEMPOTENCY_KEY",
    ):
        if key in meta:
            safe[key] = str(meta[key])[:256]
    return safe


def parse_tradingview_timestamp(value: Any) -> Optional[datetime]:
    """Parse ISO-8601 strings, epoch seconds/ms, or TradingView timestamps into aware UTC datetime."""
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


def parse_optional_decimal(
    value: Any, field_name: str, require_positive: bool = True
) -> tuple[Optional[Decimal], Optional[str]]:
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


def _first_present(data: dict, keys: tuple[str, ...]) -> tuple[Any, str]:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key], key
    return None, ""


def _to_str(val: Any, max_len: int = 128, upper: bool = False) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if upper:
        s = s.upper()
    return s[:max_len]


@dataclass
class NormalizedSignalPayload:
    # A. Instrument
    symbol: str
    ticker: str
    exchange: str
    market: str
    asset_class: str
    currency: str
    base_currency: str
    quote_currency: str
    trading_pair: str
    contract_type: str
    instrument_id: str

    # B. Signal
    action: str
    signal_type: str
    signal_id: str
    alert_id: str
    strategy_id: str
    strategy_name: str
    indicator: str
    indicator_version: str
    strategy_version: str
    timeframe: str
    interval: str
    chart_timeframe: str
    comment: str
    signal_description: str
    timestamp: Optional[datetime]
    bar_timestamp: Optional[datetime]

    # C. Distinct Price Fields
    signal_price: Optional[Decimal]
    current_price: Optional[Decimal]
    close_price: Optional[Decimal]
    open_price: Optional[Decimal]
    high_price: Optional[Decimal]
    low_price: Optional[Decimal]
    entry_price_payload: Optional[Decimal]
    exit_price_payload: Optional[Decimal]
    order_price: Optional[Decimal]
    strategy_fill_price: Optional[Decimal]
    strategy_fill_field: str
    execution_price_payload: Optional[Decimal]
    bid_price: Optional[Decimal]
    ask_price: Optional[Decimal]
    previous_close: Optional[Decimal]
    average_position_price: Optional[Decimal]
    stop_loss: Optional[Decimal]
    take_profit: Optional[Decimal]
    trailing_stop: Optional[Decimal]
    price_data: dict = field(default_factory=dict)

    # D. Position
    quantity: Optional[Decimal] = None
    contracts: Optional[Decimal] = None
    market_position: str = ""
    previous_market_position: str = ""
    position_size: Optional[Decimal] = None
    previous_position_size: Optional[Decimal] = None
    current_position_size: Optional[Decimal] = None
    position_direction: str = ""
    position_average_price: Optional[Decimal] = None
    position_value_payload: Optional[Decimal] = None
    leverage: Optional[Decimal] = None
    margin_payload: Optional[Decimal] = None

    # E. Order
    order_id: str = ""
    order_name: str = ""
    order_comment: str = ""
    order_action: str = ""
    order_type: str = ""
    order_contracts: Optional[Decimal] = None
    order_status: str = ""
    order_fill_info: dict = field(default_factory=dict)

    # F. Flexible JSON Metadata
    indicator_values: dict = field(default_factory=dict)
    risk_parameters: dict = field(default_factory=dict)
    custom_parameters: dict = field(default_factory=dict)


def normalize_and_validate_payload(
    data: Any,
    custom_field_mapping: Optional[dict] = None,
) -> tuple[Optional[NormalizedSignalPayload], list[str]]:
    """
    Validate and extract every recognized TradingView parameter while preserving
    all indicator values, risk parameters, and unknown custom fields.
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return None, ["JSON payload must be an object."]

    working = dict(data)
    if isinstance(custom_field_mapping, dict):
        for src_key, target_key in custom_field_mapping.items():
            if src_key in working and target_key and target_key not in working:
                working[target_key] = working[src_key]

    strategy_id = _to_str(working.get("strategy_id") or working.get("strategy"), 64)
    if not strategy_id:
        errors.append("Missing required field: 'strategy_id'.")

    symbol = _to_str(
        working.get("symbol") or working.get("ticker") or working.get("trading_pair"),
        32,
        upper=True,
    )
    if not symbol:
        errors.append("Missing required field: 'symbol' (or 'ticker').")

    raw_action = _to_str(
        working.get("action") or working.get("order_action") or working.get("side"),
        24,
        upper=True,
    )
    if not raw_action:
        errors.append("Missing required field: 'action'.")
    elif raw_action not in VALID_ACTIONS:
        errors.append(
            f"Unsupported action '{raw_action}'. Must be one of: {', '.join(sorted(VALID_ACTIONS))}."
        )

    # Parse distinct price fields without conflating them
    price_fields_parsed: dict[str, Optional[Decimal]] = {}

    def _dec(keys: tuple[str, ...], label: str, positive: bool = True) -> tuple[Optional[Decimal], str]:
        raw_val, used_key = _first_present(working, keys)
        val, err = parse_optional_decimal(raw_val, used_key or label, require_positive=positive)
        if err:
            errors.append(err)
        elif val is not None:
            price_fields_parsed[used_key or label] = str(val)
        return val, used_key

    signal_price, _ = _dec(("price", "signal_price"), "price")
    current_price, _ = _dec(("current_price", "last_price"), "current_price")
    close_price, _ = _dec(("close_price", "close"), "close_price")
    open_price, _ = _dec(("open_price", "open"), "open_price")
    high_price, _ = _dec(("high_price", "high"), "high_price")
    low_price, _ = _dec(("low_price", "low"), "low_price")
    entry_price_payload, _ = _dec(("entry_price",), "entry_price")
    exit_price_payload, _ = _dec(("exit_price",), "exit_price")
    execution_price_payload, _ = _dec(("execution_price",), "execution_price")
    order_price, _ = _dec(("order_price",), "order_price")
    strategy_fill_price, strategy_fill_field = _dec(
        ("strategy_order_price", "strategy_fill_price", "fill_price", "order_price"),
        "strategy_order_price",
    )
    bid_price, _ = _dec(("bid_price", "bid"), "bid_price")
    ask_price, _ = _dec(("ask_price", "ask"), "ask_price")
    previous_close, _ = _dec(("previous_close", "prev_close"), "previous_close")
    average_position_price, _ = _dec(("average_position_price",), "average_position_price")

    # Risk parameters (top-level or nested under risk_parameters)
    risk_params_raw = working.get("risk_parameters")
    risk_parameters: dict[str, Any] = dict(risk_params_raw) if isinstance(risk_params_raw, dict) else {}

    sl_raw = working.get("stop_loss") or working.get("stop_loss_price") or risk_parameters.get("stop_loss")
    sl_val, sl_err = parse_optional_decimal(sl_raw, "stop_loss", require_positive=True)
    if sl_err:
        errors.append(sl_err)
    elif sl_val is not None:
        risk_parameters.setdefault("stop_loss", str(sl_val))

    tp_raw = working.get("take_profit") or working.get("take_profit_price") or risk_parameters.get("take_profit")
    tp_val, tp_err = parse_optional_decimal(tp_raw, "take_profit", require_positive=True)
    if tp_err:
        errors.append(tp_err)
    elif tp_val is not None:
        risk_parameters.setdefault("take_profit", str(tp_val))

    ts_stop_raw = working.get("trailing_stop") or working.get("trailing_stop_price") or risk_parameters.get("trailing_stop")
    trailing_stop_val, ts_err = parse_optional_decimal(ts_stop_raw, "trailing_stop", require_positive=True)
    if ts_err:
        errors.append(ts_err)
    elif trailing_stop_val is not None:
        risk_parameters.setdefault("trailing_stop", str(trailing_stop_val))

    if working.get("risk_reward") is not None:
        risk_parameters.setdefault("risk_reward", working.get("risk_reward"))

    # Position & quantity fields
    qty_raw, _ = _first_present(working, ("quantity", "qty", "contracts", "order_contracts"))
    quantity, qty_err = parse_optional_decimal(qty_raw, "quantity", require_positive=True)
    if qty_err:
        errors.append(qty_err)

    contracts_val, c_err = parse_optional_decimal(working.get("contracts"), "contracts", require_positive=False)
    if c_err:
        errors.append(c_err)

    order_contracts_val, oc_err = parse_optional_decimal(working.get("order_contracts"), "order_contracts", require_positive=False)
    if oc_err:
        errors.append(oc_err)

    pos_size_val, pos_err = parse_optional_decimal(working.get("position_size"), "position_size", require_positive=False)
    if pos_err:
        errors.append(pos_err)

    prev_pos_size, pp_err = parse_optional_decimal(working.get("previous_position_size"), "previous_position_size", require_positive=False)
    if pp_err:
        errors.append(pp_err)

    cur_pos_size, cp_err = parse_optional_decimal(working.get("current_position_size"), "current_position_size", require_positive=False)
    if cp_err:
        errors.append(cp_err)

    pos_avg_price, pap_err = parse_optional_decimal(working.get("position_average_price"), "position_average_price", require_positive=False)
    if pap_err:
        errors.append(pap_err)

    pos_value, pv_err = parse_optional_decimal(working.get("position_value"), "position_value", require_positive=False)
    if pv_err:
        errors.append(pv_err)

    leverage_val, lev_err = parse_optional_decimal(working.get("leverage"), "leverage", require_positive=True)
    if lev_err:
        errors.append(lev_err)

    margin_val, mar_err = parse_optional_decimal(working.get("margin"), "margin", require_positive=False)
    if mar_err:
        errors.append(mar_err)

    # Timestamps (Signal timestamp vs Bar timestamp)
    ts_raw, _ = _first_present(working, ("signal_timestamp", "timestamp", "timenow", "time"))
    parsed_ts = parse_tradingview_timestamp(ts_raw)
    if ts_raw not in (None, "") and parsed_ts is None:
        errors.append(f"Invalid timestamp format: '{ts_raw}'.")

    bar_ts_raw, _ = _first_present(working, ("bar_timestamp", "bar_time"))
    parsed_bar_ts = parse_tradingview_timestamp(bar_ts_raw)
    if bar_ts_raw not in (None, "") and parsed_bar_ts is None:
        errors.append(f"Invalid bar_timestamp format: '{bar_ts_raw}'.")

    if errors:
        return None, errors

    # Indicator values (nested dict + top-level indicators)
    ind_raw = working.get("indicator_values")
    indicator_values: dict[str, Any] = dict(ind_raw) if isinstance(ind_raw, dict) else {}
    for k in KNOWN_TOP_LEVEL_INDICATOR_KEYS:
        if k in working and working[k] not in (None, ""):
            indicator_values.setdefault(k, working[k])

    # Order fill info
    order_fill_raw = working.get("order_fill_info")
    order_fill_info = dict(order_fill_raw) if isinstance(order_fill_raw, dict) else {}

    # Preserve all unknown/custom parameters
    mapped_sources = set(custom_field_mapping.keys()) if isinstance(custom_field_mapping, dict) else set()
    custom_parameters = {}
    for k, v in data.items():
        kl = str(k).strip().lower()
        if kl in SENSITIVE_KEYS:
            continue
        if kl not in RECOGNIZED_CANONICAL_KEYS and kl not in KNOWN_TOP_LEVEL_INDICATOR_KEYS and k not in mapped_sources:
            custom_parameters[k] = v

    return (
        NormalizedSignalPayload(
            symbol=symbol,
            ticker=_to_str(working.get("ticker"), 32, upper=True),
            exchange=_to_str(working.get("exchange"), 32, upper=True),
            market=_to_str(working.get("market"), 64),
            asset_class=_to_str(working.get("asset_class"), 32, upper=True),
            currency=_to_str(working.get("currency"), 16, upper=True),
            base_currency=_to_str(working.get("base_currency"), 16, upper=True),
            quote_currency=_to_str(working.get("quote_currency"), 16, upper=True),
            trading_pair=_to_str(working.get("trading_pair"), 64, upper=True),
            contract_type=_to_str(working.get("contract_type"), 32),
            instrument_id=_to_str(working.get("instrument_id"), 64),
            action=raw_action,
            signal_type=_to_str(working.get("signal_type"), 32),
            signal_id=_to_str(working.get("signal_id") or working.get("order_id"), 128),
            alert_id=_to_str(working.get("alert_id"), 128),
            strategy_id=strategy_id,
            strategy_name=_to_str(working.get("strategy_name") or strategy_id, 150),
            indicator=_to_str(working.get("indicator") or working.get("indicator_name"), 150),
            indicator_version=_to_str(working.get("indicator_version"), 32),
            strategy_version=_to_str(working.get("strategy_version"), 32),
            timeframe=_to_str(working.get("timeframe") or working.get("interval") or working.get("chart_timeframe"), 16),
            interval=_to_str(working.get("interval"), 16),
            chart_timeframe=_to_str(working.get("chart_timeframe"), 16),
            comment=_to_str(working.get("comment") or working.get("order_comment"), 2000),
            signal_description=_to_str(working.get("signal_description") or working.get("description"), 2000),
            timestamp=parsed_ts,
            bar_timestamp=parsed_bar_ts,
            signal_price=signal_price,
            current_price=current_price,
            close_price=close_price,
            open_price=open_price,
            high_price=high_price,
            low_price=low_price,
            entry_price_payload=entry_price_payload,
            exit_price_payload=exit_price_payload,
            order_price=order_price,
            strategy_fill_price=strategy_fill_price,
            strategy_fill_field=strategy_fill_field,
            execution_price_payload=execution_price_payload,
            bid_price=bid_price,
            ask_price=ask_price,
            previous_close=previous_close,
            average_position_price=average_position_price,
            stop_loss=sl_val,
            take_profit=tp_val,
            trailing_stop=trailing_stop_val,
            price_data=price_fields_parsed,
            quantity=quantity,
            contracts=contracts_val,
            market_position=_to_str(working.get("market_position"), 24),
            previous_market_position=_to_str(working.get("previous_market_position") or working.get("prev_market_position"), 24),
            position_size=pos_size_val,
            previous_position_size=prev_pos_size,
            current_position_size=cur_pos_size,
            position_direction=_to_str(working.get("position_direction") or working.get("direction"), 16, upper=True),
            position_average_price=pos_avg_price,
            position_value_payload=pos_value,
            leverage=leverage_val,
            margin_payload=margin_val,
            order_id=_to_str(working.get("order_id"), 128),
            order_name=_to_str(working.get("order_name"), 128),
            order_comment=_to_str(working.get("order_comment"), 2000),
            order_action=_to_str(working.get("order_action") or working.get("side"), 24, upper=True),
            order_type=_to_str(working.get("order_type"), 32, upper=True),
            order_contracts=order_contracts_val,
            order_status=_to_str(working.get("order_status"), 32, upper=True),
            order_fill_info=order_fill_info,
            indicator_values=indicator_values,
            risk_parameters=risk_parameters,
            custom_parameters=custom_parameters,
        ),
        [],
    )


def resolve_execution_price(
    normalized: NormalizedSignalPayload,
    config,
    is_entry: bool,
) -> tuple[Optional[Decimal], str, str, str]:
    """
    Strictly resolve execution price from incoming TradingView payload fields
    according to configured entry/exit policy. Never fabricates or fetches external prices.

    Returns: (price, source_field_name, policy_used, error_reason)
    """
    policy = config.entry_price_policy if is_entry else config.exit_price_policy
    permitted = set(config.permitted_price_sources or [])

    def get_candidate(source_key: str) -> tuple[Optional[Decimal], str]:
        if source_key in ("strategy_order_price", "strategy_fill_price", "fill_price"):
            if normalized.strategy_fill_price is not None:
                return normalized.strategy_fill_price, normalized.strategy_fill_field or "strategy_order_price"
            return None, ""
        if source_key == "order_price":
            if normalized.order_price is not None:
                return normalized.order_price, "order_price"
            return None, ""
        if source_key == "execution_price":
            if normalized.execution_price_payload is not None:
                return normalized.execution_price_payload, "execution_price"
            return None, ""
        if source_key == "entry_price":
            if normalized.entry_price_payload is not None:
                return normalized.entry_price_payload, "entry_price"
            return None, ""
        if source_key == "exit_price":
            if normalized.exit_price_payload is not None:
                return normalized.exit_price_payload, "exit_price"
            return None, ""
        if source_key == "price":
            if normalized.signal_price is not None:
                return normalized.signal_price, "price"
            if normalized.current_price is not None:
                return normalized.current_price, "current_price"
            return None, ""
        if source_key in ("close", "close_price"):
            if normalized.close_price is not None:
                return normalized.close_price, "close_price"
            return None, ""
        return None, ""

    if policy == "STRATEGY_FILL_PRICE":
        px, field = get_candidate("strategy_order_price")
        if px is not None:
            return px, field, policy, ""
        return (
            None,
            "",
            policy,
            "Policy STRATEGY_FILL_PRICE requires 'strategy_order_price', 'strategy_fill_price', 'fill_price', or 'order_price' in the webhook payload.",
        )

    if policy == "EXPLICIT_EXECUTION_PRICE":
        for key in ("execution_price", "entry_price" if is_entry else "exit_price"):
            px, field = get_candidate(key)
            if px is not None:
                return px, field, policy, ""
        return (
            None,
            "",
            policy,
            f"Policy EXPLICIT_EXECUTION_PRICE requires 'execution_price' or '{'entry_price' if is_entry else 'exit_price'}' in the webhook payload.",
        )

    if policy == "CANDLE_CLOSE":
        px, field = get_candidate("close_price")
        if px is not None:
            return px, field, policy, ""
        return (
            None,
            "",
            policy,
            "Policy CANDLE_CLOSE requires 'close' or 'close_price' in the webhook payload.",
        )

    # CUSTOM_PRIORITY: inspect user priority list filtered by permitted sources & candle-close gate
    priority = (
        list(config.entry_price_priority or [])
        if is_entry
        else list(config.exit_price_priority or [])
    )
    if not priority:
        priority = ["strategy_order_price", "execution_price", "entry_price" if is_entry else "exit_price", "order_price", "price"]

    for key in priority:
        if key in ("close", "close_price"):
            if not config.allow_candle_close_execution and "close_price" not in permitted and "close" not in permitted:
                continue
            if not config.allow_candle_close_execution:
                continue
        elif permitted and key not in permitted:
            continue
        px, field = get_candidate(key)
        if px is not None:
            return px, field, policy, ""

    return (
        None,
        "",
        policy,
        f"No permitted {'entry' if is_entry else 'exit'} execution price found under policy '{policy}'. Signal flagged for review instead of fabricating a price.",
    )


def resolve_latest_webhook_market_price(normalized: NormalizedSignalPayload) -> tuple[Optional[Decimal], str]:
    """Identify the best TradingView market-reference price present in this webhook for PriceSnapshot tracking."""
    for val, fname in (
        (normalized.current_price, "current_price"),
        (normalized.strategy_fill_price, normalized.strategy_fill_field or "strategy_order_price"),
        (normalized.execution_price_payload, "execution_price"),
        (normalized.signal_price, "price"),
        (normalized.close_price, "close_price"),
    ):
        if val is not None:
            return val, fname
    return None, ""
