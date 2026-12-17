import json
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.analytics.metrics import compute_performance_analytics
from apps.strategies.forms import StrategyForm
from apps.strategies.models import Strategy
from apps.trading.models import Trade
from apps.webhooks.models import TradingSignal


@login_required
def strategy_list_view(request):
    portfolio = request.user.get_active_portfolio()
    status_filter = request.GET.get("status", "").strip()
    search = request.GET.get("q", "").strip()

    qs = Strategy.objects.filter(portfolio=portfolio)
    if status_filter:
        qs = qs.filter(status=status_filter)
    if search:
        qs = qs.filter(
            Q(strategy_id__icontains=search)
            | Q(name__icontains=search)
            | Q(indicator_name__icontains=search)
        )

    strategies = list(qs.order_by("-updated_at", "strategy_id"))
    strategy_rows = []
    for strat in strategies:
        closed_qs = Trade.objects.filter(
            portfolio=portfolio, strategy=strat, status="CLOSED"
        )
        open_count = Trade.objects.filter(
            portfolio=portfolio,
            strategy=strat,
            status__in=["OPEN", "PARTIALLY_CLOSED"],
        ).count()
        closed_count = closed_qs.count()
        wins = closed_qs.filter(net_pnl__gt=0).count()
        net_pnl = closed_qs.aggregate(total=Sum("net_pnl"))["total"] or Decimal("0")
        win_rate = round((wins / closed_count) * 100, 1) if closed_count > 0 else None
        strategy_rows.append(
            {
                "strategy": strat,
                "open_count": open_count,
                "closed_count": closed_count,
                "win_rate": win_rate,
                "net_pnl": net_pnl,
            }
        )

    return render(
        request,
        "strategies/list.html",
        {
            "strategy_rows": strategy_rows,
            "status_filter": status_filter,
            "search": search,
        },
    )


@login_required
def strategy_create_view(request):
    portfolio = request.user.get_active_portfolio()
    form = StrategyForm(request.POST or None, portfolio=portfolio)
    if request.method == "POST" and form.is_valid():
        strategy = form.save()
        messages.success(request, f"Strategy '{strategy.strategy_id}' created.")
        return redirect("strategies:detail", pk=strategy.pk)
    return render(
        request,
        "strategies/form.html",
        {"form": form, "is_edit": False},
    )


@login_required
def strategy_detail_view(request, pk: int):
    portfolio = request.user.get_active_portfolio()
    strategy = get_object_or_404(Strategy, pk=pk, portfolio=portfolio)
    perf = compute_performance_analytics(portfolio, strategy_id=strategy.strategy_id)
    recent_trades = Trade.objects.filter(
        portfolio=portfolio, strategy=strategy
    ).order_by("-entry_timestamp")[:15]
    recent_signals = TradingSignal.objects.filter(
        portfolio=portfolio, strategy=strategy
    ).order_by("-received_timestamp")[:15]

    sample_symbol = (
        strategy.supported_symbols_list()[0]
        if strategy.supported_symbols_list()
        else "BTCUSDT"
    )
    sample_payload = json.dumps(
        {
            "strategy_id": strategy.strategy_id,
            "strategy_name": strategy.name,
            "indicator": strategy.indicator_name or strategy.name,
            "symbol": sample_symbol,
            "exchange": strategy.exchange_code or "BINANCE",
            "timeframe": strategy.default_timeframe,
            "action": "BUY",
            "price": "{{close}}",
            "quantity": str(strategy.default_trade_quantity),
            "timestamp": "{{timenow}}",
            "signal_id": f"{strategy.strategy_id}_{{{{ticker}}}}_{{{{time}}}}",
            "comment": "TradingView automated alert",
        },
        indent=2,
    )

    return render(
        request,
        "strategies/detail.html",
        {
            "strategy": strategy,
            "perf": perf,
            "recent_trades": recent_trades,
            "recent_signals": recent_signals,
            "sample_payload": sample_payload,
        },
    )


@login_required
def strategy_edit_view(request, pk: int):
    portfolio = request.user.get_active_portfolio()
    strategy = get_object_or_404(Strategy, pk=pk, portfolio=portfolio)
    form = StrategyForm(request.POST or None, instance=strategy, portfolio=portfolio)
    if request.method == "POST" and form.is_valid():
        strategy = form.save()
        messages.success(request, f"Strategy '{strategy.strategy_id}' updated.")
        return redirect("strategies:detail", pk=strategy.pk)
    return render(
        request,
        "strategies/form.html",
        {"form": form, "strategy": strategy, "is_edit": True},
    )


@login_required
@require_POST
def strategy_toggle_status_view(request, pk: int):
    portfolio = request.user.get_active_portfolio()
    strategy = get_object_or_404(Strategy, pk=pk, portfolio=portfolio)
    new_status = request.POST.get("status", "").upper()
    if new_status in ("ACTIVE", "PAUSED", "ARCHIVED"):
        strategy.status = new_status
        strategy.save(update_fields=["status", "updated_at"])
        messages.success(request, f"Strategy '{strategy.strategy_id}' set to {new_status}.")
    return redirect(request.POST.get("next") or "strategies:list")


@login_required
@require_POST
def strategy_delete_view(request, pk: int):
    portfolio = request.user.get_active_portfolio()
    strategy = get_object_or_404(Strategy, pk=pk, portfolio=portfolio)
    if strategy.trades.exists():
        strategy.status = "ARCHIVED"
        strategy.save(update_fields=["status", "updated_at"])
        messages.info(
            request,
            f"Strategy '{strategy.strategy_id}' has historical trades and was archived instead of deleted.",
        )
    else:
        sid = strategy.strategy_id
        strategy.delete()
        messages.success(request, f"Strategy '{sid}' deleted.")
    return redirect("strategies:list")
