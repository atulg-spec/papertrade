import json
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from apps.accounts.models import TradingConfiguration
from apps.analytics.backtest_engine import evaluate_strategies_forward_test
from apps.analytics.forms import RiskConfigurationForm
from apps.analytics.metrics import compute_performance_analytics, compute_risk_analytics
from apps.strategies.models import Strategy
from apps.trading.models import Trade
from apps.webhooks.models import TradingSignal


@login_required
def performance_analytics_view(request):
    portfolio = request.user.get_active_portfolio()
    filters = {
        "date_range": request.GET.get("date_range", "all"),
        "start_date": request.GET.get("start_date", "").strip() or None,
        "end_date": request.GET.get("end_date", "").strip() or None,
        "strategy_id": request.GET.get("strategy", "").strip() or None,
        "symbol": request.GET.get("symbol", "").strip() or None,
        "exchange": request.GET.get("exchange", "").strip() or None,
        "timeframe": request.GET.get("timeframe", "").strip() or None,
    }
    analytics = compute_performance_analytics(portfolio, **filters)
    strategies = Strategy.objects.filter(portfolio=portfolio).order_by("strategy_id")
    symbols = list(
        Trade.objects.filter(portfolio=portfolio)
        .values_list("symbol", flat=True)
        .distinct()
        .order_by("symbol")
    )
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
        "analytics/performance.html",
        {
            "analytics": analytics,
            "filters": filters,
            "strategies": strategies,
            "symbols": symbols,
            "exchanges": exchanges,
            "timeframes": timeframes,
            "portfolio": portfolio,
        },
    )


@login_required
def risk_management_view(request):
    portfolio = request.user.get_active_portfolio()
    config, _ = TradingConfiguration.objects.get_or_create(portfolio=portfolio)

    if request.method == "POST":
        form = RiskConfigurationForm(request.POST, instance=config)
        if form.is_valid():
            new_initial = form.cleaned_data["initial_capital"]
            delta = new_initial - portfolio.initial_capital
            if delta != 0:
                portfolio.initial_capital = new_initial
                portfolio.available_balance = max(
                    Decimal("0.00000000"), portfolio.available_balance + delta
                )
                portfolio.save(
                    update_fields=["initial_capital", "available_balance", "updated_at"]
                )
            form.save()
            messages.success(request, "Risk parameters and capital limits saved.")
            return redirect("analytics:risk")
    else:
        form = RiskConfigurationForm(
            instance=config,
            initial={"initial_capital": round(portfolio.initial_capital, 2)},
        )

    risk = compute_risk_analytics(portfolio)
    rejected_signals = TradingSignal.objects.filter(
        portfolio=portfolio, processing_status="REJECTED"
    ).order_by("-received_timestamp")[:15]

    return render(
        request,
        "analytics/risk.html",
        {
            "risk": risk,
            "form": form,
            "config": config,
            "portfolio": portfolio,
            "rejected_signals": rejected_signals,
        },
    )


@login_required
def backtesting_evaluation_view(request):
    portfolio = request.user.get_active_portfolio()
    selected = [s for s in request.GET.getlist("strategies") if s.strip()]
    evaluation = evaluate_strategies_forward_test(portfolio, selected or None)

    return render(
        request,
        "analytics/backtesting.html",
        {
            "portfolio": portfolio,
            "evaluation": evaluation,
            "equity_series_json": json.dumps(evaluation["equity_series"]),
        },
    )
