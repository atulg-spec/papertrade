from django.urls import path
from apps.strategies import views

app_name = "strategies"

urlpatterns = [
    path("strategies/", views.strategy_list_view, name="list"),
    path("strategies/new/", views.strategy_create_view, name="create"),
    path("strategies/<int:pk>/", views.strategy_detail_view, name="detail"),
    path("strategies/<int:pk>/edit/", views.strategy_edit_view, name="edit"),
    path("strategies/<int:pk>/status/", views.strategy_toggle_status_view, name="toggle_status"),
    path("strategies/<int:pk>/delete/", views.strategy_delete_view, name="delete"),
]
