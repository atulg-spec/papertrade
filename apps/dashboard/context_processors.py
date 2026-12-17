from django.utils import timezone


def navigation_context(request):
    """Provide global portfolio summary and webhook health to the top navigation bar."""
    if not request.user.is_authenticated:
        return {}

    from apps.webhooks.models import WebhookLog

    portfolio = request.user.get_active_portfolio()
    last_log = (
        WebhookLog.objects.filter(portfolio=portfolio)
        .order_by("-received_at")
        .first()
    )
    recent_failed = WebhookLog.objects.filter(
        portfolio=portfolio,
        http_status__gte=400,
    ).count()

    return {
        "active_portfolio": portfolio,
        "nav_last_webhook": last_log,
        "nav_failed_webhook_count": recent_failed,
        "nav_now": timezone.now(),
    }
