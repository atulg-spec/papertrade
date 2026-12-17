from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Iterable, Optional

from apps.accounts.models import Portfolio
from apps.analytics.metrics import compute_performance_analytics
from apps.strategies.models import Strategy
from apps.trading.models import Trade


@dataclass(frozen=True)
class OHLCVBar:
    """Standard candle bar structure for future historical OHLCV backtesting module."""

    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


class BaseHistoricalCandleBacktester(ABC):
    """
    Extension contract for future historical OHLCV candle-based backtesting.

    Webhook-based paper trading records live forward-test signals and executions.
    Future candle-replay modules should subclass this interface without mutating
    live webhook forward-test tables.
    """

    @abstractmethod
    def run_backtest(
        self,
        strategy: Strategy,
        bars: Iterable[OHLCVBar],
        initial_capital: Decimal,
    ) -> dict:
        raise NotImplementedError


def evaluate_strategies_forward_test(
    portfolio: Portfolio,
    selected_strategy_ids: Optional[list[str]] = None,
) -> dict:
    """
    Analyze and compare completed forward-testing paper trades across strategies.
    Strictly evaluates webhook-recorded forward tests (never labeled as historical backtests).
    """
    strategies = list(Strategy.objects.filter(portfolio=portfolio).order_by("strategy_id"))
    if selected_strategy_ids:
        active_strategies = [s for s in strategies if s.strategy_id in selected_strategy_ids]
    else:
        active_strategies = strategies

    comparison_rows = []
    equity_series = []

    for strat in active_strategies:
        perf = compute_performance_analytics(portfolio, strategy_id=strat.strategy_id)
        closed = list(
            Trade.objects.filter(
                portfolio=portfolio, strategy=strat, status="CLOSED"
            ).order_by("exit_timestamp", "id")
        )
        running = float(portfolio.initial_capital)
        points = [{"x": "Start", "y": round(running, 2)}]
        for t in closed:
            running += float(t.net_pnl)
            dt_lbl = (t.exit_timestamp or t.entry_timestamp).strftime("%Y-%m-%d %H:%M")
            points.append({"x": dt_lbl, "y": round(running, 2)})

        equity_series.append(
            {
                "strategy_id": strat.strategy_id,
                "name": strat.name,
                "points": points,
            }
        )

        comparison_rows.append(
            {
                "strategy": strat,
                "basic": perf["basic"],
                "advanced": perf["advanced"],
                "monthly": perf["breakdowns"]["by_monthly"],
                "trade_pnls": [round(float(t.net_pnl), 2) for t in closed],
            }
        )

    return {
        "all_strategies": strategies,
        "selected_ids": [s.strategy_id for s in active_strategies],
        "comparison_rows": comparison_rows,
        "equity_series": equity_series,
    }
