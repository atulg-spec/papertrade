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
    allow_fallback_price = forms.BooleanField(required=False)
    auto_trigger_sl_tp = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tz_val = self.initial.get("display_timezone")
        if tz_val and tz_val not in dict(COMMON_TIMEZONES) and tz_val in available_timezones():
            self.fields["display_timezone"].choices = [(tz_val, tz_val)] + COMMON_TIMEZONES
