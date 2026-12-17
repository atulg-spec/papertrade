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
from apps.trading.models import PriceSnapshot, Trade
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
            config.allow_fallback_price = form.cleaned_data["allow_fallback_price"]
            config.auto_trigger_sl_tp = form.cleaned_data["auto_trigger_sl_tp"]
            config.save()

            messages.success(request, "General settings updated.")
            return redirect("accounts:settings")
    else:
        form = GeneralSettingsForm(
            initial={
                "portfolio_name": portfolio.name,
                "display_timezone": request.user.display_timezone,
                "default_currency": portfolio.currency,
                "require_webhook_secret": config.require_webhook_secret,
                "auto_create_strategy": config.auto_create_strategy,
                "allow_fallback_price": config.allow_fallback_price,
                "auto_trigger_sl_tp": config.auto_trigger_sl_tp,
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
