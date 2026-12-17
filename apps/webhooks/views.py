import json
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.test import RequestFactory
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.accounts.models import TradingConfiguration, generate_webhook_secret
from apps.strategies.models import Strategy
from apps.webhooks.models import TradingSignal, WebhookLog
from apps.webhooks.services import process_tradingview_webhook


PINE_SCRIPT_TEMPLATE = """//@version=5
strategy("PaperLab Webhook Strategy", overlay=true, default_qty_type=strategy.percent_of_equity, default_qty_value=10)

// Indicator calculations exported in webhook metadata
rsiVal = ta.rsi(close, 14)
fastEma = ta.ema(close, 9)
slowEma = ta.ema(close, 21)
[macdLine, macdSig, macdHist] = ta.macd(close, 12, 26, 9)
atrVal = ta.atr(14)

longCond = ta.crossover(fastEma, slowEma) and rsiVal < 70
exitLongCond = ta.crossunder(fastEma, slowEma) or rsiVal > 78
shortCond = ta.crossunder(fastEma, slowEma) and rsiVal > 30
exitShortCond = ta.crossover(fastEma, slowEma) or rsiVal < 22

strategyId = "RSI_MACD_01"

buildPayload(act, pos, prevPos, qty, msg) =>
    '{"strategy_id":"' + strategyId +
    '","strategy_name":"RSI MACD Strategy"' +
    ',"indicator":"RSI + EMA + MACD"' +
    ',"symbol":"' + syminfo.ticker +
    '","exchange":"' + syminfo.prefix +
    '","timeframe":"' + timeframe.period +
    '","action":"' + act +
    '","strategy_order_price":{{strategy.order.price}}' +
    ',"close_price":' + str.tostring(close) +
    ',"quantity":' + str.tostring(qty) +
    ',"timestamp":"{{timenow}}"' +
    ',"signal_id":"' + strategyId + '_' + syminfo.ticker + '_' + act + '_' + str.tostring(timenow) + '"' +
    ',"order_id":"{{strategy.order.id}}"' +
    ',"market_position":"' + pos +
    '","previous_market_position":"' + prevPos +
    '","indicator_values":{"rsi":' + str.tostring(math.round(rsiVal, 2)) +
    ',"macd":' + str.tostring(math.round(macdLine, 4)) +
    ',"ema_9":' + str.tostring(math.round(fastEma, 4)) +
    ',"ema_21":' + str.tostring(math.round(slowEma, 4)) +
    ',"atr":' + str.tostring(math.round(atrVal, 4)) +
    '},"comment":"' + msg + '"}'

if (longCond and strategy.position_size == 0)
    strategy.entry("Long", strategy.long, alert_message=buildPayload("BUY", "long", "flat", 0.01, "Bullish crossover"))

if (exitLongCond and strategy.position_size > 0)
    strategy.close("Long", alert_message=buildPayload("SELL", "flat", "long", 0.01, "Bearish exit"))

if (shortCond and strategy.position_size == 0)
    strategy.entry("Short", strategy.short, alert_message=buildPayload("SHORT", "short", "flat", 0.01, "Bearish breakdown"))

if (exitShortCond and strategy.position_size < 0)
    strategy.close("Short", alert_message=buildPayload("COVER", "flat", "short", 0.01, "Short cover"))
"""


@csrf_exempt
def tradingview_webhook_view(request):
    """Public TradingView webhook receiver authenticated via webhook secret token."""
    status_code, payload = process_tradingview_webhook(request)
    return JsonResponse(payload, status=status_code)


@login_required
def signals_log_view(request):
    portfolio = request.user.get_active_portfolio()
    tab = request.GET.get("tab", "signals")
    status_filter = request.GET.get("status", "").strip().upper()
    action_filter = request.GET.get("action", "").strip().upper()
    strategy_filter = request.GET.get("strategy", "").strip()
    search = request.GET.get("q", "").strip()

    sig_qs = TradingSignal.objects.filter(portfolio=portfolio).select_related(
        "strategy", "linked_trade"
    )
    if status_filter:
        sig_qs = sig_qs.filter(processing_status=status_filter)
    if action_filter:
        sig_qs = sig_qs.filter(action=action_filter)
    if strategy_filter:
        sig_qs = sig_qs.filter(strategy_id_raw=strategy_filter)
    if search:
        sig_qs = sig_qs.filter(
            Q(signal_id__icontains=search)
            | Q(symbol__icontains=search)
            | Q(strategy_id_raw__icontains=search)
            | Q(error_message__icontains=search)
        )

    paginator = Paginator(sig_qs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    logs_qs = WebhookLog.objects.filter(portfolio=portfolio).select_related("signal")
    logs_paginator = Paginator(logs_qs, 25)
    logs_page_obj = logs_paginator.get_page(request.GET.get("log_page"))

    strategies = Strategy.objects.filter(portfolio=portfolio).order_by("strategy_id")
    status_counts = {
        "total": TradingSignal.objects.filter(portfolio=portfolio).count(),
        "processed": TradingSignal.objects.filter(portfolio=portfolio, processing_status="PROCESSED").count(),
        "requires_review": TradingSignal.objects.filter(portfolio=portfolio, processing_status="REQUIRES_REVIEW").count(),
        "duplicate": TradingSignal.objects.filter(portfolio=portfolio, processing_status="DUPLICATE").count(),
        "unmatched": TradingSignal.objects.filter(portfolio=portfolio, processing_status="UNMATCHED").count(),
        "rejected": TradingSignal.objects.filter(portfolio=portfolio, processing_status="REJECTED").count(),
        "invalid": TradingSignal.objects.filter(portfolio=portfolio, processing_status__in=["INVALID", "FAILED"]).count(),
    }

    return render(
        request,
        "webhooks/signals_log.html",
        {
            "tab": tab,
            "page_obj": page_obj,
            "logs_page_obj": logs_page_obj,
            "strategies": strategies,
            "status_counts": status_counts,
            "filters": {
                "status": status_filter,
                "action": action_filter,
                "strategy": strategy_filter,
                "q": search,
            },
        },
    )


@login_required
def signal_detail_view(request, pk: int):
    portfolio = request.user.get_active_portfolio()
    signal = get_object_or_404(
        TradingSignal.objects.select_related("strategy", "linked_trade"),
        pk=pk,
        portfolio=portfolio,
    )
    logs = list(signal.webhook_logs.order_by("-received_at"))
    pretty_payload = json.dumps(signal.raw_payload, indent=2)
    return render(
        request,
        "webhooks/signal_detail.html",
        {
            "signal": signal,
            "logs": logs,
            "pretty_payload": pretty_payload,
        },
    )


@login_required
def webhook_config_view(request):
    portfolio = request.user.get_active_portfolio()
    config, _ = TradingConfiguration.objects.get_or_create(portfolio=portfolio)
    strategies = Strategy.objects.filter(portfolio=portfolio).order_by("strategy_id")

    webhook_url = request.build_absolute_uri("/webhook/tradingview/")
    total_alerts = WebhookLog.objects.filter(portfolio=portfolio).count()
    successful_alerts = WebhookLog.objects.filter(
        portfolio=portfolio, http_status__lt=400
    ).count()
    failed_alerts = WebhookLog.objects.filter(
        portfolio=portfolio, http_status__gte=400
    ).count()
    last_alert = WebhookLog.objects.filter(portfolio=portfolio).order_by("-received_at").first()

    default_strat = strategies.first()
    sid = default_strat.strategy_id if default_strat else "RSI_MACD_01"
    sname = default_strat.name if default_strat else "RSI MACD Strategy"

    sample_buy = json.dumps(
        {
            "strategy_id": sid,
            "strategy_name": sname,
            "indicator": "RSI + MACD",
            "symbol": "BTCUSDT",
            "exchange": "BINANCE",
            "timeframe": "15m",
            "action": "BUY",
            "strategy_order_price": 67500.50,
            "close_price": 67490.00,
            "quantity": 0.01,
            "timestamp": "2026-12-17T10:30:00Z",
            "signal_id": "BTC_BUY_TEST_001",
            "order_id": "LongEntry_01",
            "market_position": "long",
            "previous_market_position": "flat",
            "indicator_values": {
                "rsi": 62.5,
                "macd": 1.25,
                "ema_20": 67500.5,
                "atr": 145.2,
            },
            "risk_parameters": {
                "stop_loss": 66500.0,
                "take_profit": 69500.0,
            },
            "comment": "RSI bullish crossover",
        },
        indent=2,
    )
    sample_sell = json.dumps(
        {
            "strategy_id": sid,
            "strategy_name": sname,
            "indicator": "RSI + MACD",
            "symbol": "BTCUSDT",
            "exchange": "BINANCE",
            "timeframe": "15m",
            "action": "SELL",
            "strategy_order_price": 68200.00,
            "close_price": 68185.00,
            "quantity": 0.01,
            "timestamp": "2026-12-17T11:45:00Z",
            "signal_id": "BTC_SELL_TEST_001",
            "order_id": "LongExit_01",
            "market_position": "flat",
            "previous_market_position": "long",
            "comment": "RSI bearish crossover",
        },
        indent=2,
    )
    sample_close = json.dumps(
        {
            "strategy_id": sid,
            "symbol": "BTCUSDT",
            "exchange": "BINANCE",
            "timeframe": "15m",
            "action": "CLOSE",
            "execution_price": 68050.00,
            "signal_id": "BTC_CLOSE_TEST_001",
            "previous_market_position": "long",
            "comment": "Indicator flat close",
        },
        indent=2,
    )
    sample_short = json.dumps(
        {
            "strategy_id": sid,
            "symbol": "ETHUSDT",
            "exchange": "BINANCE",
            "timeframe": "15m",
            "action": "SHORT",
            "strategy_order_price": 3450.00,
            "quantity": 0.25,
            "signal_id": "ETH_SHORT_TEST_001",
            "comment": "Bearish breakdown",
        },
        indent=2,
    )
    sample_cover = json.dumps(
        {
            "strategy_id": sid,
            "symbol": "ETHUSDT",
            "exchange": "BINANCE",
            "timeframe": "15m",
            "action": "COVER",
            "strategy_order_price": 3380.00,
            "quantity": 0.25,
            "signal_id": "ETH_COVER_TEST_001",
            "comment": "Cover short at target",
        },
        indent=2,
    )

    return render(
        request,
        "webhooks/config.html",
        {
            "portfolio": portfolio,
            "config": config,
            "masked_secret": config.masked_secret(),
            "webhook_url": webhook_url,
            "strategies": strategies,
            "total_alerts": total_alerts,
            "successful_alerts": successful_alerts,
            "failed_alerts": failed_alerts,
            "last_alert": last_alert,
            "sample_buy": sample_buy,
            "sample_sell": sample_sell,
            "sample_close": sample_close,
            "sample_short": sample_short,
            "sample_cover": sample_cover,
            "pine_script_template": PINE_SCRIPT_TEMPLATE,
        },
    )


@login_required
@require_POST
def reveal_secret_view(request):
    """Return webhook secret on explicit authenticated POST request (never embedded in HTML)."""
    portfolio = request.user.get_active_portfolio()
    config, _ = TradingConfiguration.objects.get_or_create(portfolio=portfolio)
    return JsonResponse({"secret": config.webhook_secret})


@login_required
@require_POST
def regenerate_secret_view(request):
    portfolio = request.user.get_active_portfolio()
    config, _ = TradingConfiguration.objects.get_or_create(portfolio=portfolio)
    config.webhook_secret = generate_webhook_secret()
    config.save(update_fields=["webhook_secret", "updated_at"])
    messages.success(request, "Webhook secret rotated. Update your TradingView alert headers.")
    return redirect("webhooks:config")


@login_required
@require_POST
def manual_webhook_test_view(request):
    """
    Dispatch a manual test payload through the real webhook receiver without
    exposing the secret token in HTML/JS source.
    """
    portfolio = request.user.get_active_portfolio()
    config, _ = TradingConfiguration.objects.get_or_create(portfolio=portfolio)
    raw_body = request.POST.get("payload", "").strip()
    if not raw_body and request.content_type == "application/json":
        raw_body = request.body.decode("utf-8", errors="replace")

    factory = RequestFactory()
    headers = {"HTTP_X_WEBHOOK_SECRET": config.webhook_secret}
    synthetic_req = factory.post(
        "/webhook/tradingview/",
        data=raw_body,
        content_type="application/json",
        **headers,
    )
    synthetic_req.META["REMOTE_ADDR"] = request.META.get("REMOTE_ADDR", "127.0.0.1")
    status_code, resp = process_tradingview_webhook(synthetic_req)
    return JsonResponse({"http_status": status_code, "response": resp}, status=200)
