from datetime import timedelta
from decimal import Decimal

from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.models import User
from apps.analytics.metrics import compute_open_positions_summary
from apps.strategies.models import Strategy
from apps.trading.engine import PaperTradingEngine
from apps.trading.models import PriceSnapshot, Trade, TradeExecution


class PaperTradingEngineTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="enginetest", password="pass12345")
        self.portfolio = self.user.get_active_portfolio()
        self.portfolio.initial_capital = Decimal("10000.00000000")
        self.portfolio.available_balance = Decimal("10000.00000000")
        self.portfolio.save()
        self.config = self.portfolio.configuration

        self.strategy = Strategy.objects.create(
            portfolio=self.portfolio,
            strategy_id="STRAT_A",
            name="Strategy A",
            exchange_code="BINANCE",
            direction="BOTH",
            position_sizing_method="FIXED_QUANTITY",
            default_trade_quantity=Decimal("1.0"),
            commission_pct=Decimal("0.10"),
            slippage_pct=Decimal("0.05"),
            stop_loss_pct=Decimal("5.00"),
            take_profit_pct=Decimal("10.00"),
            max_open_positions=5,
            max_daily_trades=20,
        )
        self.strategy_b = Strategy.objects.create(
            portfolio=self.portfolio,
            strategy_id="STRAT_B",
            name="Strategy B",
            exchange_code="BINANCE",
            direction="BOTH",
            commission_pct=Decimal("0.00"),
            slippage_pct=Decimal("0.00"),
            stop_loss_pct=None,
            take_profit_pct=None,
        )

    def test_18_exact_long_and_short_pnl_calculations(self):
        res_open = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy,
            symbol="BTCUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("1000.00"),
            requested_qty=Decimal("2.0"),
            price_source_field="strategy_order_price",
            execution_policy="STRATEGY_FILL_PRICE",
        )
        self.assertTrue(res_open.ok)
        trade = res_open.trade
        # Exact webhook price preserved (1000.00), never altered by slippage
        self.assertEqual(trade.entry_price, Decimal("1000.00000000"))
        self.assertEqual(trade.entry_execution_price, Decimal("1000.00000000"))
        self.assertEqual(trade.entry_price_source, "strategy_order_price")
        self.assertEqual(trade.invested_capital, Decimal("2000.00000000"))
        self.assertEqual(trade.entry_fees, Decimal("2.00000000"))
        self.assertEqual(trade.entry_slippage, Decimal("1.00000000"))

        res_close = PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy,
            symbol="BTCUSDT",
            action="SELL",
            exit_price=Decimal("1200.00"),
            requested_qty=Decimal("2.0"),
            price_source_field="execution_price",
            execution_policy="EXPLICIT_EXECUTION_PRICE",
        )
        self.assertTrue(res_close.ok)
        trade.refresh_from_db()
        # Exact webhook exit price preserved (1200.00); Gross PnL = (1200 - 1000) * 2 = 400
        self.assertEqual(trade.exit_price, Decimal("1200.00000000"))
        self.assertEqual(trade.exit_execution_price, Decimal("1200.00000000"))
        self.assertEqual(trade.exit_price_source, "execution_price")
        self.assertEqual(trade.gross_pnl, Decimal("400.00000000"))
        # Total fees = 2.00 + 2.40 = 4.40; Total slippage = 1.00 + 1.20 = 2.20; Net = 400 - 4.40 - 2.20 = 393.40
        self.assertEqual(trade.total_fees, Decimal("4.40000000"))
        self.assertEqual(trade.total_slippage_cost, Decimal("2.20000000"))
        self.assertEqual(trade.net_pnl, Decimal("393.40000000"))
        self.portfolio.refresh_from_db()
        self.assertEqual(self.portfolio.available_balance, Decimal("10393.40000000"))

        # Short position with 50% margin convention
        self.config.short_margin_pct = Decimal("50.0000")
        self.config.save()
        self.portfolio.refresh_from_db()

        res_short = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="ETHUSDT",
            exchange="BINANCE",
            timeframe="1h",
            direction="SHORT",
            price=Decimal("2000.00"),
            requested_qty=Decimal("2.0"),
            action="SHORT",
        )
        short_trade = res_short.trade
        self.assertEqual(short_trade.invested_capital, Decimal("2000.00000000"))
        res_cover = PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="ETHUSDT",
            action="COVER",
            exit_price=Decimal("1800.00"),
            requested_qty=Decimal("2.0"),
        )
        self.assertTrue(res_cover.ok)
        short_trade.refresh_from_db()
        self.assertEqual(short_trade.net_pnl, Decimal("400.00000000"))
        self.assertEqual(short_trade.pnl_percentage, Decimal("20.0000"))

    def test_12_13_partial_exit_and_multiple_executions(self):
        res_open = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="SOLUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("100.00"),
            requested_qty=Decimal("10.0"),
            price_source_field="strategy_order_price",
        )
        trade = res_open.trade

        # Partial exit 1: 4 units @ 120 -> +80
        PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="SOLUSDT",
            action="SELL",
            exit_price=Decimal("120.00"),
            requested_qty=Decimal("4.0"),
            price_source_field="strategy_order_price",
        )
        # Partial exit 2: 3 units @ 110 -> +30
        PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="SOLUSDT",
            action="SELL",
            exit_price=Decimal("110.00"),
            requested_qty=Decimal("3.0"),
            price_source_field="execution_price",
        )
        trade.refresh_from_db()
        self.assertEqual(trade.status, "PARTIALLY_CLOSED")
        self.assertEqual(trade.remaining_quantity, Decimal("3.00000000"))
        self.assertEqual(trade.net_pnl, Decimal("110.00000000"))

        # Final exit: 3 units @ 130 -> +90 -> total +200
        PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="SOLUSDT",
            action="CLOSE",
            exit_price=Decimal("130.00"),
            requested_qty=Decimal("3.0"),
            price_source_field="execution_price",
        )
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertEqual(trade.net_pnl, Decimal("200.00000000"))
        self.assertEqual(TradeExecution.objects.filter(trade=trade).count(), 4)

    def test_14_15_stale_and_missing_latest_price(self):
        res_open = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="XRPUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("2.00"),
            requested_qty=Decimal("100.0"),
        )
        trade = res_open.trade

        # 15. Missing latest price -> returns None and renders N/A in Open Positions
        summary_missing = compute_open_positions_summary([trade], stale_minutes=60)
        self.assertIsNone(summary_missing["rows"][0]["latest_price"])
        self.assertIsNone(summary_missing["rows"][0]["unrealized_pnl"])
        self.assertEqual(summary_missing["missing_price_count"], 1)

        client = Client()
        client.force_login(self.user)
        html_missing = client.get("/positions/").content.decode("utf-8")
        self.assertIn("N/A", html_missing)

        # 14. Stale latest price -> snapshot older than stale_minutes
        old_time = timezone.now() - timedelta(minutes=180)
        snap = PriceSnapshot.objects.create(
            symbol="XRPUSDT",
            exchange="BINANCE",
            price=Decimal("2.10"),
            source="WEBHOOK",
            source_field="close_price",
            recorded_at=old_time,
        )
        PriceSnapshot.objects.filter(pk=snap.pk).update(recorded_at=old_time)

        summary_stale = compute_open_positions_summary([trade], stale_minutes=60)
        self.assertTrue(summary_stale["rows"][0]["is_stale"])
        self.assertEqual(summary_stale["rows"][0]["unrealized_pnl"], Decimal("10.00000000"))

        html_stale = client.get("/positions/").content.decode("utf-8")
        self.assertIn("STALE", html_stale)

    def test_17_zero_pnl_handling(self):
        res_open = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="LINKUSDT",
            exchange="BINANCE",
            timeframe="1h",
            direction="LONG",
            price=Decimal("20.00"),
            requested_qty=Decimal("10.0"),
        )
        PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="LINKUSDT",
            action="SELL",
            exit_price=Decimal("20.00"),
            requested_qty=Decimal("10.0"),
        )
        trade = res_open.trade
        trade.refresh_from_db()
        self.assertEqual(trade.net_pnl, Decimal("0.00000000"))
        self.assertEqual(trade.pnl_percentage, Decimal("0.0000"))

        client = Client()
        client.force_login(self.user)
        html_hist = client.get("/trades/").content.decode("utf-8")
        self.assertIn("pnl-neutral", html_hist)
