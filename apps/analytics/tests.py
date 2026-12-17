import json
from datetime import timedelta
from decimal import Decimal

from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.models import User
from apps.analytics.metrics import compute_dashboard_data, compute_performance_analytics
from apps.strategies.models import Strategy
from apps.trading.engine import PaperTradingEngine
from apps.webhooks.validator import parse_tradingview_timestamp


class AnalyticsDashboardAndTimezoneTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="analyst", password="pass12345", display_timezone="Asia/Kolkata"
        )
        self.portfolio = self.user.get_active_portfolio()
        self.portfolio.initial_capital = Decimal("10000.00")
        self.portfolio.available_balance = Decimal("10000.00")
        self.portfolio.save()
        self.strategy = Strategy.objects.create(
            portfolio=self.portfolio,
            strategy_id="AN_STRAT",
            name="Analytics Strategy",
            commission_pct=Decimal("0.00"),
            slippage_pct=Decimal("0.00"),
            stop_loss_pct=None,
            take_profit_pct=None,
        )

    def test_16_positive_and_negative_pnl_color_rendering_and_analytics(self):
        now = timezone.now()
        t1_entry = now - timedelta(days=2)
        t1_exit = now - timedelta(days=1)

        r1 = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy,
            symbol="BTCUSDT",
            exchange="BINANCE",
            timeframe="1h",
            direction="LONG",
            price=Decimal("1000.00"),
            requested_qty=Decimal("2.0"),
            tv_timestamp=t1_entry,
            price_source_field="strategy_order_price",
        )
        PaperTradingEngine.close_trade_slice(
            portfolio=self.portfolio,
            trade=r1.trade,
            exit_price=Decimal("1250.00"),
            quantity=Decimal("2.0"),
            executed_at=t1_exit,
            price_source_field="strategy_order_price",
        )

        r2 = PaperTradingEngine.open_position(
            portfolio=self.portfolio,
            strategy=self.strategy,
            symbol="ETHUSDT",
            exchange="BINANCE",
            timeframe="1h",
            direction="LONG",
            price=Decimal("500.00"),
            requested_qty=Decimal("2.0"),
            tv_timestamp=t1_exit,
            price_source_field="execution_price",
        )
        PaperTradingEngine.close_trade_slice(
            portfolio=self.portfolio,
            trade=r2.trade,
            exit_price=Decimal("450.00"),
            quantity=Decimal("2.0"),
            executed_at=now,
            price_source_field="execution_price",
        )

        dash = compute_dashboard_data(self.portfolio)
        kpis = dash["kpis"]
        self.assertEqual(kpis["total_trades"], 2)
        self.assertEqual(kpis["total_net_pnl"], Decimal("400.00000000"))
        self.assertEqual(kpis["today_pnl"], Decimal("-100.00000000"))

        perf = compute_performance_analytics(self.portfolio)
        self.assertIsNone(perf["advanced"]["sharpe_ratio"])
        self.assertIsNone(perf["advanced"]["annualized_return_pct"])

        client = Client()
        client.force_login(self.user)
        # Positive Net PnL and negative Today's PnL both rendered with conditional profit/loss classes
        dash_html = client.get("/").content.decode("utf-8")
        self.assertIn("pnl-profit", dash_html)
        self.assertIn("pnl-loss", dash_html)

        hist_html = client.get("/trades/").content.decode("utf-8")
        self.assertIn("pnl-profit", hist_html)
        self.assertIn("pnl-loss", hist_html)

    def test_20_timezone_conversion_and_all_ui_routes(self):
        dt_iso = parse_tradingview_timestamp("2026-12-17T10:30:00Z")
        self.assertIsNotNone(dt_iso)
        self.assertEqual(dt_iso.utcoffset().total_seconds(), 0)

        dt_epoch_ms = parse_tradingview_timestamp(1765881000000)
        self.assertIsNotNone(dt_epoch_ms)

        client = Client()
        client.force_login(self.user)
        for path in [
            "/",
            "/strategies/",
            "/positions/",
            "/trades/",
            "/trades/export/",
            "/signals/",
            "/analytics/",
            "/risk/",
            "/backtesting/",
            "/webhooks/config/",
            "/settings/",
        ]:
            resp = client.get(path)
            self.assertEqual(resp.status_code, 200, f"Failed GET {path}")

        test_payload = json.dumps(
            {
                "strategy_id": "AN_STRAT",
                "symbol": "BTCUSDT",
                "action": "BUY",
                "strategy_order_price": 55000.0,
                "quantity": 0.05,
                "signal_id": "MANUAL_TEST_01",
                "indicator_values": {"rsi": 61.4},
                "extra_flag": "smoke",
            }
        )
        m_resp = client.post("/webhooks/manual-test/", {"payload": test_payload})
        self.assertEqual(m_resp.status_code, 200)
        self.assertEqual(m_resp.json()["http_status"], 201)

        trade_id = m_resp.json()["response"]["trade_id"]
        sig_db_id = m_resp.json()["response"]["signal_db_id"]
        for detail_path in [
            "/strategies/new/",
            f"/strategies/{self.strategy.pk}/",
            f"/strategies/{self.strategy.pk}/edit/",
            f"/trades/{trade_id}/",
            f"/signals/{sig_db_id}/",
        ]:
            d_resp = client.get(detail_path)
            self.assertEqual(d_resp.status_code, 200, f"Failed GET {detail_path}")
