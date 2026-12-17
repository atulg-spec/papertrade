import json
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core.management import call_command
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.forms import GeneralSettingsForm, LoginForm, RegisterForm
from apps.accounts.models import TradingConfiguration
from apps.analytics.models import DailyPerformance
from apps.trading.models import Trade
from apps.webhooks.models import TradingSignal, WebhookLog


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:overview")
    form = LoginForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user())
        next_url = request.GET.get("next") or "dashboard:overview"
        return redirect(next_url)
    return render(request, "accounts/login.html", {"form": form})


def register_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:overview")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.get_active_portfolio()
        login(request, user)
        messages.success(request, "Account and primary paper portfolio created.")
        return redirect("dashboard:overview")
    return render(request, "accounts/register.html", {"form": form})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("accounts:login")


@login_required
def settings_view(request):
    portfolio = request.user.get_active_portfolio()
    config, _ = TradingConfiguration.objects.get_or_create(portfolio=portfolio)

    if request.method == "POST":
        form = GeneralSettingsForm(request.POST)
        if form.is_valid():
            portfolio.name = form.cleaned_data["portfolio_name"]
            portfolio.currency = form.cleaned_data["default_currency"].upper()
            portfolio.save(update_fields=["name", "currency", "updated_at"])

            request.user.display_timezone = form.cleaned_data["display_timezone"]
            request.user.default_currency = form.cleaned_data["default_currency"].upper()
            request.user.save(update_fields=["display_timezone", "default_currency"])

            config.require_webhook_secret = form.cleaned_data["require_webhook_secret"]
            config.auto_create_strategy = form.cleaned_data["auto_create_strategy"]
            config.auto_trigger_sl_tp = form.cleaned_data["auto_trigger_sl_tp"]

            config.entry_price_policy = form.cleaned_data["entry_price_policy"]
            config.exit_price_policy = form.cleaned_data["exit_price_policy"]
            config.entry_price_priority = form.cleaned_data["entry_price_priority_text"]
            config.exit_price_priority = form.cleaned_data["exit_price_priority_text"]
            config.permitted_price_sources = form.cleaned_data["permitted_price_sources"]
            config.allow_candle_close_execution = form.cleaned_data["allow_candle_close_execution"]
            config.quantity_source = form.cleaned_data["quantity_source"]
            config.timestamp_source = form.cleaned_data["timestamp_source"]
            config.missing_price_behavior = form.cleaned_data["missing_price_behavior"]
            config.stale_price_minutes = form.cleaned_data["stale_price_minutes"]
            config.default_commission_pct = form.cleaned_data["default_commission_pct"]
            config.default_slippage_pct = form.cleaned_data["default_slippage_pct"]
            config.custom_field_mapping = form.cleaned_data["custom_field_mapping_json"]
            config.save()

            messages.success(request, "Workspace and TradingView data configuration saved.")
            return redirect("accounts:settings")
    else:
        form = GeneralSettingsForm(
            initial={
                "portfolio_name": portfolio.name,
                "display_timezone": request.user.display_timezone,
                "default_currency": portfolio.currency,
                "require_webhook_secret": config.require_webhook_secret,
                "auto_create_strategy": config.auto_create_strategy,
                "auto_trigger_sl_tp": config.auto_trigger_sl_tp,
                "entry_price_policy": config.entry_price_policy,
                "exit_price_policy": config.exit_price_policy,
                "entry_price_priority_text": ", ".join(config.entry_price_priority or []),
                "exit_price_priority_text": ", ".join(config.exit_price_priority or []),
                "permitted_price_sources": config.permitted_price_sources or [],
                "allow_candle_close_execution": config.allow_candle_close_execution,
                "quantity_source": config.quantity_source,
                "timestamp_source": config.timestamp_source,
                "missing_price_behavior": config.missing_price_behavior,
                "stale_price_minutes": config.stale_price_minutes,
                "default_commission_pct": config.default_commission_pct,
                "default_slippage_pct": config.default_slippage_pct,
                "custom_field_mapping_json": json.dumps(config.custom_field_mapping or {}, indent=2),
            }
        )

    return render(
        request,
        "accounts/settings.html",
        {
            "form": form,
            "portfolio": portfolio,
            "config": config,
        },
    )


@login_required
@require_POST
def reset_portfolio_view(request):
    portfolio = request.user.get_active_portfolio()
    Trade.objects.filter(portfolio=portfolio).delete()
    TradingSignal.objects.filter(portfolio=portfolio).delete()
    WebhookLog.objects.filter(portfolio=portfolio).delete()
    DailyPerformance.objects.filter(portfolio=portfolio).delete()
    portfolio.available_balance = portfolio.initial_capital
    portfolio.realized_pnl = Decimal("0.00000000")
    portfolio.save(update_fields=["available_balance", "realized_pnl", "updated_at"])
    messages.success(request, "Portfolio trades, signals, and balance reset to initial capital.")
    return redirect("accounts:settings")


@login_required
@require_POST
def load_demo_data_view(request):
    call_command("seed_demo", username=request.user.username, reset=True)
    messages.success(request, "Demonstration strategies, webhook signals, and paper trades loaded.")
    return redirect("dashboard:overview")
