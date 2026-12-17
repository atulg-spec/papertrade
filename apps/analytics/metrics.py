from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from django.utils import timezone

from apps.accounts.models import Portfolio, TradingConfiguration
from apps.trading.engine import PaperTradingEngine
from apps.trading.models import PriceSnapshot, Trade
from apps.webhooks.models import TradingSignal


ZERO = Decimal("0.00")


def format_duration(seconds: int) -> str:
    if seconds <= 0:
        return "0s"
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def resolve_date_range(
    date_range: str,
    start_date_str: Optional[str] = None,
    end_date_str: Optional[str] = None,
) -> tuple[Optional[datetime], Optional[datetime]]:
    now = timezone.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    if date_range == "today":
        return today_start, now
    if date_range == "7d":
        return today_start - timedelta(days=6), now
    if date_range == "30d":
        return today_start - timedelta(days=29), now
    if date_range == "90d":
        return today_start - timedelta(days=89), now
    if date_range == "custom":
        start_dt = None
        end_dt = None
        if start_date_str:
            try:
                d = date.fromisoformat(start_date_str)
                start_dt = timezone.make_aware(datetime.combine(d, datetime.min.time()))
            except ValueError:
                pass
        if end_date_str:
            try:
                d = date.fromisoformat(end_date_str)
                end_dt = timezone.make_aware(datetime.combine(d, datetime.max.time()))
            except ValueError:
                pass
        return start_dt, end_dt
    return None, None


def filter_trades_queryset(
    portfolio: Portfolio,
    date_range: str = "all",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    strategy_id: Optional[str] = None,
    symbol: Optional[str] = None,
    exchange: Optional[str] = None,
    timeframe: Optional[str] = None,
):
    qs = Trade.objects.filter(portfolio=portfolio).select_related("strategy")
    start_dt, end_dt = resolve_date_range(date_range, start_date, end_date)
    if start_dt:
        qs = qs.filter(entry_timestamp__gte=start_dt)
    if end_dt:
        qs = qs.filter(entry_timestamp__lte=end_dt)
    if strategy_id:
        qs = qs.filter(strategy__strategy_id=strategy_id)
    if symbol:
        qs = qs.filter(symbol=symbol.upper())
    if exchange:
        qs = qs.filter(exchange=exchange.upper())
    if timeframe:
        qs = qs.filter(timeframe=timeframe)
    return qs


def compute_open_positions_summary(
    open_trades: list[Trade],
    stale_minutes: int = 60,
) -> dict:
    """
    Mark open positions exclusively against actual TradingView PriceSnapshots.
    Never fabricates prices; marks prices as stale when no subsequent webhook update
    was received or age exceeds `stale_minutes`.
    """
    total_invested = Decimal("0")
    total_unrealized = Decimal("0")
    has_any_price = False
    enriched = []
    missing_price_count = 0
    stale_price_count = 0
    now = timezone.now()

    snap_cache: dict[tuple[str, str], Optional[PriceSnapshot]] = {}
    for trade in open_trades:
        key = (trade.symbol, trade.exchange)
        if key not in snap_cache:
            snap_cache[key] = PaperTradingEngine.get_latest_snapshot(
                trade.symbol, trade.exchange
            )
        snap = snap_cache[key]
        latest_price = snap.price if snap else None
        latest_ts = (snap.tradingview_timestamp or snap.recorded_at) if snap else None
        source_field = snap.source_field if snap else ""

        if snap is None:
            missing_price_count += 1
            is_stale = True
            has_subsequent = False
            unrealized, unrealized_pct = None, None
        else:
            has_any_price = True
            has_subsequent = (
                (snap.signal_id is not None and snap.signal_id != trade.entry_signal_id)
                or snap.recorded_at > trade.server_received_timestamp
            )
            age_secs = (now - snap.recorded_at).total_seconds()
            is_stale = (not has_subsequent) or (age_secs > stale_minutes * 60)
            if is_stale:
                stale_price_count += 1
            unrealized, unrealized_pct = trade.compute_unrealized_pnl(latest_price)
            if unrealized is not None:
                total_unrealized += unrealized

        rem_cap = trade.remaining_invested_capital
        total_invested += rem_cap
        pos_val_current = (
            (latest_price * trade.remaining_quantity).quantize(Decimal("0.00000001"))
            if latest_price is not None
            else (trade.entry_execution_price * trade.remaining_quantity).quantize(Decimal("0.00000001"))
        )

        enriched.append(
            {
                "trade": trade,
                "latest_price": latest_price,
                "latest_price_timestamp": latest_ts,
                "latest_price_recorded_at": snap.recorded_at if snap else None,
                "latest_price_source_field": source_field,
                "has_subsequent_update": has_subsequent,
                "is_stale": is_stale,
                "unrealized_pnl": unrealized,
                "unrealized_pnl_pct": unrealized_pct,
                "remaining_invested": rem_cap,
                "current_position_value": pos_val_current,
            }
        )

    return {
        "rows": enriched,
        "total_invested": total_invested,
        "total_unrealized_pnl": total_unrealized if has_any_price else None,
        "total_unrealized_pnl_numeric": total_unrealized,
        "missing_price_count": missing_price_count,
        "stale_price_count": stale_price_count,
    }


def compute_dashboard_data(
    portfolio: Portfolio,
    date_range: str = "all",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    strategy_id: Optional[str] = None,
    symbol: Optional[str] = None,
    exchange: Optional[str] = None,
    timeframe: Optional[str] = None,
) -> dict:
    config = getattr(portfolio, "configuration", None)
    stale_minutes = config.stale_price_minutes if config else 60

    qs = filter_trades_queryset(
        portfolio=portfolio,
        date_range=date_range,
        start_date=start_date,
        end_date=end_date,
        strategy_id=strategy_id,
        symbol=symbol,
        exchange=exchange,
        timeframe=timeframe,
    )
    all_trades = list(qs.order_by("entry_timestamp", "id"))
    open_trades = [t for t in all_trades if t.status in ("OPEN", "PARTIALLY_CLOSED")]
    closed_trades = [t for t in all_trades if t.status == "CLOSED"]
    closed_sorted = sorted(
        closed_trades,
        key=lambda t: (t.exit_timestamp or t.entry_timestamp, t.id),
    )

    portfolio_open_all = list(
        Trade.objects.filter(
            portfolio=portfolio, status__in=["OPEN", "PARTIALLY_CLOSED"]
        )
    )
    open_summary_all = compute_open_positions_summary(
        portfolio_open_all, stale_minutes=stale_minutes
    )
    current_portfolio_value = (
        portfolio.available_balance
        + open_summary_all["total_invested"]
        + open_summary_all["total_unrealized_pnl_numeric"]
    )

    wins = [t for t in closed_sorted if t.net_pnl > 0]
    losses = [t for t in closed_sorted if t.net_pnl < 0]
    breakeven = [t for t in closed_sorted if t.net_pnl == 0]

    total_closed = len(closed_sorted)
    win_count = len(wins)
    loss_count = len(losses)
    win_rate = (
        (Decimal(win_count) / Decimal(total_closed) * Decimal("100"))
        if total_closed > 0
        else None
    )

    total_net_pnl = sum((t.net_pnl for t in closed_sorted), ZERO)
    gross_profit = sum((t.net_pnl for t in wins), ZERO)
    gross_loss = sum((t.net_pnl for t in losses), ZERO)

    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_pnl = sum(
        (
            t.net_pnl
            for t in closed_sorted
            if (t.exit_timestamp or t.entry_timestamp) >= today_start
        ),
        ZERO,
    )

    avg_profit = (gross_profit / Decimal(win_count)) if win_count > 0 else None
    avg_loss = (gross_loss / Decimal(loss_count)) if loss_count > 0 else None
    best_trade = max((t.net_pnl for t in closed_sorted), default=None)
    worst_trade = min((t.net_pnl for t in closed_sorted), default=None)

    if gross_loss < 0:
        profit_factor = gross_profit / abs(gross_loss)
        profit_factor_display = f"{profit_factor:.2f}"
    elif gross_profit > 0:
        profit_factor = None
        profit_factor_display = "∞"
    else:
        profit_factor = None
        profit_factor_display = "N/A"

    avg_hold_secs = (
        sum(t.holding_duration_seconds for t in closed_sorted) // total_closed
        if total_closed > 0
        else 0
    )

    kpis = {
        "total_capital": portfolio.initial_capital,
        "current_portfolio_value": current_portfolio_value,
        "available_balance": portfolio.available_balance,
        "unrealized_pnl": open_summary_all["total_unrealized_pnl"],
        "today_pnl": today_pnl,
        "total_trades": len(all_trades),
        "open_positions": len(open_trades),
        "closed_positions": total_closed,
        "winning_trades": win_count,
        "losing_trades": loss_count,
        "win_rate": win_rate,
        "total_net_pnl": total_net_pnl,
        "avg_profit_per_trade": avg_profit,
        "avg_loss_per_trade": avg_loss,
        "best_trade": best_trade,
        "worst_trade": worst_trade,
        "profit_factor": profit_factor,
        "profit_factor_display": profit_factor_display,
        "avg_holding_duration": format_duration(avg_hold_secs) if total_closed > 0 else "N/A",
    }

    base_cap = float(portfolio.initial_capital)
    running_equity = base_cap
    equity_labels = ["Start"]
    equity_values = [round(running_equity, 2)]
    cum_ret_labels = ["Start"]
    cum_ret_values = [0.0]

    daily_pnl_map: dict[str, Decimal] = defaultdict(Decimal)
    monthly_pnl_map: dict[str, Decimal] = defaultdict(Decimal)
    strategy_perf_map: dict[str, Decimal] = defaultdict(Decimal)
    symbol_perf_map: dict[str, Decimal] = defaultdict(Decimal)
    freq_map: dict[str, int] = defaultdict(int)

    for t in all_trades:
        freq_map[t.entry_timestamp.strftime("%Y-%m-%d")] += 1

    for t in closed_sorted:
        running_equity += float(t.net_pnl)
        exit_dt = t.exit_timestamp or t.entry_timestamp
        lbl = exit_dt.strftime("%m-%d %H:%M")
        equity_labels.append(lbl)
        equity_values.append(round(running_equity, 2))
        cum_ret_pct = ((running_equity - base_cap) / base_cap * 100.0) if base_cap > 0 else 0.0
        cum_ret_labels.append(lbl)
        cum_ret_values.append(round(cum_ret_pct, 2))

        daily_pnl_map[exit_dt.strftime("%Y-%m-%d")] += t.net_pnl
        monthly_pnl_map[exit_dt.strftime("%Y-%m")] += t.net_pnl
        strategy_perf_map[t.strategy_id_snapshot] += t.net_pnl
        symbol_perf_map[t.symbol] += t.net_pnl

    daily_sorted = sorted(daily_pnl_map.items())
    monthly_sorted = sorted(monthly_pnl_map.items())
    freq_sorted = sorted(freq_map.items())
    strat_sorted = sorted(strategy_perf_map.items(), key=lambda x: x[1], reverse=True)
    sym_sorted = sorted(symbol_perf_map.items(), key=lambda x: x[1], reverse=True)

    charts = {
        "equity_curve": {
            "labels": equity_labels,
            "values": equity_values,
            "initial_capital": round(base_cap, 2),
        },
        "daily_pnl": {
            "labels": [k for k, _ in daily_sorted],
            "values": [round(float(v), 2) for _, v in daily_sorted],
        },
        "monthly_pnl": {
            "labels": [k for k, _ in monthly_sorted],
            "values": [round(float(v), 2) for _, v in monthly_sorted],
        },
        "win_loss": {
            "labels": ["Winning", "Losing", "Breakeven"],
            "values": [win_count, loss_count, len(breakeven)],
        },
        "strategy_perf": {
            "labels": [k for k, _ in strat_sorted],
            "values": [round(float(v), 2) for _, v in strat_sorted],
        },
        "symbol_perf": {
            "labels": [k for k, _ in sym_sorted],
            "values": [round(float(v), 2) for _, v in sym_sorted],
        },
        "trade_frequency": {
            "labels": [k for k, _ in freq_sorted],
            "values": [v for _, v in freq_sorted],
        },
        "cumulative_returns": {
            "labels": cum_ret_labels,
            "values": cum_ret_values,
        },
    }

    recent_signals = list(
        TradingSignal.objects.filter(portfolio=portfolio)
        .select_related("linked_trade")
        .order_by("-received_timestamp", "-id")[:8]
    )

    return {
        "kpis": kpis,
        "charts": charts,
        "recent_trades": sorted(all_trades, key=lambda t: t.entry_timestamp, reverse=True)[:8],
        "recent_signals": recent_signals,
    }


def compute_performance_analytics(
    portfolio: Portfolio,
    date_range: str = "all",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    strategy_id: Optional[str] = None,
    symbol: Optional[str] = None,
    exchange: Optional[str] = None,
    timeframe: Optional[str] = None,
) -> dict:
    """Compute complete Basic, Advanced, and Breakdown metrics with insufficient-data guards."""
    qs = filter_trades_queryset(
        portfolio=portfolio,
        date_range=date_range,
        start_date=start_date,
        end_date=end_date,
        strategy_id=strategy_id,
        symbol=symbol,
        exchange=exchange,
        timeframe=timeframe,
    ).filter(status="CLOSED")

    closed = sorted(
        list(qs),
        key=lambda t: (t.exit_timestamp or t.entry_timestamp, t.id),
    )

    total = len(closed)
    wins = [t for t in closed if t.net_pnl > 0]
    losses = [t for t in closed if t.net_pnl < 0]
    win_count = len(wins)
    loss_count = len(losses)

    win_rate = (Decimal(win_count) / Decimal(total) * Decimal("100")) if total > 0 else None
    loss_rate = (Decimal(loss_count) / Decimal(total) * Decimal("100")) if total > 0 else None

    net_profit = sum((t.net_pnl for t in closed), ZERO)
    gross_profit = sum((t.net_pnl for t in wins), ZERO)
    gross_loss = sum((t.net_pnl for t in losses), ZERO)

    avg_win = (gross_profit / Decimal(win_count)) if win_count > 0 else None
    avg_loss = (gross_loss / Decimal(loss_count)) if loss_count > 0 else None
    largest_win = max((t.net_pnl for t in wins), default=None)
    largest_loss = min((t.net_pnl for t in losses), default=None)

    if gross_loss < 0:
        profit_factor = gross_profit / abs(gross_loss)
        profit_factor_str = f"{profit_factor:.2f}"
    elif gross_profit > 0:
        profit_factor = None
        profit_factor_str = "∞"
    else:
        profit_factor = None
        profit_factor_str = "Insufficient data"

    expectancy = (net_profit / Decimal(total)) if total > 0 else None

    initial_cap = portfolio.initial_capital if portfolio.initial_capital > 0 else Decimal("1")
    running_equity = initial_cap
    peak_equity = initial_cap
    max_dd = Decimal("0")
    max_dd_pct = Decimal("0")

    for t in closed:
        running_equity += t.net_pnl
        if running_equity > peak_equity:
            peak_equity = running_equity
        dd = peak_equity - running_equity
        if dd > max_dd:
            max_dd = dd
        if peak_equity > 0:
            dd_pct = (dd / peak_equity) * Decimal("100")
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

    recovery_factor = (net_profit / max_dd) if max_dd > 0 else None

    cur_win_streak = 0
    cur_loss_streak = 0
    max_win_streak = 0
    max_loss_streak = 0
    for t in closed:
        if t.net_pnl > 0:
            cur_win_streak += 1
            cur_loss_streak = 0
            max_win_streak = max(max_win_streak, cur_win_streak)
        elif t.net_pnl < 0:
            cur_loss_streak += 1
            cur_win_streak = 0
            max_loss_streak = max(max_loss_streak, cur_loss_streak)
        else:
            cur_win_streak = 0
            cur_loss_streak = 0

    avg_duration_secs = (
        sum(t.holding_duration_seconds for t in closed) // total if total > 0 else 0
    )

    rr_values = [float(t.risk_reward_ratio) for t in closed if t.risk_reward_ratio is not None]
    if rr_values:
        avg_rr = Decimal(str(round(sum(rr_values) / len(rr_values), 2)))
        avg_rr_note = "Planned R:R from SL/TP"
    elif avg_win is not None and avg_loss is not None and avg_loss < 0:
        avg_rr = avg_win / abs(avg_loss)
        avg_rr_note = "Realized payoff ratio (Avg Win / |Avg Loss|)"
    else:
        avg_rr = None
        avg_rr_note = "Insufficient data"

    return_on_capital_pct = (net_profit / initial_cap) * Decimal("100") if total > 0 else None

    daily_pnl = defaultdict(Decimal)
    for t in closed:
        d = (t.exit_timestamp or t.entry_timestamp).date()
        daily_pnl[d] += t.net_pnl

    sharpe_ratio = None
    sharpe_note = "Requires ≥ 5 trading days"
    sortino_ratio = None
    sortino_note = "Requires ≥ 5 trading days & ≥ 2 negative days"
    annualized_return_pct = None
    annualized_note = "Requires ≥ 30 calendar days observation"
    calmar_ratio = None
    calmar_note = "Requires ≥ 30 days & drawdown > 0"

    if len(daily_pnl) >= 5:
        sorted_days = sorted(daily_pnl.items())
        daily_rets = []
        eq = float(initial_cap)
        for _, pnl in sorted_days:
            if eq > 0:
                daily_rets.append(float(pnl) / eq)
            eq += float(pnl)

        if len(daily_rets) >= 5:
            mean_r = sum(daily_rets) / len(daily_rets)
            var_r = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
            std_r = math.sqrt(var_r)
            if std_r > 0:
                sharpe_ratio = round((mean_r / std_r) * math.sqrt(252), 2)
                sharpe_note = f"Annualized over {len(daily_rets)} active days (Rf=0)"
            else:
                sharpe_note = "Zero return volatility"

            downside = [min(0.0, r) for r in daily_rets]
            neg_days = [r for r in daily_rets if r < 0]
            if len(neg_days) >= 2:
                down_var = sum(r ** 2 for r in downside) / len(downside)
                down_std = math.sqrt(down_var)
                if down_std > 0:
                    sortino_ratio = round((mean_r / down_std) * math.sqrt(252), 2)
                    sortino_note = f"Annualized downside deviation ({len(neg_days)} loss days)"

    if total >= 2:
        first_dt = closed[0].entry_timestamp
        last_dt = closed[-1].exit_timestamp or closed[-1].entry_timestamp
        obs_days = max(1, (last_dt.date() - first_dt.date()).days)
        if obs_days >= 30:
            total_ret_dec = float(net_profit / initial_cap)
            if total_ret_dec > -1.0:
                ann = ((1.0 + total_ret_dec) ** (365.0 / obs_days) - 1.0) * 100.0
                annualized_return_pct = round(ann, 2)
                annualized_note = f"Compounded over {obs_days} observation days"
                if max_dd_pct > 0:
                    calmar_ratio = round(ann / float(max_dd_pct), 2)
                    calmar_note = "Annualized Return / Max Drawdown %"
        else:
            annualized_note = f"Only {obs_days} days observed (min 30 days)"
            calmar_note = f"Only {obs_days} days observed (min 30 days)"

    def build_breakdown(group_fn):
        buckets = defaultdict(list)
        for t in closed:
            buckets[group_fn(t)].append(t)
        rows = []
        for label, items in buckets.items():
            cnt = len(items)
            w = sum(1 for x in items if x.net_pnl > 0)
            l = sum(1 for x in items if x.net_pnl < 0)
            net = sum((x.net_pnl for x in items), ZERO)
            gp = sum((x.net_pnl for x in items if x.net_pnl > 0), ZERO)
            gl = sum((x.net_pnl for x in items if x.net_pnl < 0), ZERO)
            pf = f"{(gp / abs(gl)):.2f}" if gl < 0 else ("∞" if gp > 0 else "N/A")
            wr = round(w / cnt * 100, 1) if cnt > 0 else 0.0
            rows.append(
                {
                    "label": label,
                    "trades": cnt,
                    "wins": w,
                    "losses": l,
                    "win_rate": wr,
                    "net_pnl": net,
                    "profit_factor": pf,
                }
            )
        return sorted(rows, key=lambda r: r["net_pnl"], reverse=True)

    weekday_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    by_weekday = build_breakdown(lambda t: weekday_names[t.entry_timestamp.weekday()])
    by_hour = build_breakdown(lambda t: f"{t.entry_timestamp.hour:02d}:00")
    by_hour = sorted(by_hour, key=lambda r: r["label"])
    by_monthly = sorted(
        build_breakdown(lambda t: (t.exit_timestamp or t.entry_timestamp).strftime("%Y-%m")),
        key=lambda r: r["label"],
        reverse=True,
    )
    by_quarterly = sorted(
        build_breakdown(
            lambda t: f"{(t.exit_timestamp or t.entry_timestamp).year}-Q{((t.exit_timestamp or t.entry_timestamp).month - 1) // 3 + 1}"
        ),
        key=lambda r: r["label"],
        reverse=True,
    )

    return {
        "has_data": total > 0,
        "basic": {
            "total_trades": total,
            "winning_trades": win_count,
            "losing_trades": loss_count,
            "win_rate": win_rate,
            "loss_rate": loss_rate,
            "net_profit": net_profit,
            "gross_profit": gross_profit,
            "gross_loss": gross_loss,
            "avg_winning_trade": avg_win,
            "avg_losing_trade": avg_loss,
            "largest_winning_trade": largest_win,
            "largest_losing_trade": largest_loss,
            "profit_factor_str": profit_factor_str,
            "expectancy_per_trade": expectancy,
        },
        "advanced": {
            "max_drawdown": max_dd,
            "max_drawdown_pct": max_dd_pct,
            "recovery_factor": recovery_factor,
            "sharpe_ratio": sharpe_ratio,
            "sharpe_note": sharpe_note,
            "sortino_ratio": sortino_ratio,
            "sortino_note": sortino_note,
            "calmar_ratio": calmar_ratio,
            "calmar_note": calmar_note,
            "avg_risk_reward_ratio": avg_rr,
            "avg_rr_note": avg_rr_note,
            "avg_trade_duration": format_duration(avg_duration_secs) if total > 0 else "Insufficient data",
            "current_win_streak": cur_win_streak,
            "current_loss_streak": cur_loss_streak,
            "longest_win_streak": max_win_streak,
            "longest_loss_streak": max_loss_streak,
            "return_on_capital_pct": return_on_capital_pct,
            "annualized_return_pct": annualized_return_pct,
            "annualized_note": annualized_note,
        },
        "breakdowns": {
            "by_strategy": build_breakdown(lambda t: f"{t.strategy_id_snapshot} ({t.strategy_name_snapshot})"),
            "by_symbol": build_breakdown(lambda t: t.symbol),
            "by_timeframe": build_breakdown(lambda t: t.timeframe),
            "by_direction": build_breakdown(lambda t: t.direction),
            "by_weekday": by_weekday,
            "by_hour": by_hour,
            "by_monthly": by_monthly,
            "by_quarterly": by_quarterly,
        },
    }


def compute_risk_analytics(portfolio: Portfolio) -> dict:
    """Compute live risk exposure, limits utilization, and drawdown metrics."""
    config = getattr(portfolio, "configuration", None)
    if config is None:
        config = TradingConfiguration.objects.create(portfolio=portfolio)

    open_trades = list(
        Trade.objects.filter(
            portfolio=portfolio, status__in=["OPEN", "PARTIALLY_CLOSED"]
        )
    )
    open_summary = compute_open_positions_summary(
        open_trades, stale_minutes=config.stale_price_minutes
    )
    equity = (
        portfolio.available_balance
        + open_summary["total_invested"]
        + open_summary["total_unrealized_pnl_numeric"]
    )

    all_trades = list(Trade.objects.filter(portfolio=portfolio).order_by("entry_timestamp", "id"))
    max_position_size = max((t.invested_capital for t in all_trades), default=ZERO)

    events = []
    for t in all_trades:
        events.append((t.entry_timestamp, float(t.invested_capital)))
        if t.status == "CLOSED" and t.exit_timestamp:
            events.append((t.exit_timestamp, -float(t.invested_capital)))
    events.sort(key=lambda e: e[0])
    cur_exp = 0.0
    max_exp = 0.0
    for _, delta in events:
        cur_exp += delta
        max_exp = max(max_exp, cur_exp)

    current_exposure = open_summary["total_invested"]
    utilization_pct = (
        (current_exposure / equity * Decimal("100")) if equity > 0 else ZERO
    )

    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_trades_count = Trade.objects.filter(
        portfolio=portfolio, entry_timestamp__gte=today_start
    ).count()
    today_closed = Trade.objects.filter(
        portfolio=portfolio, status="CLOSED", exit_timestamp__gte=today_start
    )
    today_pnl = sum((t.net_pnl for t in today_closed), ZERO)
    daily_loss_limit_amount = equity * (config.max_daily_loss_pct / Decimal("100"))

    perf = compute_performance_analytics(portfolio)

    return {
        "initial_capital": portfolio.initial_capital,
        "current_equity": equity,
        "available_balance": portfolio.available_balance,
        "current_exposure": current_exposure,
        "max_capital_exposure": Decimal(str(round(max_exp, 2))),
        "capital_utilization_pct": utilization_pct,
        "max_position_size": max_position_size,
        "today_pnl": today_pnl,
        "daily_loss_limit_amount": daily_loss_limit_amount,
        "max_drawdown": perf["advanced"]["max_drawdown"],
        "max_drawdown_pct": perf["advanced"]["max_drawdown_pct"],
        "risk_per_trade_pct": config.max_risk_per_trade_pct,
        "avg_risk_reward": perf["advanced"]["avg_risk_reward_ratio"],
        "daily_trades_count": today_trades_count,
        "max_daily_trades": config.max_daily_trades,
        "open_positions_count": len(open_trades),
        "max_open_positions": config.max_open_positions,
        "short_margin_pct": config.short_margin_pct,
    }
