from django.urls import path
from apps.analytics import views

app_name = "analytics"

urlpatterns = [
    path("analytics/", views.performance_analytics_view, name="performance"),
    path("risk/", views.risk_management_view, name="risk"),
    path("backtesting/", views.backtesting_evaluation_view, name="backtesting"),
]
