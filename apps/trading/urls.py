from django.urls import path
from apps.trading import views

app_name = "trading"

urlpatterns = [
    path("positions/", views.open_positions_view, name="open_positions"),
    path("positions/update-price/", views.update_price_view, name="update_price"),
    path("positions/<int:pk>/close/", views.manual_close_trade_view, name="manual_close"),
    path("positions/<int:pk>/sl-tp/", views.update_sl_tp_view, name="update_sl_tp"),
    path("trades/", views.trade_history_view, name="trade_history"),
    path("trades/export/", views.export_trades_csv_view, name="export_csv"),
    path("trades/<str:trade_id>/", views.trade_detail_view, name="trade_detail"),
]
