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

    def test_dashboard_and_analytics_insufficient_data_guards(self):
        # Execute 2 trades on 2 different days (< 5 days and < 30 days)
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
        )
        PaperTradingEngine.close_trade_slice(
            portfolio=self.portfolio,
            trade=r1.trade,
            exit_price=Decimal("1250.00"),
            quantity=Decimal("2.0"),
            executed_at=t1_exit,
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
        )
        PaperTradingEngine.close_trade_slice(
            portfolio=self.portfolio,
            trade=r2.trade,
            exit_price=Decimal("450.00"),
            quantity=Decimal("2.0"),
            executed_at=now,
        )

        dash = compute_dashboard_data(self.portfolio)
        kpis = dash["kpis"]
        self.assertEqual(kpis["total_trades"], 2)
        self.assertEqual(kpis["closed_positions"], 2)
        self.assertEqual(kpis["winning_trades"], 1)
        self.assertEqual(kpis["losing_trades"], 1)
        self.assertEqual(kpis["win_rate"], Decimal("50"))
        # Net PnL = +500 - 100 = +400
        self.assertEqual(kpis["total_net_pnl"], Decimal("400.00000000"))
        self.assertEqual(kpis["profit_factor"], Decimal("5"))
        self.assertEqual(len(dash["charts"]["equity_curve"]["values"]), 3)

        perf = compute_performance_analytics(self.portfolio)
        self.assertEqual(perf["basic"]["net_profit"], Decimal("400.00000000"))
        self.assertEqual(perf["basic"]["expectancy_per_trade"], Decimal("200.00000000"))
        # Insufficient data guards must return None rather than misleading numbers
        self.assertIsNone(perf["advanced"]["sharpe_ratio"])
        self.assertIsNone(perf["advanced"]["sortino_ratio"])
        self.assertIsNone(perf["advanced"]["calmar_ratio"])
        self.assertIsNone(perf["advanced"]["annualized_return_pct"])

    def test_timezone_parsing_and_ui_routes(self):
        dt_iso = parse_tradingview_timestamp("2026-12-16T10:30:00Z")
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

        # Verify manual webhook test endpoint works without exposing secret
        test_payload = json.dumps(
            {
                "strategy_id": "AN_STRAT",
                "symbol": "BTCUSDT",
                "action": "BUY",
                "price": 55000.0,
                "quantity": 0.05,
                "signal_id": "MANUAL_TEST_01",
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
