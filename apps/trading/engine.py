from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from typing import Optional

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.models import Portfolio, TradingConfiguration
from apps.analytics.models import DailyPerformance
from apps.strategies.models import Exchange, Strategy, Symbol
from apps.trading.models import PriceSnapshot, Trade, TradeExecution


ZERO = Decimal("0.00000000")
HUNDRED = Decimal("100.00000000")
QUANT_8 = Decimal("0.00000001")
QUANT_4 = Decimal("0.0001")


def q8(val: Decimal) -> Decimal:
    return val.quantize(QUANT_8)


def q4(val: Decimal) -> Decimal:
    return val.quantize(QUANT_4)


@dataclass
class EngineResult:
    ok: bool
    status: str  # PROCESSED, REJECTED, UNMATCHED, REQUIRES_REVIEW, FAILED
    message: str
    trade: Optional[Trade] = None
    executions: list[TradeExecution] | None = None
    http_status: int = 200


class PaperTradingEngine:
    """Internal atomic paper trading engine driven strictly by TradingView webhook data."""

    @staticmethod
    def get_latest_snapshot(symbol: str, exchange: str) -> Optional[PriceSnapshot]:
        """Return the latest TradingView webhook PriceSnapshot for (symbol, exchange)."""
        snap = (
            PriceSnapshot.objects.filter(
                symbol=symbol.upper(),
                exchange=exchange.upper(),
                source="WEBHOOK",
            )
            .order_by("-recorded_at", "-id")
            .first()
        )
        if snap:
            return snap
        return (
            PriceSnapshot.objects.filter(symbol=symbol.upper(), source="WEBHOOK")
            .order_by("-recorded_at", "-id")
            .first()
        )

    @classmethod
    def get_latest_price(cls, symbol: str, exchange: str) -> Optional[Decimal]:
        snap = cls.get_latest_snapshot(symbol, exchange)
        return snap.price if snap else None

    @staticmethod
    def ensure_symbol_and_exchange(
        symbol: str, exchange_code: str, asset_class: str = "CRYPTO"
    ) -> tuple[Exchange, Symbol]:
        ex_code = (exchange_code or "BINANCE").upper()
        exchange, _ = Exchange.objects.get_or_create(
            code=ex_code,
            defaults={"name": ex_code.title(), "asset_class": asset_class},
        )
        sym, _ = Symbol.objects.get_or_create(
            ticker=symbol.upper(),
            exchange=exchange,
            defaults={"asset_class": asset_class},
        )
        return exchange, sym

    @classmethod
    def update_market_price(
        cls,
        portfolio: Portfolio,
        symbol: str,
        exchange: str,
        price: Decimal,
        source: str = "WEBHOOK",
        source_field: str = "",
        signal=None,
        tv_timestamp: Optional[datetime] = None,
        recorded_at: Optional[datetime] = None,
        check_sl_tp: bool = True,
    ) -> list[Trade]:
        """Record a TradingView PriceSnapshot and update MFE/MAE (and SL/TP triggers if enabled)."""
        sym_upper = symbol.upper()
        ex_upper = (exchange or "BINANCE").upper()
        ts = recorded_at or timezone.now()
        _, sym_obj = cls.ensure_symbol_and_exchange(sym_upper, ex_upper)

        PriceSnapshot.objects.create(
            symbol=sym_upper,
            exchange=ex_upper,
            symbol_ref=sym_obj,
            signal=signal,
            price=q8(price),
            source="WEBHOOK",
            source_field=source_field,
            tradingview_timestamp=tv_timestamp,
            recorded_at=ts,
        )

        config = getattr(portfolio, "configuration", None)
        auto_sl_tp = config.auto_trigger_sl_tp if config else True
        closed_by_trigger: list[Trade] = []

        open_trades = list(
            Trade.objects.select_for_update()
            .filter(
                portfolio=portfolio,
                symbol=sym_upper,
                status__in=["OPEN", "PARTIALLY_CLOSED"],
            )
            .order_by("entry_timestamp", "id")
        )

        for trade in open_trades:
            trade.update_excursion(price)
            trade.save(
                update_fields=[
                    "highest_price_seen",
                    "lowest_price_seen",
                    "mfe",
                    "mae",
                    "updated_at",
                ]
            )

            if check_sl_tp and auto_sl_tp:
                trigger_reason = None
                if trade.direction == "LONG":
                    if trade.initial_stop_loss and price <= trade.initial_stop_loss:
                        trigger_reason = "STOP_LOSS"
                    elif trade.initial_take_profit and price >= trade.initial_take_profit:
                        trigger_reason = "TAKE_PROFIT"
                else:
                    if trade.initial_stop_loss and price >= trade.initial_stop_loss:
                        trigger_reason = "STOP_LOSS"
                    elif trade.initial_take_profit and price <= trade.initial_take_profit:
                        trigger_reason = "TAKE_PROFIT"

                if trigger_reason:
                    res = cls.close_trade_slice(
                        portfolio=portfolio,
                        trade=trade,
                        exit_price=price,
                        quantity=trade.remaining_quantity,
                        action="SELL" if trade.direction == "LONG" else "COVER",
                        signal=signal,
                        exit_reason=trigger_reason,
                        comments=f"Auto-triggered {trigger_reason} at TradingView price {price}",
                        executed_at=ts,
                        tv_timestamp=tv_timestamp,
                        price_source_field=source_field or "webhook_price",
                        execution_policy="SL_TP_TRIGGER",
                    )
                    if res.ok and res.trade:
                        closed_by_trigger.append(res.trade)

        return closed_by_trigger

    @staticmethod
    def compute_portfolio_equity(portfolio: Portfolio) -> Decimal:
        """Total equity = available_balance + remaining invested capital of open positions."""
        open_trades = Trade.objects.filter(
            portfolio=portfolio, status__in=["OPEN", "PARTIALLY_CLOSED"]
        )
        locked = sum((t.remaining_invested_capital for t in open_trades), Decimal("0"))
        return q8(portfolio.available_balance + locked)

    @classmethod
    def resolve_quantity(
        cls,
        portfolio: Portfolio,
        strategy: Strategy,
        config: TradingConfiguration,
        execution_price: Decimal,
        requested_qty: Optional[Decimal],
    ) -> Decimal:
        if requested_qty is not None and requested_qty > 0:
            return q8(requested_qty)

        method = strategy.position_sizing_method or config.default_position_sizing
        if method == "FIXED_QUANTITY":
            qty = strategy.default_trade_quantity or config.default_trade_quantity
            return q8(qty)
        if method == "FIXED_CAPITAL":
            cap = strategy.default_capital_allocation or config.default_capital_allocation
            if execution_price <= 0:
                return ZERO
            return (cap / execution_price).quantize(QUANT_8, rounding=ROUND_DOWN)
        if method == "PERCENT_CAPITAL":
            equity = cls.compute_portfolio_equity(portfolio)
            pct = strategy.default_capital_allocation or Decimal("10")
            cap = equity * (pct / HUNDRED)
            if execution_price <= 0:
                return ZERO
            return (cap / execution_price).quantize(QUANT_8, rounding=ROUND_DOWN)
        return q8(config.default_trade_quantity)

    @classmethod
    def check_risk_limits(
        cls,
        portfolio: Portfolio,
        strategy: Strategy,
        config: TradingConfiguration,
        direction: str,
        symbol: str,
        required_capital: Decimal,
        entry_fees: Decimal,
        execution_price: Decimal,
        quantity: Decimal,
        stop_loss_price: Optional[Decimal],
        event_time: datetime,
    ) -> tuple[bool, str]:
        if strategy.status != "ACTIVE":
            return False, f"Strategy '{strategy.strategy_id}' is {strategy.status} and not accepting entries."

        if not strategy.supports_direction(direction):
            return False, f"Strategy '{strategy.strategy_id}' only allows {strategy.direction} trades."

        if not strategy.supports_symbol(symbol):
            return False, f"Symbol '{symbol}' is not in strategy '{strategy.strategy_id}' supported symbols."

        if quantity <= 0:
            return False, "Computed trade quantity must be greater than zero."

        total_needed = required_capital + entry_fees
        if portfolio.available_balance < total_needed:
            return (
                False,
                f"Insufficient virtual balance: required {total_needed:.2f}, available {portfolio.available_balance:.2f}.",
            )

        open_qs = Trade.objects.filter(
            portfolio=portfolio, status__in=["OPEN", "PARTIALLY_CLOSED"]
        )
        if open_qs.count() >= config.max_open_positions:
            return False, f"Portfolio max open positions limit ({config.max_open_positions}) reached."

        if open_qs.filter(strategy=strategy).count() >= strategy.max_open_positions:
            return False, f"Strategy max open positions limit ({strategy.max_open_positions}) reached."

        day_start = event_time.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timezone.timedelta(days=1)

        daily_portfolio_trades = Trade.objects.filter(
            portfolio=portfolio,
            entry_timestamp__gte=day_start,
            entry_timestamp__lt=day_end,
        ).count()
        if daily_portfolio_trades >= config.max_daily_trades:
            return False, f"Portfolio max daily trades limit ({config.max_daily_trades}) reached."

        daily_strategy_trades = Trade.objects.filter(
            portfolio=portfolio,
            strategy=strategy,
            entry_timestamp__gte=day_start,
            entry_timestamp__lt=day_end,
        ).count()
        if daily_strategy_trades >= strategy.max_daily_trades:
            return False, f"Strategy max daily trades limit ({strategy.max_daily_trades}) reached."

        today_pnl = (
            Trade.objects.filter(
                portfolio=portfolio,
                status="CLOSED",
                exit_timestamp__gte=day_start,
                exit_timestamp__lt=day_end,
            ).aggregate(total=Sum("net_pnl"))["total"]
            or ZERO
        )
        equity = cls.compute_portfolio_equity(portfolio)
        if config.max_daily_loss_pct > 0 and equity > 0:
            max_loss_amount = equity * (config.max_daily_loss_pct / HUNDRED)
            if today_pnl < 0 and abs(today_pnl) >= max_loss_amount:
                return (
                    False,
                    f"Portfolio max daily loss limit ({config.max_daily_loss_pct}% = {max_loss_amount:.2f}) reached.",
                )

        if config.max_risk_per_trade_pct > 0 and equity > 0:
            max_risk_amount = equity * (config.max_risk_per_trade_pct / HUNDRED)
            if stop_loss_price is not None and stop_loss_price > 0:
                trade_risk = abs(execution_price - stop_loss_price) * quantity
                if trade_risk > max_risk_amount:
                    return (
                        False,
                        f"Trade risk ({trade_risk:.2f}) exceeds max risk per trade ({max_risk_amount:.2f}).",
                    )

        return True, ""

    @classmethod
    def open_position(
        cls,
        portfolio: Portfolio,
        strategy: Strategy,
        symbol: str,
        exchange: str,
        timeframe: str,
        direction: str,
        price: Decimal,
        requested_qty: Optional[Decimal] = None,
        action: str = "BUY",
        signal=None,
        signal_id: str = "",
        order_type: str = "MARKET",
        stop_loss_override: Optional[Decimal] = None,
        take_profit_override: Optional[Decimal] = None,
        comments: str = "",
        tv_timestamp: Optional[datetime] = None,
        received_timestamp: Optional[datetime] = None,
        price_source_field: str = "",
        execution_policy: str = "",
        signal_price_val: Optional[Decimal] = None,
        candle_close_val: Optional[Decimal] = None,
        strategy_fill_val: Optional[Decimal] = None,
        indicator_values: Optional[dict] = None,
        risk_parameters: Optional[dict] = None,
        custom_parameters: Optional[dict] = None,
        raw_payload: Optional[dict] = None,
    ) -> EngineResult:
        """Open a LONG or SHORT paper position atomically with full TradingView provenance."""
        with transaction.atomic():
            portfolio = Portfolio.objects.select_for_update().get(pk=portfolio.pk)
            config = getattr(portfolio, "configuration", None)
            if config is None:
                config = TradingConfiguration.objects.create(portfolio=portfolio)

            sym_upper = symbol.upper()
            ex_upper = (exchange or strategy.exchange_code or "BINANCE").upper()
            now_ts = received_timestamp or timezone.now()
            entry_ts = tv_timestamp or now_ts
            actual_tv_ts = (
                signal.tradingview_timestamp
                if signal is not None
                else tv_timestamp
            )

            if strategy.close_on_opposite_signal:
                opposite_dir = "SHORT" if direction == "LONG" else "LONG"
                opposite_open = list(
                    Trade.objects.select_for_update()
                    .filter(
                        portfolio=portfolio,
                        strategy=strategy,
                        symbol=sym_upper,
                        direction=opposite_dir,
                        status__in=["OPEN", "PARTIALLY_CLOSED"],
                    )
                    .order_by("entry_timestamp", "id")
                )
                for opp_trade in opposite_open:
                    cls.close_trade_slice(
                        portfolio=portfolio,
                        trade=opp_trade,
                        exit_price=price,
                        quantity=opp_trade.remaining_quantity,
                        action=action,
                        signal=signal,
                        exit_reason="REVERSAL",
                        order_type=order_type,
                        comments=f"Closed on opposite {action} signal",
                        executed_at=entry_ts,
                        tv_timestamp=actual_tv_ts,
                        price_source_field=price_source_field,
                        execution_policy=execution_policy,
                        signal_price_val=signal_price_val,
                        candle_close_val=candle_close_val,
                        strategy_fill_val=strategy_fill_val,
                    )
                portfolio.refresh_from_db()

            slippage_rate = (
                strategy.slippage_pct
                if strategy.slippage_pct is not None
                else config.default_slippage_pct
            ) / HUNDRED
            fee_rate = (
                strategy.commission_pct
                if strategy.commission_pct is not None
                else config.default_commission_pct
            ) / HUNDRED

            # Entry Price must be used verbatim as supplied by TradingView (never altered by system slippage math)
            exec_price = q8(price)

            quantity = cls.resolve_quantity(
                portfolio, strategy, config, exec_price, requested_qty
            )
            position_value = q8(exec_price * quantity)
            slippage_cost = q8(position_value * slippage_rate)
            margin_pct = (
                Decimal("100.0000")
                if direction == "LONG"
                else q4(config.short_margin_pct)
            )
            invested_capital = q8(position_value * (margin_pct / HUNDRED))
            entry_fees = q8(position_value * fee_rate)

            sl_pct = (
                strategy.stop_loss_pct
                if strategy.stop_loss_pct is not None
                else config.default_stop_loss_pct
            )
            tp_pct = (
                strategy.take_profit_pct
                if strategy.take_profit_pct is not None
                else config.default_take_profit_pct
            )

            stop_loss_price = stop_loss_override
            if stop_loss_price is None and sl_pct and sl_pct > 0:
                if direction == "LONG":
                    stop_loss_price = q8(exec_price * (Decimal("1") - sl_pct / HUNDRED))
                else:
                    stop_loss_price = q8(exec_price * (Decimal("1") + sl_pct / HUNDRED))

            take_profit_price = take_profit_override
            if take_profit_price is None and tp_pct and tp_pct > 0:
                if direction == "LONG":
                    take_profit_price = q8(exec_price * (Decimal("1") + tp_pct / HUNDRED))
                else:
                    take_profit_price = q8(exec_price * (Decimal("1") - tp_pct / HUNDRED))

            allowed, reason = cls.check_risk_limits(
                portfolio=portfolio,
                strategy=strategy,
                config=config,
                direction=direction,
                symbol=sym_upper,
                required_capital=invested_capital,
                entry_fees=entry_fees + slippage_cost,
                execution_price=exec_price,
                quantity=quantity,
                stop_loss_price=stop_loss_price,
                event_time=entry_ts,
            )
            if not allowed:
                return EngineResult(
                    ok=False, status="REJECTED", message=reason, http_status=422
                )

            rr_ratio = None
            if stop_loss_price and take_profit_price:
                risk_dist = abs(exec_price - stop_loss_price)
                reward_dist = abs(take_profit_price - exec_price)
                if risk_dist > 0:
                    rr_ratio = q4(reward_dist / risk_dist)

            cls.ensure_symbol_and_exchange(sym_upper, ex_upper, strategy.asset_class)

            portfolio.available_balance = q8(
                portfolio.available_balance - invested_capital - entry_fees - slippage_cost
            )
            portfolio.save(update_fields=["available_balance", "updated_at"])

            trade = Trade.objects.create(
                portfolio=portfolio,
                strategy=strategy,
                strategy_id_snapshot=strategy.strategy_id,
                strategy_name_snapshot=strategy.name,
                signal_id=signal_id,
                entry_signal=signal,
                symbol=sym_upper,
                exchange=ex_upper,
                asset_class=strategy.asset_class,
                timeframe=timeframe or strategy.default_timeframe,
                direction=direction,
                entry_price=q8(price),
                entry_quantity=quantity,
                remaining_quantity=quantity,
                entry_timestamp=entry_ts,
                entry_signal_type=action,
                entry_order_type=order_type or "MARKET",
                entry_execution_price=exec_price,
                entry_price_source=price_source_field,
                entry_execution_policy=execution_policy,
                entry_signal_price=q8(signal_price_val) if signal_price_val is not None else None,
                entry_candle_close_price=q8(candle_close_val) if candle_close_val is not None else None,
                entry_strategy_fill_price=q8(strategy_fill_val) if strategy_fill_val is not None else None,
                entry_fees=entry_fees,
                entry_slippage=slippage_cost,
                initial_stop_loss=stop_loss_price,
                initial_take_profit=take_profit_price,
                entry_comments=comments,
                invested_capital=invested_capital,
                position_value=position_value,
                margin_pct_used=margin_pct,
                total_fees=entry_fees,
                total_slippage_cost=slippage_cost,
                risk_reward_ratio=rr_ratio,
                highest_price_seen=exec_price,
                lowest_price_seen=exec_price,
                indicator_values=indicator_values or {},
                risk_parameters=risk_parameters or {},
                custom_parameters=custom_parameters or {},
                status="OPEN",
                tradingview_alert_timestamp=actual_tv_ts,
                server_received_timestamp=now_ts,
                processing_status="PROCESSED",
                raw_webhook_payload=raw_payload or {},
            )

            execution = TradeExecution.objects.create(
                trade=trade,
                signal=signal,
                execution_type="ENTRY",
                action=action,
                price=q8(price),
                execution_price=exec_price,
                price_source_field=price_source_field,
                execution_policy=execution_policy,
                signal_price=q8(signal_price_val) if signal_price_val is not None else None,
                candle_close_price=q8(candle_close_val) if candle_close_val is not None else None,
                strategy_fill_price=q8(strategy_fill_val) if strategy_fill_val is not None else None,
                quantity=quantity,
                fees=entry_fees,
                slippage_cost=slippage_cost,
                invested_capital_delta=invested_capital,
                notes=comments or f"Opened {direction} position ({price_source_field or 'webhook'})",
                tradingview_timestamp=actual_tv_ts,
                executed_at=entry_ts,
            )

            cls._update_daily_performance_on_open(portfolio, strategy, entry_ts.date())

            return EngineResult(
                ok=True,
                status="PROCESSED",
                message=f"Opened {direction} trade {trade.trade_id} ({quantity} {sym_upper} @ {exec_price} via {price_source_field or 'webhook'}).",
                trade=trade,
                executions=[execution],
                http_status=201,
            )

    @classmethod
    def close_position(
        cls,
        portfolio: Portfolio,
        strategy: Optional[Strategy],
        symbol: str,
        action: str,
        exit_price: Decimal,
        requested_qty: Optional[Decimal] = None,
        signal=None,
        exit_reason: str = "SIGNAL",
        order_type: str = "MARKET",
        comments: str = "",
        tv_timestamp: Optional[datetime] = None,
        received_timestamp: Optional[datetime] = None,
        market_position: str = "",
        previous_market_position: str = "",
        price_source_field: str = "",
        execution_policy: str = "",
        signal_price_val: Optional[Decimal] = None,
        candle_close_val: Optional[Decimal] = None,
        strategy_fill_val: Optional[Decimal] = None,
    ) -> EngineResult:
        """Close or partially close matching open positions FIFO."""
        with transaction.atomic():
            portfolio = Portfolio.objects.select_for_update().get(pk=portfolio.pk)
            sym_upper = symbol.upper()
            exec_time = tv_timestamp or received_timestamp or timezone.now()
            actual_tv_ts = (
                signal.tradingview_timestamp
                if signal is not None
                else tv_timestamp
            )

            qs = Trade.objects.select_for_update().filter(
                portfolio=portfolio,
                symbol=sym_upper,
                status__in=["OPEN", "PARTIALLY_CLOSED"],
            )
            if strategy is not None:
                qs = qs.filter(strategy=strategy)

            if action == "SELL":
                qs = qs.filter(direction="LONG")
            elif action == "COVER":
                qs = qs.filter(direction="SHORT")
            elif action == "CLOSE":
                prev = (previous_market_position or "").lower()
                if prev == "long":
                    qs = qs.filter(direction="LONG")
                elif prev == "short":
                    qs = qs.filter(direction="SHORT")

            open_trades = list(qs.order_by("entry_timestamp", "id"))
            if not open_trades:
                return EngineResult(
                    ok=False,
                    status="UNMATCHED",
                    message=f"No open matching position found for {action} {sym_upper}.",
                    http_status=422,
                )

            executions: list[TradeExecution] = []
            last_trade: Optional[Trade] = None

            if requested_qty is None or requested_qty <= 0:
                target = open_trades[0]
                return cls.close_trade_slice(
                    portfolio=portfolio,
                    trade=target,
                    exit_price=exit_price,
                    quantity=target.remaining_quantity,
                    action=action,
                    signal=signal,
                    exit_reason=exit_reason,
                    order_type=order_type,
                    comments=comments,
                    executed_at=exec_time,
                    tv_timestamp=actual_tv_ts,
                    price_source_field=price_source_field,
                    execution_policy=execution_policy,
                    signal_price_val=signal_price_val,
                    candle_close_val=candle_close_val,
                    strategy_fill_val=strategy_fill_val,
                )

            qty_to_close = q8(requested_qty)
            for trade in open_trades:
                if qty_to_close <= 0:
                    break
                slice_qty = min(qty_to_close, trade.remaining_quantity)
                res = cls.close_trade_slice(
                    portfolio=portfolio,
                    trade=trade,
                    exit_price=exit_price,
                    quantity=slice_qty,
                    action=action,
                    signal=signal,
                    exit_reason=exit_reason,
                    order_type=order_type,
                    comments=comments,
                    executed_at=exec_time,
                    tv_timestamp=actual_tv_ts,
                    price_source_field=price_source_field,
                    execution_policy=execution_policy,
                    signal_price_val=signal_price_val,
                    candle_close_val=candle_close_val,
                    strategy_fill_val=strategy_fill_val,
                )
                if res.executions:
                    executions.extend(res.executions)
                last_trade = res.trade
                qty_to_close = q8(qty_to_close - slice_qty)

            status_msg = (
                f"Executed {action} on {sym_upper} (closed {requested_qty - qty_to_close} @ {exit_price} via {price_source_field or 'webhook'})."
            )
            return EngineResult(
                ok=True,
                status="PROCESSED",
                message=status_msg,
                trade=last_trade,
                executions=executions,
                http_status=200,
            )

    @classmethod
    def close_trade_slice(
        cls,
        portfolio: Portfolio,
        trade: Trade,
        exit_price: Decimal,
        quantity: Decimal,
        action: str = "SELL",
        signal=None,
        exit_reason: str = "SIGNAL",
        order_type: str = "MARKET",
        comments: str = "",
        executed_at: Optional[datetime] = None,
        tv_timestamp: Optional[datetime] = None,
        price_source_field: str = "",
        execution_policy: str = "",
        signal_price_val: Optional[Decimal] = None,
        candle_close_val: Optional[Decimal] = None,
        strategy_fill_val: Optional[Decimal] = None,
    ) -> EngineResult:
        """Close `quantity` of a specific open/partially_closed Trade atomically."""
        with transaction.atomic():
            portfolio = Portfolio.objects.select_for_update().get(pk=portfolio.pk)
            trade = Trade.objects.select_for_update().get(pk=trade.pk)
            config = getattr(portfolio, "configuration", None)
            if config is None:
                config = TradingConfiguration.objects.create(portfolio=portfolio)

            if trade.status not in ("OPEN", "PARTIALLY_CLOSED") or trade.remaining_quantity <= 0:
                return EngineResult(
                    ok=False,
                    status="UNMATCHED",
                    message=f"Trade {trade.trade_id} is already closed.",
                    http_status=422,
                )

            q_exit = min(q8(quantity), trade.remaining_quantity)
            if q_exit <= 0:
                return EngineResult(
                    ok=False,
                    status="INVALID",
                    message="Exit quantity must be greater than zero.",
                    http_status=400,
                )

            strategy = trade.strategy
            slippage_rate = (
                strategy.slippage_pct
                if strategy.slippage_pct is not None
                else config.default_slippage_pct
            ) / HUNDRED
            fee_rate = (
                strategy.commission_pct
                if strategy.commission_pct is not None
                else config.default_commission_pct
            ) / HUNDRED

            # Exit Price must be used verbatim as supplied by TradingView for realized P&L
            exit_exec = q8(exit_price)
            if trade.direction == "LONG":
                slice_gross = q8((exit_exec - trade.entry_execution_price) * q_exit)
            else:
                slice_gross = q8((trade.entry_execution_price - exit_exec) * q_exit)

            exit_notional = q8(exit_exec * q_exit)
            slice_slippage = q8(exit_notional * slippage_rate)
            slice_exit_fee = q8(exit_notional * fee_rate)

            entry_fee_portion = q8(trade.entry_fees * (q_exit / trade.entry_quantity))
            entry_slippage_portion = q8(trade.entry_slippage * (q_exit / trade.entry_quantity))
            slice_net = q8(
                slice_gross
                - entry_fee_portion
                - slice_exit_fee
                - entry_slippage_portion
                - slice_slippage
            )
            invested_released = q8(trade.invested_capital * (q_exit / trade.entry_quantity))

            exec_time = executed_at or timezone.now()
            actual_tv_ts = (
                signal.tradingview_timestamp
                if signal is not None
                else tv_timestamp
            )

            portfolio.available_balance = q8(
                portfolio.available_balance
                + invested_released
                + slice_gross
                - slice_exit_fee
                - slice_slippage
            )
            portfolio.realized_pnl = q8(portfolio.realized_pnl + slice_net)
            portfolio.save(update_fields=["available_balance", "realized_pnl", "updated_at"])

            prev_exit_qty = trade.exit_quantity
            new_exit_qty = q8(prev_exit_qty + q_exit)
            if new_exit_qty > 0:
                prev_raw_total = (trade.exit_price or ZERO) * prev_exit_qty
                prev_exec_total = (trade.exit_execution_price or ZERO) * prev_exit_qty
                trade.exit_price = q8((prev_raw_total + q8(exit_price) * q_exit) / new_exit_qty)
                trade.exit_execution_price = q8(
                    (prev_exec_total + exit_exec * q_exit) / new_exit_qty
                )

            trade.exit_quantity = new_exit_qty
            trade.remaining_quantity = q8(trade.remaining_quantity - q_exit)
            trade.exit_fees = q8(trade.exit_fees + slice_exit_fee)
            trade.exit_slippage = q8(trade.exit_slippage + slice_slippage)
            trade.total_fees = q8(trade.entry_fees + trade.exit_fees)
            trade.total_slippage_cost = q8(trade.entry_slippage + trade.exit_slippage)
            trade.gross_pnl = q8(trade.gross_pnl + slice_gross)
            trade.net_pnl = q8(trade.net_pnl + slice_net)
            trade.exit_signal_type = action
            trade.exit_order_type = order_type or "MARKET"
            trade.exit_reason = exit_reason
            trade.exit_price_source = price_source_field or trade.exit_price_source
            trade.exit_execution_policy = execution_policy or trade.exit_execution_policy
            if signal_price_val is not None:
                trade.exit_signal_price = q8(signal_price_val)
            if candle_close_val is not None:
                trade.exit_candle_close_price = q8(candle_close_val)
            if strategy_fill_val is not None:
                trade.exit_strategy_fill_price = q8(strategy_fill_val)

            if comments:
                trade.exit_comments = (
                    f"{trade.exit_comments}\n{comments}".strip()
                    if trade.exit_comments
                    else comments
                )
            trade.exit_timestamp = exec_time
            trade.update_excursion(exit_exec)

            # Merge any new indicator / custom fields from exit signal if present
            if signal is not None:
                if signal.indicator_values:
                    merged_ind = dict(trade.indicator_values or {})
                    merged_ind["exit_signal_indicators"] = signal.indicator_values
                    trade.indicator_values = merged_ind
                if signal.custom_parameters:
                    merged_cust = dict(trade.custom_parameters or {})
                    merged_cust["exit_custom_parameters"] = signal.custom_parameters
                    trade.custom_parameters = merged_cust

            exited_capital_basis = q8(
                trade.invested_capital * (new_exit_qty / trade.entry_quantity)
            )
            if exited_capital_basis > 0:
                pct = q4((trade.net_pnl / exited_capital_basis) * Decimal("100"))
                trade.pnl_percentage = pct
                trade.return_on_invested_capital = pct

            if trade.remaining_quantity <= 0:
                trade.remaining_quantity = ZERO
                trade.status = "CLOSED"
                exec_type = "FULL_EXIT"
            else:
                trade.status = "PARTIALLY_CLOSED"
                exec_type = "PARTIAL_EXIT"

            trade.save()

            execution = TradeExecution.objects.create(
                trade=trade,
                signal=signal,
                execution_type=exec_type,
                action=action,
                price=q8(exit_price),
                execution_price=exit_exec,
                price_source_field=price_source_field,
                execution_policy=execution_policy,
                signal_price=q8(signal_price_val) if signal_price_val is not None else None,
                candle_close_price=q8(candle_close_val) if candle_close_val is not None else None,
                strategy_fill_price=q8(strategy_fill_val) if strategy_fill_val is not None else None,
                quantity=q_exit,
                fees=slice_exit_fee,
                slippage_cost=slice_slippage,
                gross_pnl=slice_gross,
                net_pnl=slice_net,
                invested_capital_delta=-invested_released,
                notes=comments or f"{exec_type} via {exit_reason}",
                tradingview_timestamp=actual_tv_ts,
                executed_at=exec_time,
            )

            cls._update_daily_performance_on_close(
                portfolio=portfolio,
                strategy=strategy,
                perf_date=exec_time.date(),
                gross_pnl=slice_gross,
                fees=entry_fee_portion + slice_exit_fee,
                net_pnl=slice_net,
                is_trade_fully_closed=(trade.status == "CLOSED"),
                trade_total_net_pnl=trade.net_pnl,
            )

            return EngineResult(
                ok=True,
                status="PROCESSED",
                message=f"{exec_type} on {trade.trade_id}: qty {q_exit} @ {exit_exec} ({price_source_field or 'webhook'}), Net P&L {slice_net:+.2f}.",
                trade=trade,
                executions=[execution],
                http_status=200,
            )

    @classmethod
    def _update_daily_performance_on_open(cls, portfolio: Portfolio, strategy: Strategy, perf_date):
        equity = cls.compute_portfolio_equity(portfolio)
        for strat in (None, strategy):
            dp, _ = DailyPerformance.objects.get_or_create(
                portfolio=portfolio,
                strategy=strat,
                date=perf_date,
                defaults={"ending_equity": equity},
            )
            dp.trades_opened += 1
            dp.ending_equity = equity
            dp.save(update_fields=["trades_opened", "ending_equity"])

    @classmethod
    def _update_daily_performance_on_close(
        cls,
        portfolio: Portfolio,
        strategy: Strategy,
        perf_date,
        gross_pnl: Decimal,
        fees: Decimal,
        net_pnl: Decimal,
        is_trade_fully_closed: bool,
        trade_total_net_pnl: Decimal = ZERO,
    ):
        equity = cls.compute_portfolio_equity(portfolio)
        for strat in (None, strategy):
            dp, _ = DailyPerformance.objects.get_or_create(
                portfolio=portfolio,
                strategy=strat,
                date=perf_date,
                defaults={"ending_equity": equity},
            )
            if is_trade_fully_closed:
                dp.trades_closed += 1
                if trade_total_net_pnl > 0:
                    dp.winning_trades += 1
                elif trade_total_net_pnl < 0:
                    dp.losing_trades += 1
            dp.gross_pnl = q8(dp.gross_pnl + gross_pnl)
            dp.total_fees = q8(dp.total_fees + fees)
            dp.net_pnl = q8(dp.net_pnl + net_pnl)
            dp.ending_equity = equity
            if portfolio.initial_capital > 0:
                dp.daily_return_pct = q4((dp.net_pnl / portfolio.initial_capital) * Decimal("100"))
            dp.save()
