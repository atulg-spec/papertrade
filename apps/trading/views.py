import csv
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import DurationField, ExpressionWrapper, F, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.analytics.metrics import compute_open_positions_summary, resolve_date_range
from apps.strategies.models import Strategy
from apps.trading.engine import PaperTradingEngine
from apps.trading.models import PriceSnapshot, Trade
from apps.webhooks.models import TradingSignal, WebhookLog


@login_required
def open_positions_view(request):
    portfolio = request.user.get_active_portfolio()
    open_trades = list(
        Trade.objects.filter(
            portfolio=portfolio, status__in=["OPEN", "PARTIALLY_CLOSED"]
        )
        .select_related("strategy")
        .order_by("-entry_timestamp", "-id")
    )
    summary = compute_open_positions_summary(open_trades)
    distinct_pairs = sorted({(t.symbol, t.exchange) for t in open_trades})
    recent_snapshots = PriceSnapshot.objects.all()[:10]

    return render(
        request,
        "trading/open_positions.html",
        {
            "portfolio": portfolio,
            "rows": summary["rows"],
            "total_invested": summary["total_invested"],
            "total_unrealized_pnl": summary["total_unrealized_pnl"],
            "missing_price_count": summary["missing_price_count"],
            "distinct_pairs": distinct_pairs,
            "recent_snapshots": recent_snapshots,
        },
    )


@login_required
@require_POST
def update_price_view(request):
    portfolio = request.user.get_active_portfolio()
    symbol = request.POST.get("symbol", "").strip().upper()
    exchange = request.POST.get("exchange", "BINANCE").strip().upper()
    price_str = request.POST.get("price", "").strip()

    if not symbol or not price_str:
        messages.error(request, "Symbol and price are required.")
        return redirect("trading:open_positions")

    try:
        price = Decimal(price_str)
        if price <= 0:
            raise ValueError("Price must be positive.")
    except (InvalidOperation, ValueError):
        messages.error(request, "Invalid price value.")
        return redirect("trading:open_positions")

    with transaction.atomic():
        closed = PaperTradingEngine.update_market_price(
            portfolio=portfolio,
            symbol=symbol,
            exchange=exchange,
            price=price,
            source="MANUAL",
            check_sl_tp=True,
        )

    msg = f"Updated latest price for {exchange}:{symbol} to {price}."
    if closed:
        ids = ", ".join(t.trade_id for t in closed)
        msg += f" Auto-triggered SL/TP on: {ids}."
    messages.success(request, msg)
    return redirect("trading:open_positions")


@login_required
@require_POST
def manual_close_trade_view(request, pk: int):
    portfolio = request.user.get_active_portfolio()
    trade = get_object_or_404(Trade, pk=pk, portfolio=portfolio)
    price_str = request.POST.get("exit_price", "").strip()
    qty_str = request.POST.get("quantity", "").strip()
    comments = request.POST.get("comments", "").strip()

    if not price_str:
        latest = PaperTradingEngine.get_latest_price(trade.symbol, trade.exchange)
        exit_price = latest if latest is not None else trade.entry_price
    else:
        try:
            exit_price = Decimal(price_str)
            if exit_price <= 0:
                raise ValueError()
        except (InvalidOperation, ValueError):
            messages.error(request, "Exit price must be a positive number.")
            return redirect("trading:open_positions")

    if qty_str:
        try:
            qty = Decimal(qty_str)
            if qty <= 0:
                raise ValueError()
        except (InvalidOperation, ValueError):
            messages.error(request, "Exit quantity must be a positive number.")
            return redirect("trading:open_positions")
    else:
        qty = trade.remaining_quantity

    PaperTradingEngine.update_market_price(
        portfolio=portfolio,
        symbol=trade.symbol,
        exchange=trade.exchange,
        price=exit_price,
        source="MANUAL",
        check_sl_tp=False,
    )

    action = "SELL" if trade.direction == "LONG" else "COVER"
    res = PaperTradingEngine.close_trade_slice(
        portfolio=portfolio,
        trade=trade,
        exit_price=exit_price,
        quantity=qty,
        action=action,
        signal=None,
        exit_reason="MANUAL",
        comments=comments or "Manual close from Open Positions",
    )
    if res.ok:
        messages.success(request, res.message)
    else:
        messages.error(request, res.message)
    return redirect("trading:open_positions")


@login_required
@require_POST
def update_sl_tp_view(request, pk: int):
    portfolio = request.user.get_active_portfolio()
    trade = get_object_or_404(Trade, pk=pk, portfolio=portfolio)
    sl_str = request.POST.get("stop_loss", "").strip()
    tp_str = request.POST.get("take_profit", "").strip()

    try:
        trade.initial_stop_loss = Decimal(sl_str) if sl_str else None
        trade.initial_take_profit = Decimal(tp_str) if tp_str else None
        if trade.initial_stop_loss is not None and trade.initial_stop_loss <= 0:
            raise ValueError("Stop loss must be positive.")
        if trade.initial_take_profit is not None and trade.initial_take_profit <= 0:
            raise ValueError("Take profit must be positive.")
    except (InvalidOperation, ValueError):
        messages.error(request, "Stop loss and take profit must be valid positive numbers.")
        return redirect("trading:open_positions")

    trade.save(update_fields=["initial_stop_loss", "initial_take_profit", "updated_at"])
    messages.success(request, f"Updated SL/TP levels for {trade.trade_id}.")
    return redirect("trading:open_positions")


def _filtered_trade_history(request, portfolio):
    qs = Trade.objects.filter(portfolio=portfolio).select_related("strategy")
    search = request.GET.get("q", "").strip()
    strategy_id = request.GET.get("strategy", "").strip()
    timeframe = request.GET.get("timeframe", "").strip()
    exchange = request.GET.get("exchange", "").strip()
    direction = request.GET.get("direction", "").strip()
    status = request.GET.get("status", "").strip()
    outcome = request.GET.get("outcome", "").strip()
    date_range = request.GET.get("date_range", "all").strip()
    start_date = request.GET.get("start_date", "").strip() or None
    end_date = request.GET.get("end_date", "").strip() or None
    sort = request.GET.get("sort", "-entry_timestamp").strip()

    if search:
        qs = qs.filter(
            Q(symbol__icontains=search)
            | Q(trade_id__icontains=search)
            | Q(strategy_id_snapshot__icontains=search)
        )
    if strategy_id:
        qs = qs.filter(strategy__strategy_id=strategy_id)
    if timeframe:
        qs = qs.filter(timeframe=timeframe)
    if exchange:
        qs = qs.filter(exchange=exchange.upper())
    if direction:
        qs = qs.filter(direction=direction.upper())
    if status:
        qs = qs.filter(status=status.upper())
    if outcome == "WIN":
        qs = qs.filter(status="CLOSED", net_pnl__gt=0)
    elif outcome == "LOSS":
        qs = qs.filter(status="CLOSED", net_pnl__lt=0)
    elif outcome == "BREAKEVEN":
        qs = qs.filter(status="CLOSED", net_pnl=0)

    start_dt, end_dt = resolve_date_range(date_range, start_date, end_date)
    if start_dt:
        qs = qs.filter(entry_timestamp__gte=start_dt)
    if end_dt:
        qs = qs.filter(entry_timestamp__lte=end_dt)

    if sort in ("duration", "-duration"):
        qs = qs.annotate(
            calc_duration=ExpressionWrapper(
                F("exit_timestamp") - F("entry_timestamp"),
                output_field=DurationField(),
            )
        )
        qs = qs.order_by("calc_duration" if sort == "duration" else "-calc_duration", "-id")
    elif sort in ("entry_timestamp", "-entry_timestamp", "exit_timestamp", "-exit_timestamp", "net_pnl", "-net_pnl"):
        qs = qs.order_by(sort, "-id")
    else:
        qs = qs.order_by("-entry_timestamp", "-id")

    filters = {
        "q": search,
        "strategy": strategy_id,
        "timeframe": timeframe,
        "exchange": exchange,
        "direction": direction,
        "status": status,
        "outcome": outcome,
        "date_range": date_range,
        "start_date": start_date or "",
        "end_date": end_date or "",
        "sort": sort,
    }
    return qs, filters


@login_required
def trade_history_view(request):
    portfolio = request.user.get_active_portfolio()
    qs, filters = _filtered_trade_history(request, portfolio)

    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    strategies = Strategy.objects.filter(portfolio=portfolio).order_by("strategy_id")
    exchanges = list(
        Trade.objects.filter(portfolio=portfolio)
        .values_list("exchange", flat=True)
        .distinct()
        .order_by("exchange")
    )
    timeframes = list(
        Trade.objects.filter(portfolio=portfolio)
        .values_list("timeframe", flat=True)
        .distinct()
        .order_by("timeframe")
    )

    return render(
        request,
        "trading/trade_history.html",
        {
            "page_obj": page_obj,
            "filters": filters,
            "strategies": strategies,
            "exchanges": exchanges,
            "timeframes": timeframes,
            "total_count": paginator.count,
        },
    )


@login_required
def export_trades_csv_view(request):
    portfolio = request.user.get_active_portfolio()
    qs, _ = _filtered_trade_history(request, portfolio)

    response = HttpResponse(content_type="text/csv")
    stamp = timezone.now().strftime("%Y%m%d_%H%M%S")
    response["Content-Disposition"] = f'attachment; filename="paperlab_trades_{stamp}.csv"'

    writer = csv.writer(response)
    writer.writerow(
        [
            "Trade ID",
            "Strategy ID",
            "Strategy Name",
            "Symbol",
            "Exchange",
            "Timeframe",
            "Direction",
            "Status",
            "Entry Price",
            "Entry Exec Price",
            "Entry Qty",
            "Exit Price",
            "Exit Exec Price",
            "Exit Qty",
            "Invested Capital",
            "Gross PnL",
            "Total Fees",
            "Slippage Cost",
            "Net PnL",
            "PnL %",
            "MFE",
            "MAE",
            "Entry Timestamp",
            "Exit Timestamp",
            "Holding Duration",
            "Exit Reason",
        ]
    )

    for t in qs.iterator():
        writer.writerow(
            [
                t.trade_id,
                t.strategy_id_snapshot,
                t.strategy_name_snapshot,
                t.symbol,
                t.exchange,
                t.timeframe,
                t.direction,
                t.status,
                t.entry_price,
                t.entry_execution_price,
                t.entry_quantity,
                t.exit_price or "",
                t.exit_execution_price or "",
                t.exit_quantity,
                t.invested_capital,
                t.gross_pnl,
                t.total_fees,
                t.total_slippage_cost,
                t.net_pnl,
                t.pnl_percentage,
                t.mfe,
                t.mae,
                t.entry_timestamp.isoformat(),
                t.exit_timestamp.isoformat() if t.exit_timestamp else "",
                t.holding_duration_display,
                t.exit_reason,
            ]
        )
    return response


@login_required
def trade_detail_view(request, trade_id: str):
    portfolio = request.user.get_active_portfolio()
    trade = get_object_or_404(
        Trade.objects.select_related("strategy", "entry_signal"),
        portfolio=portfolio,
        trade_id=trade_id,
    )
    executions = list(trade.executions.select_related("signal").order_by("executed_at", "id"))
    signal_ids = {ex.signal_id for ex in executions if ex.signal_id}
    if trade.entry_signal_id:
        signal_ids.add(trade.entry_signal_id)
    linked_signals = list(
        TradingSignal.objects.filter(
            Q(id__in=signal_ids) | Q(linked_trade=trade)
        ).order_by("received_timestamp")
    )
    webhook_logs = list(
        WebhookLog.objects.filter(signal__in=linked_signals).order_by("-received_at")
    )
    latest_price = PaperTradingEngine.get_latest_price(trade.symbol, trade.exchange)
    unrealized_pnl, unrealized_pct = trade.compute_unrealized_pnl(latest_price)

    return render(
        request,
        "trading/trade_detail.html",
        {
            "trade": trade,
            "executions": executions,
            "linked_signals": linked_signals,
            "webhook_logs": webhook_logs,
            "latest_price": latest_price,
            "unrealized_pnl": unrealized_pnl,
            "unrealized_pct": unrealized_pct,
        },
    )
