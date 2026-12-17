from django import forms
from apps.strategies.models import Exchange, Strategy


class StrategyForm(forms.ModelForm):
    class Meta:
        model = Strategy
        fields = [
            "strategy_id",
            "name",
            "description",
            "indicator_name",
            "version",
            "tradingview_script_name",
            "exchange_code",
            "asset_class",
            "supported_symbols",
            "default_timeframe",
            "direction",
            "position_sizing_method",
            "default_capital_allocation",
            "default_trade_quantity",
            "stop_loss_pct",
            "take_profit_pct",
            "risk_reward_ratio",
            "max_open_positions",
            "max_daily_trades",
            "commission_pct",
            "slippage_pct",
            "close_on_opposite_signal",
            "status",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "supported_symbols": forms.TextInput(
                attrs={"placeholder": "e.g. BTCUSDT, ETHUSDT (blank = any)"}
            ),
        }

    def __init__(self, *args, portfolio=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.portfolio = portfolio

    def clean_strategy_id(self):
        sid = self.cleaned_data["strategy_id"].strip()
        if self.portfolio is not None:
            qs = Strategy.objects.filter(portfolio=self.portfolio, strategy_id=sid)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError(
                    f"Strategy ID '{sid}' already exists in this portfolio."
                )
        return sid

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.portfolio is not None:
            obj.portfolio = self.portfolio
        ex_code = (obj.exchange_code or "BINANCE").upper()
        obj.exchange_code = ex_code
        exchange, _ = Exchange.objects.get_or_create(
            code=ex_code,
            defaults={"name": ex_code.title(), "asset_class": obj.asset_class},
        )
        obj.exchange = exchange
        if commit:
            obj.save()
        return obj
