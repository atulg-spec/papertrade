from decimal import Decimal
from django import forms
from apps.accounts.models import TradingConfiguration


class RiskConfigurationForm(forms.ModelForm):
    initial_capital = forms.DecimalField(
        max_digits=20,
        decimal_places=2,
        min_value=Decimal("10.00"),
        help_text="Adjusting starting capital updates available balance by the capital delta.",
    )

    class Meta:
        model = TradingConfiguration
        fields = [
            "default_position_sizing",
            "default_capital_allocation",
            "default_trade_quantity",
            "max_risk_per_trade_pct",
            "max_daily_loss_pct",
            "max_open_positions",
            "max_daily_trades",
            "default_stop_loss_pct",
            "default_take_profit_pct",
            "default_commission_pct",
            "default_slippage_pct",
            "short_margin_pct",
        ]
