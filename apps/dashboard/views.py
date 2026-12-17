from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render

from apps.analytics.metrics import compute_dashboard_data
from apps.strategies.models import Strategy
from apps.trading.models import Trade


def _extract_filter_params(request) -> dict:
    return {
        "date_range": request.GET.get("date_range", "all"),
        "start_date": request.GET.get("start_date", "").strip() or None,
        "end_date": request.GET.get("end_date", "").strip() or None,
        "strategy_id": request.GET.get("strategy", "").strip() or None,
        "symbol": request.GET.get("symbol", "").strip() or None,
        "exchange": request.GET.get("exchange", "").strip() or None,
        "timeframe": request.GET.get("timeframe", "").strip() or None,
    }


@login_required
def overview_view(request):
    portfolio = request.user.get_active_portfolio()
    filters = _extract_filter_params(request)
    data = compute_dashboard_data(portfolio, **filters)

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
        "dashboard/overview.html",
        {
            "portfolio": portfolio,
            "kpis": data["kpis"],
            "charts": data["charts"],
            "recent_trades": data["recent_trades"],
            "recent_signals": data["recent_signals"],
            "filters": filters,
            "strategies": strategies,
            "symbols": symbols,
            "exchanges": exchanges,
            "timeframes": timeframes,
        },
    )


@login_required
def dashboard_data_api(request):
    portfolio = request.user.get_active_portfolio()
    filters = _extract_filter_params(request)
    data = compute_dashboard_data(portfolio, **filters)
    kpis = data["kpis"]
    serialized_kpis = {
        k: (str(v) if v is not None else None) for k, v in kpis.items()
    }
    return JsonResponse({"kpis": serialized_kpis, "charts": data["charts"]})
