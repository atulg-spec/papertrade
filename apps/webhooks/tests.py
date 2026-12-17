import json
from decimal import Decimal

from django.conf import settings
from django.test import Client, TestCase

from apps.accounts.models import User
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

    def test_01_02_buy_and_sell_with_strategy_order_price(self):
        buy_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "exchange": "BINANCE",
                "timeframe": "15m",
                "action": "BUY",
                "strategy_order_price": 50000.0,
                "quantity": 0.2,
                "signal_id": "SIG_STRAT_BUY_1",
            }
        )
        self.assertEqual(buy_resp.status_code, 201)
        buy_json = buy_resp.json()
        self.assertEqual(buy_json["price_source"], "strategy_order_price")

        trade = Trade.objects.get(trade_id=buy_json["trade_id"])
        self.assertEqual(trade.entry_price, Decimal("50000.00000000"))
        self.assertEqual(trade.entry_price_source, "strategy_order_price")

        sell_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "exchange": "BINANCE",
                "timeframe": "15m",
                "action": "SELL",
                "strategy_order_price": 52000.0,
                "quantity": 0.2,
                "signal_id": "SIG_STRAT_SELL_1",
            }
        )
        self.assertEqual(sell_resp.status_code, 200)
        self.assertEqual(sell_resp.json()["price_source"], "strategy_order_price")
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        self.assertEqual(trade.exit_price_source, "strategy_order_price")
        self.assertGreater(trade.net_pnl, Decimal("0"))

    def test_03_04_buy_and_sell_with_custom_execution_price(self):
        buy_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ETHUSDT",
                "action": "BUY",
                "execution_price": 3010.25,
                "quantity": 1.0,
                "signal_id": "SIG_EXEC_BUY_1",
            }
        )
        self.assertEqual(buy_resp.status_code, 201)
        self.assertEqual(buy_resp.json()["price_source"], "execution_price")
        trade = Trade.objects.get(trade_id=buy_resp.json()["trade_id"])
        self.assertEqual(trade.entry_price, Decimal("3010.25000000"))
        self.assertEqual(trade.entry_price_source, "execution_price")

        sell_resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ETHUSDT",
                "action": "SELL",
                "execution_price": 3150.75,
                "quantity": 1.0,
                "signal_id": "SIG_EXEC_SELL_1",
            }
        )
        self.assertEqual(sell_resp.status_code, 200)
        self.assertEqual(sell_resp.json()["price_source"], "execution_price")
        trade.refresh_from_db()
        self.assertEqual(trade.exit_price, Decimal("3150.75000000"))
        self.assertEqual(trade.exit_price_source, "execution_price")

    def test_05_missing_execution_price_never_uses_previous_snapshot(self):
        # Even if a PriceSnapshot exists, a signal missing execution price MUST NOT fall back to it
        PriceSnapshot.objects.create(
            symbol="ADAUSDT", exchange="BINANCE", price=Decimal("0.65"), source="WEBHOOK"
        )
        resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ADAUSDT",
                "exchange": "BINANCE",
                "action": "BUY",
                "signal_id": "NO_PRICE_FLAGGED_1",
            }
        )
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["status"], "REQUIRES_REVIEW")
        sig = TradingSignal.objects.get(signal_id="NO_PRICE_FLAGGED_1")
        self.assertEqual(sig.processing_status, "REQUIRES_REVIEW")
        self.assertEqual(Trade.objects.filter(symbol="ADAUSDT").count(), 0)

        # Invalid negative or non-numeric entry/exit price also flags REQUIRES_REVIEW
        r_neg = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ADAUSDT",
                "action": "BUY",
                "entry_price": -10,
                "signal_id": "INVALID_PRICE_NEG",
            }
        )
        self.assertEqual(r_neg.status_code, 422)
        self.assertEqual(r_neg.json()["status"], "REQUIRES_REVIEW")

        r_str = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ADAUSDT",
                "action": "SELL",
                "exit_price": "not-a-number",
                "signal_id": "INVALID_PRICE_STR",
            }
        )
        self.assertEqual(r_str.status_code, 422)
        self.assertEqual(r_str.json()["status"], "REQUIRES_REVIEW")
        self.assertEqual(Trade.objects.filter(symbol="ADAUSDT").count(), 0)

    def test_06_missing_quantity_rules(self):
        # Default PAYLOAD_THEN_STRATEGY uses FIXED_QUANTITY (0.50)
        r1 = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "ETHUSDT",
                "action": "BUY",
                "execution_price": 2000.0,
                "signal_id": "QTY_RULE_1",
            }
        )
        self.assertEqual(r1.status_code, 201)
        t1 = Trade.objects.get(trade_id=r1.json()["trade_id"])
        self.assertEqual(t1.entry_quantity, Decimal("0.50000000"))

        # When PAYLOAD_ONLY is set, missing quantity triggers REQUIRES_REVIEW
        self.config.quantity_source = "PAYLOAD_ONLY"
        self.config.save()
        r2 = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "action": "BUY",
                "execution_price": 50000.0,
                "signal_id": "QTY_RULE_2",
            }
        )
        self.assertEqual(r2.status_code, 422)
        self.assertEqual(r2.json()["status"], "REQUIRES_REVIEW")

    def test_07_08_09_19_custom_indicators_unknown_fields_multiple_prices_raw_json(self):
        payload = {
            "strategy_id": "RSI_MACD_01",
            "symbol": "BTCUSDT",
            "exchange": "BINANCE",
            "market": "CRYPTO_SPOT",
            "asset_class": "CRYPTO",
            "base_currency": "BTC",
            "quote_currency": "USDT",
            "timeframe": "15m",
            "action": "BUY",
            "strategy_order_price": 67500.50,
            "order_price": 67505.00,
            "close_price": 67490.00,
            "open_price": 67350.00,
            "high_price": 67600.00,
            "low_price": 67300.00,
            "bid_price": 67500.00,
            "ask_price": 67501.00,
            "quantity": 0.1,
            "signal_id": "MULTI_FIELD_01",
            "order_id": "LongEntry_77",
            "order_type": "LIMIT",
            "indicator_values": {
                "rsi": 62.5,
                "macd": 1.25,
                "ema_20": 67410.0,
                "atr": 145.2,
            },
            "risk_parameters": {
                "stop_loss": 66500.0,
                "take_profit": 69500.0,
                "risk_reward": 2.0,
            },
            "my_custom_regime": "london_open_breakout",
            "pine_build_tag": 42,
        }
        resp = self._post_webhook(payload)
        self.assertEqual(resp.status_code, 201)

        sig = TradingSignal.objects.get(signal_id="MULTI_FIELD_01")
        self.assertEqual(sig.selected_execution_price, Decimal("67500.50000000"))
        self.assertEqual(sig.price_source_field, "strategy_order_price")
        self.assertEqual(sig.order_price, Decimal("67505.00000000"))
        self.assertEqual(sig.close_price, Decimal("67490.00000000"))
        self.assertEqual(sig.open_price, Decimal("67350.00000000"))
        self.assertEqual(sig.high_price, Decimal("67600.00000000"))
        self.assertEqual(sig.low_price, Decimal("67300.00000000"))
        self.assertEqual(sig.bid_price, Decimal("67500.00000000"))
        self.assertEqual(sig.ask_price, Decimal("67501.00000000"))
        self.assertEqual(sig.indicator_values["rsi"], 62.5)
        self.assertEqual(sig.custom_parameters["my_custom_regime"], "london_open_breakout")
        self.assertEqual(sig.custom_parameters["pine_build_tag"], 42)
        self.assertEqual(sig.raw_payload["my_custom_regime"], "london_open_breakout")

        trade = sig.linked_trade
        self.assertEqual(trade.entry_strategy_fill_price, Decimal("67500.50000000"))
        self.assertEqual(trade.entry_candle_close_price, Decimal("67490.00000000"))
        self.assertEqual(trade.indicator_values["atr"], 145.2)
        self.assertEqual(trade.custom_parameters["my_custom_regime"], "london_open_breakout")
        self.assertEqual(trade.initial_stop_loss, Decimal("66500.00000000"))

    def test_10_candle_close_vs_strategy_fill_policy(self):
        # Under default CUSTOM_PRIORITY with allow_candle_close_execution=False, close_price alone is flagged
        r1 = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "action": "BUY",
                "close_price": 65000.0,
                "quantity": 0.1,
                "signal_id": "CLOSE_ONLY_DENIED",
            }
        )
        self.assertEqual(r1.status_code, 422)
        self.assertEqual(r1.json()["status"], "REQUIRES_REVIEW")

        # When CANDLE_CLOSE policy is explicitly enabled, close_price is used & recorded
        self.config.entry_price_policy = "CANDLE_CLOSE"
        self.config.allow_candle_close_execution = True
        self.config.save()
        r2 = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "action": "BUY",
                "close_price": 65000.0,
                "quantity": 0.1,
                "signal_id": "CLOSE_ONLY_ALLOWED",
            }
        )
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(r2.json()["price_source"], "close_price")
        self.assertEqual(r2.json()["execution_policy"], "CANDLE_CLOSE")

    def test_11_duplicate_webhook_by_signal_id(self):
        payload = {
            "strategy_id": "RSI_MACD_01",
            "symbol": "BTCUSDT",
            "action": "BUY",
            "strategy_order_price": 50000.0,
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

    def test_20_missing_tv_timestamp_is_not_substituted_with_system_clock(self):
        resp = self._post_webhook(
            {
                "strategy_id": "RSI_MACD_01",
                "symbol": "BTCUSDT",
                "action": "BUY",
                "strategy_order_price": 51000.0,
                "quantity": 0.1,
                "signal_id": "NO_TV_TS_01",
            }
        )
        self.assertEqual(resp.status_code, 201)
        sig = TradingSignal.objects.get(signal_id="NO_TV_TS_01")
        self.assertIsNone(sig.tradingview_timestamp)
        self.assertIsNotNone(sig.received_timestamp)
        self.assertIsNone(sig.linked_trade.tradingview_alert_timestamp)

    def test_secret_redacted_and_security_limits(self):
        r_unauth = self._post_webhook({"strategy_id": "RSI_MACD_01"}, headers={})
        self.assertEqual(r_unauth.status_code, 401)

        big_body = json.dumps({"strategy_id": "RSI_MACD_01", "pad": "x" * (settings.MAX_WEBHOOK_BODY_BYTES + 100)})
        r_big = self._post_webhook(None, raw=big_body)
        self.assertEqual(r_big.status_code, 413)

        payload = {
            "secret": self.secret,
            "strategy_id": "RSI_MACD_01",
            "symbol": "BTCUSDT",
            "action": "BUY",
            "execution_price": 60000.0,
            "signal_id": "SEC_REDACT_1",
        }
        resp = self._post_webhook(payload, headers={})
        self.assertEqual(resp.status_code, 201)
        sig = TradingSignal.objects.get(signal_id="SEC_REDACT_1")
        log = WebhookLog.objects.filter(signal=sig).first()
        self.assertEqual(sig.raw_payload.get("secret"), "[REDACTED]")
        self.assertNotIn(self.secret, log.raw_body)
