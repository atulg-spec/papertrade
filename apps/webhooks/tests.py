import json
from decimal import Decimal

from django.conf import settings
from django.test import Client, TestCase

from apps.accounts.models import TradingConfiguration, User
from apps.strategies.models import Strategy
from apps.trading.models import PriceSnapshot, Trade
from apps.webhooks.models import TradingSignal, WebhookLog


class WebhookIntegrationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="tester", password="pass12345")
        self.portfolio = self.user.get_active_portfolio()
        self.config = self.portfolio.configuration
        self.secret = self.config.webhook_secret
        self.strategy = Strategy.objects.create(
            portfolio=self.portfolio,
            strategy_id="RSI_MACD_01",
            name="RSI MACD Strategy",
            exchange_code="BINANCE",
            direction="BOTH",
            position_sizing_method="FIXED_QUANTITY",
            default_trade_quantity=Decimal("0.50"),
            default_capital_allocation=Decimal("2000.00"),
            commission_pct=Decimal("0.10"),
            slippage_pct=Decimal("0.05"),
        )

    def _post_webhook(self, data, headers=None, raw=None):
        hdrs = {"HTTP_X_WEBHOOK_SECRET": self.secret}
        if headers is not None:
            hdrs = headers
        body = raw if raw is not None else json.dumps(data)
        return self.client.post(
            "/webhook/tradingview/",
            data=body,
            content_type="application/json",
            **hdrs,
        )

    def test_valid_buy_and_sell_webhook(self):
        buy_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "exchange": "BINANCE",
                "timeframe": "15m",
                "action": "BUY",
                "price": 50000.0,
                "quantity": 0.2,
                "signal_id": "SIG_BUY_1",
            }
        )
        self.assertEqual(buy_resp.status_code, 201)
        buy_json = buy_resp.json()
        self.assertTrue(buy_json["ok"])
        self.assertEqual(buy_json["status"], "PROCESSED")

        trade = Trade.objects.get(trade_id=buy_json["trade_id"])
        self.assertEqual(trade.status, "OPEN")
        self.assertEqual(trade.direction, "LONG")

        sell_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "exchange": "BINANCE",
                "timeframe": "15m",
                "action": "SELL",
                "price": 52000.0,
                "quantity": 0.2,
                "signal_id": "SIG_SELL_1",
            }
        )
        self.assertEqual(sell_resp.status_code, 200)
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertGreater(trade.net_pnl, Decimal("0"))

    def test_close_webhook_closes_open_position(self):
        self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ETHUSDT",
                "action": "BUY",
                "price": 3000.0,
                "quantity": 1.0,
                "signal_id": "ETH_BUY_1",
            }
        )
        close_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ETHUSDT",
                "action": "CLOSE",
                "price": 3150.0,
                "signal_id": "ETH_CLOSE_1",
                "previous_market_position": "long",
            }
        )
        self.assertEqual(close_resp.status_code, 200)
        trade = Trade.objects.get(symbol="ETHUSDT")
        self.assertEqual(trade.status, "CLOSED")
        self.assertEqual(trade.exit_signal_type, "CLOSE")

    def test_short_and_cover_workflow(self):
        short_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "SOLUSDT",
                "action": "SHORT",
                "price": 200.0,
                "quantity": 5.0,
                "signal_id": "SOL_SHORT_1",
            }
        )
        self.assertEqual(short_resp.status_code, 201)
        trade = Trade.objects.get(symbol="SOLUSDT")
        self.assertEqual(trade.direction, "SHORT")
        self.assertEqual(trade.status, "OPEN")

        cover_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "SOLUSDT",
                "action": "COVER",
                "price": 180.0,
                "quantity": 5.0,
                "signal_id": "SOL_COVER_1",
            }
        )
        self.assertEqual(cover_resp.status_code, 200)
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertGreater(trade.net_pnl, Decimal("0"))

    def test_duplicate_webhook_by_signal_id(self):
        payload = {
            "strategy_id": "RSI_MACD_01",
            "symbol": "BTCUSDT",
            "action": "BUY",
            "price": 50000.0,
            "quantity": 0.1,
            "signal_id": "DUP_SIG_001",
        }
        r1 = self._post_webhook(payload)
        self.assertEqual(r1.status_code, 201)
        r2 = self._post_webhook(payload)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["duplicate"])
        self.assertEqual(r2.json()["status"], "DUPLICATE")
        self.assertEqual(Trade.objects.filter(portfolio=self.portfolio).count(), 1)
        self.assertEqual(
            TradingSignal.objects.filter(portfolio=self.portfolio, processing_status="DUPLICATE").count(),
            1,
        )

    def test_invalid_payload_auth_and_oversized(self):
        # Unauthorized
        r_unauth = self._post_webhook({"strategy_id": "RSI_MACD_01"}, headers={})
        self.assertEqual(r_unauth.status_code, 401)

        # Malformed JSON
        r_bad_json = self._post_webhook(None, raw="{invalid json")
        self.assertEqual(r_bad_json.status_code, 400)
        self.assertEqual(WebhookLog.objects.filter(http_status=400).count(), 1)

        # Oversized body
        big_body = json.dumps({"strategy_id": "RSI_MACD_01", "pad": "x" * (settings.MAX_WEBHOOK_BODY_BYTES + 100)})
        r_big = self._post_webhook(None, raw=big_body)
        self.assertEqual(r_big.status_code, 413)

    def test_secret_redacted_in_logs_and_signals(self):
        payload = {
            "secret": self.secret,
            "strategy_id": "RSI_MACD_01",
            "symbol": "BTCUSDT",
            "action": "BUY",
            "price": 60000.0,
            "signal_id": "SEC_REDACT_1",
        }
        resp = self._post_webhook(payload, headers={})
        self.assertEqual(resp.status_code, 201)
        sig = TradingSignal.objects.get(signal_id="SEC_REDACT_1")
        log = WebhookLog.objects.filter(signal=sig).first()
        self.assertEqual(sig.raw_payload.get("secret"), "[REDACTED]")
        self.assertNotIn(self.secret, log.raw_body)

    def test_missing_required_fields(self):
        r = self._post_webhook({"strategy_id": "RSI_MACD_01", "action": "BUY"})
        self.assertEqual(r.status_code, 400)
        sig = TradingSignal.objects.latest("id")
        self.assertEqual(sig.processing_status, "INVALID")
        self.assertIn("symbol", sig.error_message.lower())

    def test_missing_price_with_and_without_fallback(self):
        # Without any PriceSnapshot -> INVALID
        r_no_snap = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ADAUSDT",
                "exchange": "BINANCE",
                "action": "BUY",
                "signal_id": "NO_PRICE_1",
            }
        )
        self.assertEqual(r_no_snap.status_code, 400)
        self.assertEqual(TradingSignal.objects.get(signal_id="NO_PRICE_1").processing_status, "INVALID")

        # Create PriceSnapshot -> fallback succeeds
        PriceSnapshot.objects.create(symbol="ADAUSDT", exchange="BINANCE", price=Decimal("0.65"))
        r_with_snap = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ADAUSDT",
                "exchange": "BINANCE",
                "action": "BUY",
                "signal_id": "WITH_PRICE_1",
            }
        )
        self.assertEqual(r_with_snap.status_code, 201)
        trade = Trade.objects.get(symbol="ADAUSDT")
        self.assertEqual(trade.entry_price, Decimal("0.65000000"))

    def test_missing_quantity_uses_strategy_sizing_rules(self):
        # FIXED_QUANTITY (0.50)
        r1 = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ETHUSDT",
                "action": "BUY",
                "price": 2000.0,
                "signal_id": "QTY_RULE_1",
            }
        )
        self.assertEqual(r1.status_code, 201)
        t1 = Trade.objects.get(trade_id=r1.json()["trade_id"])
        self.assertEqual(t1.entry_quantity, Decimal("0.50000000"))

        # FIXED_CAPITAL (2000 / exec_price)
        self.strategy.position_sizing_method = "FIXED_CAPITAL"
        self.strategy.save()
        r2 = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "action": "BUY",
                "price": 50000.0,
                "signal_id": "QTY_RULE_2",
            }
        )
        self.assertEqual(r2.status_code, 201)
        t2 = Trade.objects.get(trade_id=r2.json()["trade_id"])
        self.assertGreater(t2.entry_quantity, Decimal("0.039"))
        self.assertLess(t2.entry_quantity, Decimal("0.041"))

    def test_unmatched_sell_flagged(self):
        r = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "action": "SELL",
                "price": 60000.0,
                "signal_id": "UNMATCHED_SELL_1",
            }
        )
        self.assertEqual(r.status_code, 422)
        sig = TradingSignal.objects.get(signal_id="UNMATCHED_SELL_1")
        self.assertEqual(sig.processing_status, "UNMATCHED")
