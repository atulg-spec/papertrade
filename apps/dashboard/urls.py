from django.urls import path
from apps.dashboard import views

app_name = "dashboard"

urlpatterns = [
    path("", views.overview_view, name="overview"),
    path("api/dashboard/", views.dashboard_data_api, name="dashboard_api"),
]
