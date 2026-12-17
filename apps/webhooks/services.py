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


def authenticate_webhook(request, parsed_json: Optional[dict]) -> tuple[Optional[Portfolio], Optional[TradingConfiguration], bool, str]:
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

    # Allow unauthenticated only when explicitly disabled and unambiguous
    open_configs = [c for c in configs if not c.require_webhook_secret]
    if len(open_configs) == 1 and len(configs) == 1:
        return open_configs[0].portfolio, open_configs[0], True, ""
    return None, None, False, "Missing webhook authentication token."


def process_tradingview_webhook(request) -> tuple[int, dict]:
    """Process an incoming TradingView HTTP POST webhook safely, logging every step."""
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

    portfolio, config, auth_ok, auth_err = authenticate_webhook(request, parsed_json if isinstance(parsed_json, dict) else None)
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

    # Validate payload schema
    normalized, val_errors = normalize_and_validate_payload(parsed_json)
    idempotency_key = (
        request.META.get("HTTP_IDEMPOTENCY_KEY", "").strip()
        or (normalized.signal_id if normalized else "")
        or (str(parsed_json.get("signal_id", "")).strip() if isinstance(parsed_json, dict) else "")
    )

    if val_errors or normalized is None:
        err_msg = " ".join(val_errors)
        raw_dict = parsed_json if isinstance(parsed_json, dict) else {}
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
            processing_status="INVALID",
            error_message=err_msg,
            raw_payload=sanitized_json,
            processing_steps=[
                {"stage": "RECEIVED", "status": "OK", "detail": "Webhook received.", "timestamp": received_at.isoformat()},
                {"stage": "AUTH", "status": "OK", "detail": "Webhook secret verified.", "timestamp": timezone.now().isoformat()},
                {"stage": "VALIDATION", "status": "FAILED", "detail": err_msg, "timestamp": timezone.now().isoformat()},
            ],
        )
        resp = {
            "ok": False,
            "status": "INVALID",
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
            http_status=400,
            auth_valid=True,
            processing_time_ms=elapsed_ms(),
            response_payload=resp,
            error_message=err_msg,
            received_at=received_at,
        )
        return 400, resp

    # Atomic duplicate check, strategy lookup, price fallback, and paper execution
    try:
        with transaction.atomic():
            signal = TradingSignal(
                portfolio=portfolio,
                signal_id=normalized.signal_id,
                idempotency_key=idempotency_key[:128],
                strategy_id_raw=normalized.strategy_id,
                symbol=normalized.symbol,
                exchange=normalized.exchange,
                timeframe=normalized.timeframe,
                action=normalized.action,
                signal_price=normalized.price,
                signal_quantity=normalized.quantity,
                market_position=normalized.market_position,
                previous_market_position=normalized.previous_market_position,
                position_size=normalized.position_size,
                comment=normalized.comment,
                tradingview_timestamp=normalized.timestamp,
                received_timestamp=received_at,
                raw_payload=sanitized_json,
            )
            signal.add_step("RECEIVED", "OK", f"Received {normalized.action} alert for {normalized.symbol}.")
            signal.add_step("AUTH", "OK", "Webhook authentication verified.")
            signal.add_step("VALIDATION", "OK", "Payload schema validated.")

            # Duplicate check
            if idempotency_key:
                dup_exists = TradingSignal.objects.filter(
                    portfolio=portfolio,
                    idempotency_key=idempotency_key,
                    processing_status__in=["PROCESSED", "UNMATCHED", "REJECTED"],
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
                        "signal_db_id": sig_id(signal),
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
                    signal.add_step(
                        "STRATEGY",
                        "OK",
                        f"Auto-registered new strategy '{strategy.strategy_id}'.",
                    )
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

            # Price resolution & snapshot update
            exec_price = normalized.price
            if exec_price is not None:
                PaperTradingEngine.update_market_price(
                    portfolio=portfolio,
                    symbol=normalized.symbol,
                    exchange=resolved_exchange,
                    price=exec_price,
                    source="WEBHOOK",
                    recorded_at=normalized.timestamp or received_at,
                    check_sl_tp=False,  # Execute explicit incoming signal before passive SL/TP checks
                )
                signal.add_step("PRICE", "OK", f"Using payload price {exec_price} (PriceSnapshot updated).")
            elif config.allow_fallback_price:
                exec_price = PaperTradingEngine.get_latest_price(
                    normalized.symbol, resolved_exchange
                )
                if exec_price is not None:
                    signal.add_step(
                        "PRICE",
                        "OK",
                        f"Payload omitted price; fell back to latest PriceSnapshot {exec_price}.",
                    )

            if exec_price is None:
                signal.processing_status = "INVALID"
                signal.error_message = (
                    f"Execution price missing in payload and no fallback PriceSnapshot exists for {resolved_exchange}:{normalized.symbol}."
                )
                signal.add_step("PRICE", "FAILED", signal.error_message)
                signal.save()
                resp = {
                    "ok": False,
                    "status": "INVALID",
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
                    http_status=400,
                    auth_valid=True,
                    processing_time_ms=elapsed_ms(),
                    response_payload=resp,
                    error_message=signal.error_message,
                    received_at=received_at,
                )
                return 400, resp

            # Persist signal first so FK on Trade/TradeExecution is valid
            signal.save()

            if normalized.action in ("BUY", "SHORT"):
                direction = "LONG" if normalized.action == "BUY" else "SHORT"
                result = PaperTradingEngine.open_position(
                    portfolio=portfolio,
                    strategy=strategy,
                    symbol=normalized.symbol,
                    exchange=resolved_exchange,
                    timeframe=resolved_timeframe,
                    direction=direction,
                    price=exec_price,
                    requested_qty=normalized.quantity,
                    action=normalized.action,
                    signal=signal,
                    signal_id=normalized.signal_id,
                    stop_loss_override=normalized.stop_loss,
                    take_profit_override=normalized.take_profit,
                    comments=normalized.comment,
                    tv_timestamp=normalized.timestamp,
                    received_timestamp=received_at,
                    raw_payload=sanitized_json,
                )
            else:
                result = PaperTradingEngine.close_position(
                    portfolio=portfolio,
                    strategy=strategy,
                    symbol=normalized.symbol,
                    action=normalized.action,
                    exit_price=exec_price,
                    requested_qty=normalized.quantity,
                    signal=signal,
                    exit_reason="SIGNAL",
                    comments=normalized.comment,
                    tv_timestamp=normalized.timestamp,
                    received_timestamp=received_at,
                    market_position=normalized.market_position,
                    previous_market_position=normalized.previous_market_position,
                )

            signal.processing_status = result.status
            signal.linked_trade = result.trade
            signal.error_message = "" if result.ok else result.message
            signal.add_step(
                "ENGINE",
                result.status,
                result.message,
            )
            signal.save()

            resp = {
                "ok": result.ok,
                "status": result.status,
                "message": result.message,
                "signal_db_id": signal.id,
                "signal_id": signal.signal_id,
                "trade_id": result.trade.trade_id if result.trade else None,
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


def sig_id(signal: TradingSignal) -> int:
    return signal.id
