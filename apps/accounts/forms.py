import json
from zoneinfo import available_timezones
from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from apps.accounts.models import TradingConfiguration, User


COMMON_TIMEZONES = [
    ("UTC", "UTC"),
    ("America/New_York", "America/New_York (EST/EDT)"),
    ("America/Chicago", "America/Chicago (CST/CDT)"),
    ("Europe/London", "Europe/London (GMT/BST)"),
    ("Europe/Berlin", "Europe/Berlin (CET/CEST)"),
    ("Asia/Dubai", "Asia/Dubai (GST)"),
    ("Asia/Kolkata", "Asia/Kolkata (IST)"),
    ("Asia/Singapore", "Asia/Singapore (SGT)"),
    ("Asia/Tokyo", "Asia/Tokyo (JST)"),
    ("Australia/Sydney", "Australia/Sydney (AEST)"),
]

PERMITTED_PRICE_SOURCE_CHOICES = [
    ("strategy_order_price", "Strategy Fill Price (strategy_order_price / fill_price)"),
    ("execution_price", "Explicit Execution Price (execution_price)"),
    ("entry_price", "Explicit Entry Price (entry_price)"),
    ("exit_price", "Explicit Exit Price (exit_price)"),
    ("order_price", "Order Price (order_price)"),
    ("price", "Signal Price (price / current_price)"),
    ("close_price", "Candle Close (close / close_price)"),
]


class LoginForm(AuthenticationForm):
    username = forms.CharField(
        widget=forms.TextInput(attrs={"placeholder": "Username", "autocomplete": "username"})
    )
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={"placeholder": "Password", "autocomplete": "current-password"})
    )


class RegisterForm(UserCreationForm):
    email = forms.EmailField(required=False)

    class Meta:
        model = User
        fields = ("username", "email", "display_timezone", "default_currency")
        widgets = {
            "display_timezone": forms.Select(choices=COMMON_TIMEZONES),
        }


class GeneralSettingsForm(forms.Form):
    portfolio_name = forms.CharField(max_length=120)
    display_timezone = forms.ChoiceField(choices=COMMON_TIMEZONES)
    default_currency = forms.CharField(max_length=16)
    require_webhook_secret = forms.BooleanField(required=False)
    auto_create_strategy = forms.BooleanField(required=False)
    auto_trigger_sl_tp = forms.BooleanField(required=False)

    # TradingView Data & Execution Configuration
    entry_price_policy = forms.ChoiceField(choices=TradingConfiguration.EXECUTION_POLICY_CHOICES)
    exit_price_policy = forms.ChoiceField(choices=TradingConfiguration.EXECUTION_POLICY_CHOICES)
    entry_price_priority_text = forms.CharField(
        max_length=300,
        help_text="Comma-separated field order for Custom Priority (e.g. strategy_order_price, execution_price, entry_price, order_price, price, close_price).",
    )
    exit_price_priority_text = forms.CharField(
        max_length=300,
        help_text="Comma-separated field order for Custom Priority (e.g. strategy_order_price, execution_price, exit_price, order_price, price, close_price).",
    )
    permitted_price_sources = forms.MultipleChoiceField(
        choices=PERMITTED_PRICE_SOURCE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )
    allow_candle_close_execution = forms.BooleanField(required=False)
    quantity_source = forms.ChoiceField(choices=TradingConfiguration.QUANTITY_SOURCE_CHOICES)
    timestamp_source = forms.ChoiceField(choices=TradingConfiguration.TIMESTAMP_SOURCE_CHOICES)
    missing_price_behavior = forms.ChoiceField(choices=TradingConfiguration.MISSING_PRICE_BEHAVIOR_CHOICES)
    stale_price_minutes = forms.IntegerField(min_value=1, max_value=10080)
    default_commission_pct = forms.DecimalField(max_digits=8, decimal_places=4, min_value=0)
    default_slippage_pct = forms.DecimalField(max_digits=8, decimal_places=4, min_value=0)
    custom_field_mapping_json = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": '{"my_rsi_field": "rsi", "px": "execution_price"}'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tz_val = self.initial.get("display_timezone")
        if tz_val and tz_val not in dict(COMMON_TIMEZONES) and tz_val in available_timezones():
            self.fields["display_timezone"].choices = [(tz_val, tz_val)] + COMMON_TIMEZONES

    def clean_custom_field_mapping_json(self):
        raw = self.cleaned_data.get("custom_field_mapping_json", "").strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f"Invalid JSON in custom field mapping: {exc.msg}")
        if not isinstance(parsed, dict):
            raise forms.ValidationError("Custom field mapping must be a JSON object.")
        return {str(k): str(v) for k, v in parsed.items()}

    def clean_entry_price_priority_text(self):
        raw = self.cleaned_data["entry_price_priority_text"]
        items = [p.strip() for p in raw.split(",") if p.strip()]
        if not items:
            raise forms.ValidationError("Specify at least one entry price field.")
        return items

    def clean_exit_price_priority_text(self):
        raw = self.cleaned_data["exit_price_priority_text"]
        items = [p.strip() for p in raw.split(",") if p.strip()]
        if not items:
            raise forms.ValidationError("Specify at least one exit price field.")
        return items
