import json
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.test import RequestFactory
from django.utils import timezone

from apps.accounts.models import TradingConfiguration, User
from apps.analytics.models import DailyPerformance
from apps.strategies.models import Exchange, Strategy
from apps.trading.models import PriceSnapshot, Trade
from apps.webhooks.models import TradingSignal, WebhookLog
from apps.webhooks.services import process_tradingview_webhook


class Command(BaseCommand):
    help = "Populate demonstration strategies and replay realistic TradingView webhooks through the paper engine."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="demo", help="Username to seed data for.")
        parser.add_argument("--reset", action="store_true", help="Clear existing trades/signals/strategies before seeding.")

    def handle(self, *args, **options):
        username = options["username"]
        user, created = User.objects.get_or_create(
            username=username,
            defaults={"email": f"{username}@paperlab.local", "display_timezone": "UTC", "default_currency": "USDT"},
        )
        if created:
            user.set_password("papertrade123")
            user.save()
            self.stdout.write(self.style.SUCCESS(f"Created demo user '{username}' (password: papertrade123)"))

        portfolio = user.get_active_portfolio()
        config, _ = TradingConfiguration.objects.get_or_create(portfolio=portfolio)

        if options["reset"]:
            Trade.objects.filter(portfolio=portfolio).delete()
            TradingSignal.objects.filter(portfolio=portfolio).delete()
            WebhookLog.objects.filter(portfolio=portfolio).delete()
            DailyPerformance.objects.filter(portfolio=portfolio).delete()
            PriceSnapshot.objects.all().delete()
            Strategy.objects.filter(portfolio=portfolio).delete()
            portfolio.initial_capital = Decimal("100000.00000000")
            portfolio.available_balance = Decimal("100000.00000000")
            portfolio.realized_pnl = Decimal("0.00000000")
            portfolio.save()

        binance, _ = Exchange.objects.get_or_create(code="BINANCE", defaults={"name": "Binance", "asset_class": "CRYPTO"})
        nasdaq, _ = Exchange.objects.get_or_create(code="NASDAQ", defaults={"name": "NASDAQ", "asset_class": "EQUITIES"})

        strat_specs = [
            {
                "strategy_id": "RSI_MACD_01",
                "name": "RSI + MACD Momentum",
                "description": "Captures intraday momentum shifts when RSI exits oversold/overbought zones with MACD confirmation.",
                "indicator_name": "RSI (14) + MACD (12,26,9)",
                "version": "2.1.0",
                "tradingview_script_name": "RSI_MACD_PaperLab_v2",
                "exchange": binance,
                "exchange_code": "BINANCE",
                "asset_class": "CRYPTO",
                "supported_symbols": "BTCUSDT, ETHUSDT",
                "default_timeframe": "15m",
                "direction": "BOTH",
                "position_sizing_method": "FIXED_CAPITAL",
                "default_capital_allocation": Decimal("5000.00"),
                "default_trade_quantity": Decimal("0.05"),
                "stop_loss_pct": Decimal("3.00"),
                "take_profit_pct": Decimal("6.00"),
                "commission_pct": Decimal("0.10"),
                "slippage_pct": Decimal("0.05"),
                "max_open_positions": 6,
                "max_daily_trades": 25,
            },
            {
                "strategy_id": "EMA_TREND_02",
                "name": "EMA 9/21 Trend Rider",
                "description": "Swing trend-following strategy on 1h and 4h crypto and equity pairs.",
                "indicator_name": "EMA 9 / EMA 21 Crossover",
                "version": "1.4.0",
                "tradingview_script_name": "EMA_Ribbon_Trend",
                "exchange": binance,
                "exchange_code": "BINANCE",
                "asset_class": "CRYPTO",
                "supported_symbols": "BTCUSDT, SOLUSDT, ETHUSDT",
                "default_timeframe": "1h",
                "direction": "LONG",
                "position_sizing_method": "FIXED_CAPITAL",
                "default_capital_allocation": Decimal("4000.00"),
                "default_trade_quantity": Decimal("1.00"),
                "stop_loss_pct": Decimal("4.00"),
                "take_profit_pct": Decimal("8.00"),
                "commission_pct": Decimal("0.10"),
                "slippage_pct": Decimal("0.05"),
                "max_open_positions": 5,
                "max_daily_trades": 20,
            },
            {
                "strategy_id": "VWAP_REV_03",
                "name": "VWAP Mean Reversion",
                "description": "Short-term mean reversion around anchored VWAP bands on equities and majors.",
                "indicator_name": "Anchored VWAP + Z-Score",
                "version": "1.0.2",
                "tradingview_script_name": "VWAP_Bands_Rev",
                "exchange": nasdaq,
                "exchange_code": "NASDAQ",
                "asset_class": "EQUITIES",
                "supported_symbols": "NVDA, AAPL, BTCUSDT",
                "default_timeframe": "4h",
                "direction": "BOTH",
                "position_sizing_method": "FIXED_QUANTITY",
                "default_capital_allocation": Decimal("3000.00"),
                "default_trade_quantity": Decimal("10.00"),
                "stop_loss_pct": Decimal("2.50"),
                "take_profit_pct": Decimal("5.00"),
                "commission_pct": Decimal("0.05"),
                "slippage_pct": Decimal("0.03"),
                "max_open_positions": 5,
                "max_daily_trades": 20,
            },
        ]

        for spec in strat_specs:
            Strategy.objects.get_or_create(
                portfolio=portfolio,
                strategy_id=spec["strategy_id"],
                defaults=spec,
            )

        if Trade.objects.filter(portfolio=portfolio).exists():
            self.stdout.write("Trades already exist for this portfolio (use --reset to rebuild).")
            return

        now = timezone.now()
        factory = RequestFactory()

        def send_webhook(payload: dict):
            req = factory.post(
                "/webhook/tradingview/",
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_X_WEBHOOK_SECRET=config.webhook_secret,
            )
            req.META["REMOTE_ADDR"] = "127.0.0.1"
            return process_tradingview_webhook(req)

        def ts_days_ago(days: int, hour: int = 10, minute: int = 0) -> str:
            dt = (now - timedelta(days=days)).replace(hour=hour, minute=minute, second=0, microsecond=0)
            return dt.isoformat()

        events = [
            # Trade 1: BTCUSDT Win (RSI_MACD_01) with indicator_values
            {
                "strategy_id": "RSI_MACD_01", "symbol": "BTCUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "BUY", "strategy_order_price": 62400.0, "close_price": 62385.0, "quantity": 0.1,
                "timestamp": ts_days_ago(38, 9, 15), "signal_id": "DEMO_01_BUY", "order_id": "LongEntry_01",
                "indicator_values": {"rsi": 34.2, "macd": 0.85, "ema_20": 62210.0, "atr": 310.5},
                "risk_parameters": {"stop_loss": 60500.0, "take_profit": 66100.0, "risk_reward": 1.95},
                "comment": "RSI oversold bounce",
            },
            {
                "strategy_id": "RSI_MACD_01", "symbol": "BTCUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "SELL", "strategy_order_price": 64250.0, "close_price": 64230.0, "quantity": 0.1,
                "timestamp": ts_days_ago(37, 14, 30), "signal_id": "DEMO_01_SELL", "order_id": "LongExit_01",
                "indicator_values": {"rsi": 73.1, "macd": -0.42},
                "comment": "MACD cross down",
            },

            # Trade 2: ETHUSDT Short Win
            {
                "strategy_id": "RSI_MACD_01", "symbol": "ETHUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "SHORT", "strategy_order_price": 3480.0, "close_price": 3482.5, "quantity": 1.5,
                "timestamp": ts_days_ago(32, 11, 0), "signal_id": "DEMO_02_SHORT",
                "indicator_values": {"rsi": 76.4, "ema_20": 3450.0},
                "comment": "Overbought rejection",
            },
            {
                "strategy_id": "RSI_MACD_01", "symbol": "ETHUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "COVER", "strategy_order_price": 3340.0, "quantity": 1.5,
                "timestamp": ts_days_ago(31, 16, 45), "signal_id": "DEMO_02_COVER",
                "comment": "Target reached",
            },

            # Trade 3: SOLUSDT Loss
            {
                "strategy_id": "EMA_TREND_02", "symbol": "SOLUSDT", "exchange": "BINANCE", "timeframe": "1h",
                "action": "BUY", "execution_price": 172.5, "quantity": 25.0,
                "timestamp": ts_days_ago(26, 8, 0), "signal_id": "DEMO_03_BUY",
                "indicator_values": {"ema_9": 172.1, "ema_21": 171.8, "adx": 24.6},
                "comment": "EMA 9/21 bull cross",
            },
            {
                "strategy_id": "EMA_TREND_02", "symbol": "SOLUSDT", "exchange": "BINANCE", "timeframe": "1h",
                "action": "SELL", "execution_price": 166.8, "quantity": 25.0,
                "timestamp": ts_days_ago(25, 13, 15), "signal_id": "DEMO_03_SELL",
                "comment": "Stop exit",
            },

            # Trade 4: NVDA Partial Exit -> Full Close Win
            {
                "strategy_id": "VWAP_REV_03", "symbol": "NVDA", "exchange": "NASDAQ", "timeframe": "4h",
                "action": "BUY", "strategy_order_price": 134.2, "quantity": 40.0,
                "timestamp": ts_days_ago(20, 14, 30), "signal_id": "DEMO_04_BUY",
                "indicator_values": {"vwap": 136.8, "z_score": -2.1},
                "market_session": "regular",
                "comment": "VWAP -2SD bounce",
            },
            {
                "strategy_id": "VWAP_REV_03", "symbol": "NVDA", "exchange": "NASDAQ", "timeframe": "4h",
                "action": "SELL", "strategy_order_price": 139.0, "quantity": 20.0,
                "timestamp": ts_days_ago(18, 15, 0), "signal_id": "DEMO_04_PARTIAL",
                "comment": "Scale out 50% at VWAP",
            },
            {
                "strategy_id": "VWAP_REV_03", "symbol": "NVDA", "exchange": "NASDAQ", "timeframe": "4h",
                "action": "CLOSE", "execution_price": 142.4, "quantity": 20.0,
                "timestamp": ts_days_ago(17, 19, 30), "signal_id": "DEMO_04_CLOSE",
                "comment": "Final target hit",
            },

            # Trade 5: BTCUSDT Loss
            {
                "strategy_id": "RSI_MACD_01", "symbol": "BTCUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "BUY", "strategy_order_price": 66100.0, "quantity": 0.08,
                "timestamp": ts_days_ago(12, 10, 0), "signal_id": "DEMO_05_BUY",
                "comment": "False breakout",
            },
            {
                "strategy_id": "RSI_MACD_01", "symbol": "BTCUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "SELL", "strategy_order_price": 65150.0, "quantity": 0.08,
                "timestamp": ts_days_ago(12, 17, 20), "signal_id": "DEMO_05_SELL",
                "comment": "Trend invalidated",
            },

            # Trade 6: AAPL Short Win
            {
                "strategy_id": "VWAP_REV_03", "symbol": "AAPL", "exchange": "NASDAQ", "timeframe": "4h",
                "action": "SHORT", "strategy_order_price": 236.0, "quantity": 20.0,
                "timestamp": ts_days_ago(7, 15, 0), "signal_id": "DEMO_06_SHORT",
                "comment": "Upper band rejection",
            },
            {
                "strategy_id": "VWAP_REV_03", "symbol": "AAPL", "exchange": "NASDAQ", "timeframe": "4h",
                "action": "COVER", "strategy_order_price": 229.5, "quantity": 20.0,
                "timestamp": ts_days_ago(6, 18, 0), "signal_id": "DEMO_06_COVER",
                "comment": "Covered at mean",
            },

            # Trade 7: ETHUSDT Win
            {
                "strategy_id": "EMA_TREND_02", "symbol": "ETHUSDT", "exchange": "BINANCE", "timeframe": "1h",
                "action": "BUY", "strategy_order_price": 3280.0, "quantity": 1.2,
                "timestamp": ts_days_ago(3, 9, 30), "signal_id": "DEMO_07_BUY",
                "comment": "Trend continuation",
            },
            {
                "strategy_id": "EMA_TREND_02", "symbol": "ETHUSDT", "exchange": "BINANCE", "timeframe": "1h",
                "action": "SELL", "strategy_order_price": 3445.0, "quantity": 1.2,
                "timestamp": ts_days_ago(2, 20, 15), "signal_id": "DEMO_07_SELL",
                "comment": "Trailing exit",
            },

            # Open Position 1: BTCUSDT LONG (RSI_MACD_01)
            {
                "strategy_id": "RSI_MACD_01", "symbol": "BTCUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "BUY", "strategy_order_price": 67500.5, "close_price": 67492.0, "quantity": 0.08,
                "timestamp": ts_days_ago(1, 10, 30), "signal_id": "DEMO_OPEN_BTC",
                "indicator_values": {"rsi": 58.4, "macd": 14.2, "ema_20": 67120.0, "atr": 420.0},
                "regime_tag": "trending_bull",
                "comment": "Fresh bullish impulse",
            },

            # Open Position 2: SOLUSDT LONG (EMA_TREND_02) - left without subsequent price update to demonstrate STALE badge
            {
                "strategy_id": "EMA_TREND_02", "symbol": "SOLUSDT", "exchange": "BINANCE", "timeframe": "1h",
                "action": "BUY", "strategy_order_price": 178.4, "quantity": 20.0,
                "timestamp": ts_days_ago(0, 4, 0), "signal_id": "DEMO_OPEN_SOL",
                "indicator_values": {"ema_9": 178.2, "ema_21": 176.9},
                "comment": "Breakout retest",
            },

            # Duplicate, Unmatched, Missing Price (REQUIRES_REVIEW), and Invalid signal demonstrations
            {
                "strategy_id": "RSI_MACD_01", "symbol": "BTCUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "BUY", "strategy_order_price": 67500.5, "quantity": 0.08,
                "timestamp": ts_days_ago(1, 10, 31), "signal_id": "DEMO_OPEN_BTC",
                "comment": "Duplicate retry from TV",
            },
            {
                "strategy_id": "EMA_TREND_02", "symbol": "BTCUSDT", "exchange": "BINANCE", "timeframe": "1h",
                "action": "SELL", "strategy_order_price": 67900.0, "quantity": 0.05,
                "timestamp": ts_days_ago(0, 6, 0), "signal_id": "DEMO_UNMATCHED_SELL",
                "comment": "Unmatched sell test (updates BTCUSDT TV PriceSnapshot cleanly)",
            },
            {
                "strategy_id": "RSI_MACD_01", "symbol": "ETHUSDT", "exchange": "BINANCE", "timeframe": "15m",
                "action": "BUY", "close_price": 3410.0, "quantity": 0.5,
                "timestamp": ts_days_ago(0, 7, 0), "signal_id": "DEMO_REVIEW_NO_EXEC_PX",
                "comment": "Only close_price sent while candle-close simulation is disabled",
            },
            {
                "strategy_id": "RSI_MACD_01", "symbol": "ETHUSDT", "action": "INVALID_ACTION",
                "strategy_order_price": 3400.0, "signal_id": "DEMO_INVALID_01",
            },
        ]

        for ev in events:
            send_webhook(ev)

        self.stdout.write(self.style.SUCCESS("Demonstration dataset seeded cleanly via real TradingView webhook pipeline."))
