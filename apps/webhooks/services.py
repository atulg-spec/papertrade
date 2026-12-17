from __future__ import annotations

import hmac
import json
import logging
import time
from typing import Optional

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Portfolio, TradingConfiguration
from apps.strategies.models import Exchange, Strategy
from apps.trading.engine import PaperTradingEngine
from apps.webhooks.models import TradingSignal, WebhookLog
from apps.webhooks.validator import (
    normalize_and_validate_payload,
    resolve_execution_price,
    resolve_latest_webhook_market_price,
    sanitize_headers,
    sanitize_payload,
    sanitize_raw_body,
)

logger = logging.getLogger("apps.webhooks")


def get_client_ip(request) -> Optional[str]:
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def extract_token(request, parsed_json: Optional[dict]) -> str:
    header_secret = request.META.get("HTTP_X_WEBHOOK_SECRET", "").strip()
    if header_secret:
        return header_secret
    auth_header = request.META.get("HTTP_AUTHORIZATION", "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    query_token = request.GET.get("token", "").strip()
    if query_token:
        return query_token
    if isinstance(parsed_json, dict):
        for key in ("secret", "token", "passphrase"):
            val = parsed_json.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def authenticate_webhook(
    request, parsed_json: Optional[dict]
) -> tuple[Optional[Portfolio], Optional[TradingConfiguration], bool, str]:
    """Match incoming token against TradingConfiguration using constant-time comparison."""
    token = extract_token(request, parsed_json)
    configs = list(TradingConfiguration.objects.select_related("portfolio").all())
    if not configs:
        return None, None, False, "No portfolio configuration exists."

    if token:
        for cfg in configs:
            if cfg.webhook_secret and hmac.compare_digest(token, cfg.webhook_secret):
                return cfg.portfolio, cfg, True, ""
        return None, None, False, "Invalid webhook secret token."

    open_configs = [c for c in configs if not c.require_webhook_secret]
    if len(open_configs) == 1 and len(configs) == 1:
        return open_configs[0].portfolio, open_configs[0], True, ""
    return None, None, False, "Missing webhook authentication token."


def _build_signal_from_normalized(
    portfolio: Portfolio,
    normalized,
    idempotency_key: str,
    received_at,
    sanitized_json: dict,
) -> TradingSignal:
    return TradingSignal(
        portfolio=portfolio,
        # A. Instrument
        symbol=normalized.symbol,
        ticker=normalized.ticker,
        exchange=normalized.exchange,
        market=normalized.market,
        asset_class=normalized.asset_class,
        currency=normalized.currency,
        base_currency=normalized.base_currency,
        quote_currency=normalized.quote_currency,
        trading_pair=normalized.trading_pair,
        contract_type=normalized.contract_type,
        instrument_id=normalized.instrument_id,
        # B. Signal
        action=normalized.action,
        signal_type=normalized.signal_type,
        signal_id=normalized.signal_id,
        alert_id=normalized.alert_id,
        idempotency_key=idempotency_key[:128],
        strategy_id_raw=normalized.strategy_id,
        strategy_name=normalized.strategy_name,
        indicator_name=normalized.indicator,
        indicator_version=normalized.indicator_version,
        strategy_version=normalized.strategy_version,
        timeframe=normalized.timeframe,
        interval=normalized.interval,
        chart_timeframe=normalized.chart_timeframe,
        comment=normalized.comment,
        signal_description=normalized.signal_description,
        tradingview_timestamp=normalized.timestamp,
        bar_timestamp=normalized.bar_timestamp,
        received_timestamp=received_at,
        # C. Prices
        signal_price=normalized.signal_price,
        current_price=normalized.current_price,
        close_price=normalized.close_price,
        open_price=normalized.open_price,
        high_price=normalized.high_price,
        low_price=normalized.low_price,
        entry_price_payload=normalized.entry_price_payload,
        exit_price_payload=normalized.exit_price_payload,
        order_price=normalized.order_price,
        execution_price_payload=normalized.execution_price_payload,
        bid_price=normalized.bid_price,
        ask_price=normalized.ask_price,
        previous_close=normalized.previous_close,
        average_position_price=normalized.average_position_price,
        stop_loss_price=normalized.stop_loss,
        take_profit_price=normalized.take_profit,
        trailing_stop_price=normalized.trailing_stop,
        price_data=normalized.price_data,
        # D. Position
        signal_quantity=normalized.quantity,
        contracts=normalized.contracts,
        market_position=normalized.market_position,
        previous_market_position=normalized.previous_market_position,
        position_size=normalized.position_size,
        previous_position_size=normalized.previous_position_size,
        current_position_size=normalized.current_position_size,
        position_direction=normalized.position_direction,
        position_average_price=normalized.position_average_price,
        position_value_payload=normalized.position_value_payload,
        leverage=normalized.leverage,
        margin_payload=normalized.margin_payload,
        # E. Order
        order_id=normalized.order_id,
        order_name=normalized.order_name,
        order_comment=normalized.order_comment,
        order_action=normalized.order_action,
        order_type=normalized.order_type,
        order_contracts=normalized.order_contracts,
        order_status=normalized.order_status,
        order_fill_info=normalized.order_fill_info,
        # F. Metadata
        indicator_values=normalized.indicator_values,
        risk_parameters=normalized.risk_parameters,
        custom_parameters=normalized.custom_parameters,
        raw_payload=sanitized_json,
    )


def process_tradingview_webhook(request) -> tuple[int, dict]:
    """Process an incoming TradingView HTTP POST webhook safely, preserving all fields and price provenance."""
    started = time.perf_counter()
    received_at = timezone.now()
    source_ip = get_client_ip(request)
    headers_summary = sanitize_headers(request.META)

    def elapsed_ms() -> float:
        return round((time.perf_counter() - started) * 1000.0, 2)

    if request.method != "POST":
        resp = {"ok": False, "status": "METHOD_NOT_ALLOWED", "error": "Only POST is allowed."}
        WebhookLog.objects.create(
            request_method=request.method,
            source_ip=source_ip,
            headers_summary=headers_summary,
            http_status=405,
            auth_valid=False,
            processing_time_ms=elapsed_ms(),
            response_payload=resp,
            error_message=resp["error"],
            received_at=received_at,
        )
        return 405, resp

    raw_bytes = request.body or b""
    max_bytes = getattr(settings, "MAX_WEBHOOK_BODY_BYTES", 65536)
    if len(raw_bytes) > max_bytes:
        resp = {
            "ok": False,
            "status": "PAYLOAD_TOO_LARGE",
            "error": f"Payload exceeds {max_bytes} bytes limit.",
        }
        WebhookLog.objects.create(
            request_method="POST",
            source_ip=source_ip,
            headers_summary=headers_summary,
            raw_body=f"[TRUNCATED: {len(raw_bytes)} bytes]",
            http_status=413,
            auth_valid=False,
            processing_time_ms=elapsed_ms(),
            response_payload=resp,
            error_message=resp["error"],
            received_at=received_at,
        )
        return 413, resp

    raw_text = raw_bytes.decode("utf-8", errors="replace")
    sanitized_body = sanitize_raw_body(raw_text)

    try:
        parsed_json = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        resp = {
            "ok": False,
            "status": "INVALID",
            "error": f"Malformed JSON payload: {exc.msg}.",
        }
        WebhookLog.objects.create(
            request_method="POST",
            source_ip=source_ip,
            headers_summary=headers_summary,
            raw_body=sanitized_body,
            http_status=400,
            auth_valid=False,
            processing_time_ms=elapsed_ms(),
            response_payload=resp,
            error_message=resp["error"],
            received_at=received_at,
        )
        return 400, resp

    sanitized_json = sanitize_payload(parsed_json) if isinstance(parsed_json, dict) else {"raw": parsed_json}

    portfolio, config, auth_ok, auth_err = authenticate_webhook(
        request, parsed_json if isinstance(parsed_json, dict) else None
    )
    if not auth_ok or portfolio is None or config is None:
        resp = {"ok": False, "status": "UNAUTHORIZED", "error": auth_err}
        WebhookLog.objects.create(
            request_method="POST",
            source_ip=source_ip,
            headers_summary=headers_summary,
            raw_body=sanitized_body,
            parsed_payload=sanitized_json,
            http_status=401,
            auth_valid=False,
            processing_time_ms=elapsed_ms(),
            response_payload=resp,
            error_message=auth_err,
            received_at=received_at,
        )
        return 401, resp

    normalized, val_errors = normalize_and_validate_payload(
        parsed_json, custom_field_mapping=config.custom_field_mapping
    )
    idempotency_key = (
        request.META.get("HTTP_IDEMPOTENCY_KEY", "").strip()
        or (normalized.signal_id if normalized else "")
        or (str(parsed_json.get("signal_id", "")).strip() if isinstance(parsed_json, dict) else "")
    )

    if val_errors or normalized is None:
        err_msg = " ".join(val_errors)
        raw_dict = parsed_json if isinstance(parsed_json, dict) else {}
        has_core_fields = (
            isinstance(parsed_json, dict)
            and bool(raw_dict.get("strategy_id") or raw_dict.get("strategy"))
            and bool(raw_dict.get("symbol") or raw_dict.get("ticker") or raw_dict.get("trading_pair"))
            and str(raw_dict.get("action") or raw_dict.get("order_action") or raw_dict.get("side") or "").strip().upper()
            in {"BUY", "SELL", "CLOSE", "SHORT", "COVER"}
        )
        price_keywords = ("price", "'close'", "'open'", "'high'", "'low'", "'bid'", "'ask'", "prev_close")
        price_only_error = has_core_fields and bool(val_errors) and all(
            any(pk in err.lower() for pk in price_keywords) for err in val_errors
        )
        fail_status = "REQUIRES_REVIEW" if price_only_error else "INVALID"
        http_code = 422 if price_only_error else 400
        sig = TradingSignal.objects.create(
            portfolio=portfolio,
            signal_id=str(raw_dict.get("signal_id") or "")[:128],
            idempotency_key=idempotency_key[:128],
            strategy_id_raw=str(raw_dict.get("strategy_id") or "")[:128],
            symbol=str(raw_dict.get("symbol") or raw_dict.get("ticker") or "")[:32].upper(),
            exchange=str(raw_dict.get("exchange") or "")[:32].upper(),
            timeframe=str(raw_dict.get("timeframe") or raw_dict.get("interval") or "")[:16],
            action=str(raw_dict.get("action") or "")[:24].upper(),
            received_timestamp=received_at,
            processing_status=fail_status,
            error_message=err_msg,
            raw_payload=sanitized_json,
            processing_steps=[
                {"stage": "RECEIVED", "status": "OK", "detail": "Webhook received.", "timestamp": received_at.isoformat()},
                {"stage": "AUTH", "status": "OK", "detail": "Webhook secret verified.", "timestamp": timezone.now().isoformat()},
                {"stage": "VALIDATION", "status": fail_status, "detail": err_msg, "timestamp": timezone.now().isoformat()},
            ],
        )
        resp = {
            "ok": False,
            "status": fail_status,
            "signal_db_id": sig.id,
            "error": err_msg,
        }
        WebhookLog.objects.create(
            portfolio=portfolio,
            signal=sig,
            request_method="POST",
            source_ip=source_ip,
            headers_summary=headers_summary,
            raw_body=sanitized_body,
            parsed_payload=sanitized_json,
            http_status=http_code,
            auth_valid=True,
            processing_time_ms=elapsed_ms(),
            response_payload=resp,
            error_message=err_msg,
            received_at=received_at,
        )
        return http_code, resp

    try:
        with transaction.atomic():
            signal = _build_signal_from_normalized(
                portfolio=portfolio,
                normalized=normalized,
                idempotency_key=idempotency_key,
                received_at=received_at,
                sanitized_json=sanitized_json,
            )
            signal.add_step("RECEIVED", "OK", f"Received {normalized.action} alert for {normalized.symbol}.")
            signal.add_step("AUTH", "OK", "Webhook authentication verified.")
            signal.add_step(
                "EXTRACTION",
                "OK",
                f"Extracted {len(normalized.price_data)} price field(s), {len(normalized.indicator_values)} indicator value(s), {len(normalized.custom_parameters)} custom field(s).",
            )

            # Duplicate check
            if idempotency_key:
                dup_exists = TradingSignal.objects.filter(
                    portfolio=portfolio,
                    idempotency_key=idempotency_key,
                    processing_status__in=["PROCESSED", "UNMATCHED", "REJECTED", "REQUIRES_REVIEW"],
                ).exists()
                if dup_exists:
                    signal.processing_status = "DUPLICATE"
                    signal.error_message = f"Duplicate signal detected for idempotency key '{idempotency_key}'."
                    signal.add_step("IDEMPOTENCY", "DUPLICATE", signal.error_message)
                    signal.save()
                    resp = {
                        "ok": True,
                        "status": "DUPLICATE",
                        "duplicate": True,
                        "signal_id": normalized.signal_id,
                        "signal_db_id": signal.id,
                        "message": signal.error_message,
                    }
                    WebhookLog.objects.create(
                        portfolio=portfolio,
                        signal=signal,
                        request_method="POST",
                        source_ip=source_ip,
                        headers_summary=headers_summary,
                        raw_body=sanitized_body,
                        parsed_payload=sanitized_json,
                        http_status=200,
                        auth_valid=True,
                        processing_time_ms=elapsed_ms(),
                        response_payload=resp,
                        error_message="",
                        received_at=received_at,
                    )
                    return 200, resp

            signal.add_step("IDEMPOTENCY", "OK", "No duplicate signal detected.")

            # TradingView event timestamp enforcement (never substitute system clock as TV timestamp)
            tv_event_ts = normalized.timestamp or normalized.bar_timestamp
            if config.timestamp_source == "TV_REQUIRED" and tv_event_ts is None:
                signal.processing_status = "REQUIRES_REVIEW"
                signal.error_message = "Configuration requires a TradingView event timestamp, but none was supplied."
                signal.add_step("TIMESTAMP", "REQUIRES_REVIEW", signal.error_message)
                signal.save()
                resp = {
                    "ok": False,
                    "status": "REQUIRES_REVIEW",
                    "signal_db_id": signal.id,
                    "error": signal.error_message,
                }
                WebhookLog.objects.create(
                    portfolio=portfolio,
                    signal=signal,
                    request_method="POST",
                    source_ip=source_ip,
                    headers_summary=headers_summary,
                    raw_body=sanitized_body,
                    parsed_payload=sanitized_json,
                    http_status=422,
                    auth_valid=True,
                    processing_time_ms=elapsed_ms(),
                    response_payload=resp,
                    error_message=signal.error_message,
                    received_at=received_at,
                )
                return 422, resp

            # Strategy resolution
            strategy = Strategy.objects.filter(
                portfolio=portfolio, strategy_id=normalized.strategy_id
            ).first()
            if strategy is None:
                if config.auto_create_strategy:
                    ex_code = normalized.exchange or "BINANCE"
                    ex_obj, _ = Exchange.objects.get_or_create(
                        code=ex_code, defaults={"name": ex_code.title()}
                    )
                    strategy = Strategy.objects.create(
                        portfolio=portfolio,
                        strategy_id=normalized.strategy_id,
                        name=normalized.strategy_name or normalized.strategy_id,
                        indicator_name=normalized.indicator,
                        exchange=ex_obj,
                        exchange_code=ex_code,
                        default_timeframe=normalized.timeframe or "15m",
                        default_capital_allocation=config.default_capital_allocation,
                        default_trade_quantity=config.default_trade_quantity,
                        position_sizing_method=config.default_position_sizing,
                        commission_pct=config.default_commission_pct,
                        slippage_pct=config.default_slippage_pct,
                        stop_loss_pct=config.default_stop_loss_pct,
                        take_profit_pct=config.default_take_profit_pct,
                    )
                    signal.add_step("STRATEGY", "OK", f"Auto-registered new strategy '{strategy.strategy_id}'.")
                else:
                    signal.processing_status = "REJECTED"
                    signal.error_message = (
                        f"Unknown strategy_id '{normalized.strategy_id}'. Create the strategy first or enable auto-create."
                    )
                    signal.add_step("STRATEGY", "REJECTED", signal.error_message)
                    signal.save()
                    resp = {
                        "ok": False,
                        "status": "REJECTED",
                        "signal_db_id": signal.id,
                        "error": signal.error_message,
                    }
                    WebhookLog.objects.create(
                        portfolio=portfolio,
                        signal=signal,
                        request_method="POST",
                        source_ip=source_ip,
                        headers_summary=headers_summary,
                        raw_body=sanitized_body,
                        parsed_payload=sanitized_json,
                        http_status=422,
                        auth_valid=True,
                        processing_time_ms=elapsed_ms(),
                        response_payload=resp,
                        error_message=signal.error_message,
                        received_at=received_at,
                    )
                    return 422, resp
            else:
                signal.add_step("STRATEGY", "OK", f"Matched strategy '{strategy.strategy_id}'.")

            signal.strategy = strategy
            resolved_exchange = normalized.exchange or strategy.exchange_code or "BINANCE"
            resolved_timeframe = normalized.timeframe or strategy.default_timeframe or "15m"
            signal.exchange = resolved_exchange
            signal.timeframe = resolved_timeframe

            # Persist signal early so PriceSnapshot / Trade FKs can link to it
            signal.save()

            # Record TradingView market price snapshot ONLY from actual TradingView payload data
            market_px, market_px_field = resolve_latest_webhook_market_price(normalized)
            if market_px is not None:
                PaperTradingEngine.update_market_price(
                    portfolio=portfolio,
                    symbol=normalized.symbol,
                    exchange=resolved_exchange,
                    price=market_px,
                    source="WEBHOOK",
                    source_field=market_px_field,
                    signal=signal,
                    tv_timestamp=tv_event_ts,
                    recorded_at=tv_event_ts or received_at,
                    check_sl_tp=False,
                )

            # Strict execution price resolution (NEVER falls back to previous PriceSnapshot or system price)
            is_entry = normalized.action in ("BUY", "SHORT")
            exec_price, price_source_field, policy_used, price_err = resolve_execution_price(
                normalized=normalized, config=config, is_entry=is_entry
            )
            signal.execution_policy_used = policy_used
            signal.price_source_field = price_source_field
            signal.selected_execution_price = exec_price

            if exec_price is None:
                fail_status = (
                    "REJECTED" if config.missing_price_behavior == "REJECT" else "REQUIRES_REVIEW"
                )
                signal.processing_status = fail_status
                signal.error_message = price_err
                signal.add_step("PRICE_POLICY", fail_status, price_err)
                signal.save()
                resp = {
                    "ok": False,
                    "status": fail_status,
                    "signal_db_id": signal.id,
                    "policy": policy_used,
                    "error": price_err,
                }
                WebhookLog.objects.create(
                    portfolio=portfolio,
                    signal=signal,
                    request_method="POST",
                    source_ip=source_ip,
                    headers_summary=headers_summary,
                    raw_body=sanitized_body,
                    parsed_payload=sanitized_json,
                    http_status=422,
                    auth_valid=True,
                    processing_time_ms=elapsed_ms(),
                    response_payload=resp,
                    error_message=price_err,
                    received_at=received_at,
                )
                return 422, resp

            signal.add_step(
                "PRICE_POLICY",
                "OK",
                f"Selected {exec_price} from '{price_source_field}' via policy '{policy_used}'.",
            )

            # Quantity source check for entries
            if is_entry and config.quantity_source == "PAYLOAD_ONLY" and (
                normalized.quantity is None or normalized.quantity <= 0
            ):
                msg = "Quantity source is set to PAYLOAD_ONLY, but no positive quantity/contracts was supplied."
                signal.processing_status = "REQUIRES_REVIEW"
                signal.error_message = msg
                signal.add_step("QUANTITY", "REQUIRES_REVIEW", msg)
                signal.save()
                resp = {
                    "ok": False,
                    "status": "REQUIRES_REVIEW",
                    "signal_db_id": signal.id,
                    "error": msg,
                }
                WebhookLog.objects.create(
                    portfolio=portfolio,
                    signal=signal,
                    request_method="POST",
                    source_ip=source_ip,
                    headers_summary=headers_summary,
                    raw_body=sanitized_body,
                    parsed_payload=sanitized_json,
                    http_status=422,
                    auth_valid=True,
                    processing_time_ms=elapsed_ms(),
                    response_payload=resp,
                    error_message=msg,
                    received_at=received_at,
                )
                return 422, resp

            requested_qty = None if config.quantity_source == "STRATEGY_ONLY" else normalized.quantity
            ledger_ts = received_at if config.timestamp_source == "SERVER_RECEIPT" else tv_event_ts

            if is_entry:
                direction = "LONG" if normalized.action == "BUY" else "SHORT"
                result = PaperTradingEngine.open_position(
                    portfolio=portfolio,
                    strategy=strategy,
                    symbol=normalized.symbol,
                    exchange=resolved_exchange,
                    timeframe=resolved_timeframe,
                    direction=direction,
                    price=exec_price,
                    requested_qty=requested_qty,
                    action=normalized.action,
                    signal=signal,
                    signal_id=normalized.signal_id,
                    order_type=normalized.order_type or "MARKET",
                    stop_loss_override=normalized.stop_loss,
                    take_profit_override=normalized.take_profit,
                    comments=normalized.comment,
                    tv_timestamp=ledger_ts,
                    received_timestamp=received_at,
                    price_source_field=price_source_field,
                    execution_policy=policy_used,
                    signal_price_val=normalized.signal_price,
                    candle_close_val=normalized.close_price,
                    strategy_fill_val=normalized.strategy_fill_price,
                    indicator_values=normalized.indicator_values,
                    risk_parameters=normalized.risk_parameters,
                    custom_parameters=normalized.custom_parameters,
                    raw_payload=sanitized_json,
                )
            else:
                result = PaperTradingEngine.close_position(
                    portfolio=portfolio,
                    strategy=strategy,
                    symbol=normalized.symbol,
                    action=normalized.action,
                    exit_price=exec_price,
                    requested_qty=requested_qty,
                    signal=signal,
                    exit_reason="SIGNAL",
                    order_type=normalized.order_type or "MARKET",
                    comments=normalized.comment,
                    tv_timestamp=ledger_ts,
                    received_timestamp=received_at,
                    market_position=normalized.market_position,
                    previous_market_position=normalized.previous_market_position,
                    price_source_field=price_source_field,
                    execution_policy=policy_used,
                    signal_price_val=normalized.signal_price,
                    candle_close_val=normalized.close_price,
                    strategy_fill_val=normalized.strategy_fill_price,
                )

            signal.processing_status = result.status
            signal.linked_trade = result.trade
            signal.error_message = "" if result.ok else result.message
            signal.add_step("ENGINE", result.status, result.message)
            signal.save()

            resp = {
                "ok": result.ok,
                "status": result.status,
                "message": result.message,
                "signal_db_id": signal.id,
                "signal_id": signal.signal_id,
                "trade_id": result.trade.trade_id if result.trade else None,
                "execution_price": str(exec_price),
                "price_source": price_source_field,
                "execution_policy": policy_used,
            }
            if not result.ok:
                resp["error"] = result.message

            WebhookLog.objects.create(
                portfolio=portfolio,
                signal=signal,
                request_method="POST",
                source_ip=source_ip,
                headers_summary=headers_summary,
                raw_body=sanitized_body,
                parsed_payload=sanitized_json,
                http_status=result.http_status,
                auth_valid=True,
                processing_time_ms=elapsed_ms(),
                response_payload=resp,
                error_message="" if result.ok else result.message,
                received_at=received_at,
            )
            return result.http_status, resp

    except Exception as exc:
        logger.exception("Unhandled error processing TradingView webhook")
        resp = {
            "ok": False,
            "status": "FAILED",
            "error": "Internal error processing webhook.",
        }
        WebhookLog.objects.create(
            portfolio=portfolio,
            request_method="POST",
            source_ip=source_ip,
            headers_summary=headers_summary,
            raw_body=sanitized_body,
            parsed_payload=sanitized_json,
            http_status=500,
            auth_valid=True,
            processing_time_ms=elapsed_ms(),
            response_payload=resp,
            error_message=str(exc),
            received_at=received_at,
        )
        return 500, resp
