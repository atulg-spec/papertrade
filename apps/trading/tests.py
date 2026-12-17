from decimal import Decimal

from django.test import TestCase

from apps.accounts.models import User
from apps.strategies.models import Strategy
from apps.trading.engine import PaperTradingEngine
from apps.trading.models import Trade, TradeExecution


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

    def test_exact_long_pnl_fees_slippage_and_balance(self):
        # Zero slippage/fee on strategy_b for exact round check first, then with fees/slippage
        res_open = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy,
            symbol="BTCUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("1000.00"),
            requested_qty=Decimal("2.0"),
        )
        self.assertTrue(res_open.ok)
        trade = res_open.trade
        # Slippage 0.05% -> exec_price = 1000 * 1.0005 = 1000.50
        self.assertEqual(trade.entry_execution_price, Decimal("1000.50000000"))
        self.assertEqual(trade.entry_slippage, Decimal("1.00000000"))  # 0.50 * 2
        # Invested = 1000.50 * 2 = 2001.00
        self.assertEqual(trade.invested_capital, Decimal("2001.00000000"))
        # Entry fee = 2001.00 * 0.001 = 2.001
        self.assertEqual(trade.entry_fees, Decimal("2.00100000"))

        self.portfolio.refresh_from_db()
        self.assertEqual(self.portfolio.available_balance, Decimal("7996.99900000"))

        res_close = PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy,
            symbol="BTCUSDT",
            action="SELL",
            exit_price=Decimal("1200.00"),
            requested_qty=Decimal("2.0"),
        )
        self.assertTrue(res_close.ok)
        trade.refresh_from_db()
        # Exit exec = 1200 * (1 - 0.0005) = 1199.40
        self.assertEqual(trade.exit_execution_price, Decimal("1199.40000000"))
        # Gross = (1199.40 - 1000.50) * 2 = 397.80
        self.assertEqual(trade.gross_pnl, Decimal("397.80000000"))
        # Exit fee = 1199.40 * 2 * 0.001 = 2.3988
        self.assertEqual(trade.exit_fees, Decimal("2.39880000"))
        # Net = 397.80 - 2.001 - 2.3988 = 393.4002
        self.assertEqual(trade.net_pnl, Decimal("393.40020000"))

        self.portfolio.refresh_from_db()
        # Final balance == initial + net_pnl
        self.assertEqual(self.portfolio.available_balance, Decimal("10393.40020000"))
        self.assertEqual(self.portfolio.realized_pnl, Decimal("393.40020000"))

    def test_short_pnl_and_margin_convention(self):
        self.config.short_margin_pct = Decimal("50.0000")
        self.config.save()

        res_open = PaperTradingEngine.open_position(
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
        self.assertTrue(res_open.ok)
        trade = res_open.trade
        # Position value = 4000, Margin (50%) = 2000
        self.assertEqual(trade.position_value, Decimal("4000.00000000"))
        self.assertEqual(trade.invested_capital, Decimal("2000.00000000"))
        self.portfolio.refresh_from_db()
        self.assertEqual(self.portfolio.available_balance, Decimal("8000.00000000"))

        res_close = PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="ETHUSDT",
            action="COVER",
            exit_price=Decimal("1800.00"),
            requested_qty=Decimal("2.0"),
        )
        self.assertTrue(res_close.ok)
        trade.refresh_from_db()
        # Gross = (2000 - 1800) * 2 = 400; ROI on margin = 400 / 2000 * 100 = 20%
        self.assertEqual(trade.net_pnl, Decimal("400.00000000"))
        self.assertEqual(trade.pnl_percentage, Decimal("20.0000"))
        self.portfolio.refresh_from_db()
        self.assertEqual(self.portfolio.available_balance, Decimal("10400.00000000"))

    def test_partial_position_closing(self):
        res_open = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="SOLUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("100.00"),
            requested_qty=Decimal("10.0"),
        )
        trade = res_open.trade
        # Partial exit 4 units @ 120 -> +80
        res_p1 = PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="SOLUSDT",
            action="SELL",
            exit_price=Decimal("120.00"),
            requested_qty=Decimal("4.0"),
        )
        self.assertTrue(res_p1.ok)
        trade.refresh_from_db()
        self.assertEqual(trade.status, "PARTIALLY_CLOSED")
        self.assertEqual(trade.remaining_quantity, Decimal("6.00000000"))
        self.assertEqual(trade.net_pnl, Decimal("80.00000000"))

        # Remaining 6 units @ 130 -> +180 -> total +260
        res_p2 = PaperTradingEngine.close_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="SOLUSDT",
            action="CLOSE",
            exit_price=Decimal("130.00"),
            requested_qty=Decimal("6.0"),
        )
        self.assertTrue(res_p2.ok)
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertEqual(trade.remaining_quantity, Decimal("0.00000000"))
        self.assertEqual(trade.net_pnl, Decimal("260.00000000"))
        self.assertEqual(TradeExecution.objects.filter(trade=trade).count(), 3)

    def test_multiple_open_positions_and_multiple_strategies(self):
        # Two BUYs on same symbol do not auto-close each other
        r1 = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="BTCUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("1000.00"),
            requested_qty=Decimal("1.0"),
        )
        r2 = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="BTCUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("1100.00"),
            requested_qty=Decimal("1.0"),
        )
        r3 = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy,
            symbol="BTCUSDT",
            exchange="BINANCE",
            timeframe="1h",
            direction="LONG",
            price=Decimal("1050.00"),
            requested_qty=Decimal("1.0"),
        )
        self.assertTrue(r1.ok and r2.ok and r3.ok)
        self.assertEqual(
            Trade.objects.filter(portfolio=self.portfolio, status="OPEN").count(),
            3,
        )

    def test_insufficient_virtual_capital_rejected(self):
        res = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="BTCUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("50000.00"),
            requested_qty=Decimal("1.0"),
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "REJECTED")
        self.assertIn("Insufficient virtual balance", res.message)

    def test_stop_loss_and_take_profit_auto_trigger(self):
        res1 = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="AVAXUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("100.00"),
            requested_qty=Decimal("5.0"),
            stop_loss_override=Decimal("90.00"),
            take_profit_override=Decimal("120.00"),
        )
        self.assertTrue(res1.ok)
        t1 = res1.trade

        # Price drops to 89 -> Stop loss triggers
        closed = PaperTradingEngine.update_market_price(
            self.portfolio, "AVAXUSDT", "BINANCE", Decimal("89.00"), source="MANUAL", check_sl_tp=True
        )
        self.assertEqual(len(closed), 1)
        t1.refresh_from_db()
        self.assertEqual(t1.status, "CLOSED")
        self.assertEqual(t1.exit_reason, "STOP_LOSS")

        # Open another trade -> Take profit triggers at 125
        res2 = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy_b,
            symbol="AVAXUSDT",
            exchange="BINANCE",
            timeframe="15m",
            direction="LONG",
            price=Decimal("100.00"),
            requested_qty=Decimal("5.0"),
            stop_loss_override=Decimal("90.00"),
            take_profit_override=Decimal("120.00"),
        )
        t2 = res2.trade
        closed2 = PaperTradingEngine.update_market_price(
            self.portfolio, "AVAXUSDT", "BINANCE", Decimal("125.00"), source="MANUAL", check_sl_tp=True
        )
        self.assertEqual(len(closed2), 1)
        t2.refresh_from_db()
        self.assertEqual(t2.status, "CLOSED")
        self.assertEqual(t2.exit_reason, "TAKE_PROFIT")
