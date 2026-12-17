# PaperLab — TradingView Indicator Testing & Paper Trading Platform

PaperLab is a lightweight, monochromatic Django web application for receiving automated TradingView webhook alerts, simulating paper trades (LONG, SHORT, partial exits, SL/TP), maintaining a full audit ledger of signals and executions, and computing quantitative performance and risk analytics.

> **Disclaimer**: PaperLab is strictly a simulated paper-trading laboratory. It never connects to live brokers or executes real-money orders.

---

## Tech Stack

- **Backend**: Python 3.12+ / Django 6.x
- **Database**: SQLite (default) with PostgreSQL support via environment variables
- **Frontend**: HTML5, Django Templates, Tailwind CSS (CDN), Vanilla JavaScript
- **Charts & Icons**: Chart.js (CDN), Lucide Icons (CDN), Inter & JetBrains Mono fonts

---

## Quick Start (Local Development)

1. **Activate your virtual environment**:
   ```powershell
   .\env\Scripts\Activate.ps1
   ```
2. **Install dependencies** (if using a fresh environment):
   ```powershell
   pip install -r requirements.txt
   ```
3. **Run database migrations**:
   ```powershell
   python manage.py migrate
   ```
4. **Seed demonstration data** (creates `demo` / `papertrade123` and replays realistic webhooks through the paper engine):
   ```powershell
   python manage.py seed_demo --reset
   ```
5. **Start the development server**:
   ```powershell
   python manage.py runserver
   ```
6. Open `http://127.0.0.1:8000/` and sign in with `demo` / `papertrade123` (or create a new account at `/accounts/register/`).

---

## Running Automated Tests

```powershell
python manage.py test apps -v 2
```

---

## PostgreSQL Configuration (Optional)

Set the following environment variables before running migrations:

- `DATABASE_ENGINE=postgresql`
- `POSTGRES_DB=papertrade`
- `POSTGRES_USER=papertrade`
- `POSTGRES_PASSWORD=your_password`
- `POSTGRES_HOST=localhost`
- `POSTGRES_PORT=5432`

Uncomment `psycopg[binary]>=3.2` in `requirements.txt` and install it.

---

## TradingView Webhook Setup Instructions

1. Open **Webhook Settings** (`/webhooks/config/`) inside PaperLab.
2. Copy your **Webhook URL**: `https://<your-domain>/webhook/tradingview/` (for local testing with TradingView, expose port 8000 with a tunnel such as Cloudflare Tunnel or ngrok).
3. Reveal & copy your **Webhook Secret Token**.
4. In TradingView, create an Alert on your indicator or Pine Script strategy:
   - Set **Webhook URL** to your endpoint (`?token=<YOUR_SECRET>` if using URL auth, or include `"secret": "<YOUR_SECRET>"` in the JSON body; header `X-Webhook-Secret` is also supported for API/script callers).
   - Set **Message** to `{{strategy.order.alert_message}}` when using the built-in Pine Script v5 template from `/webhooks/config/`, or paste a JSON payload such as:

```json
{
  "strategy_id": "RSI_MACD_01",
  "strategy_name": "RSI MACD Strategy",
  "indicator": "RSI + MACD",
  "symbol": "{{ticker}}",
  "exchange": "{{exchange}}",
  "timeframe": "{{interval}}",
  "action": "BUY",
  "price": {{close}},
  "quantity": 0.01,
  "timestamp": "{{timenow}}",
  "signal_id": "RSI_MACD_01_{{ticker}}_{{time}}",
  "comment": "TradingView automated alert"
}
```

### Supported Actions
- `BUY`: Opens a `LONG` paper position.
- `SELL`: Closes or partially closes open `LONG` positions (FIFO). Unmatched sells are flagged as `UNMATCHED`.
- `SHORT`: Opens a `SHORT` paper position.
- `COVER`: Closes or partially closes open `SHORT` positions (FIFO).
- `CLOSE`: Closes open `LONG` or `SHORT` positions (honoring `previous_market_position` if provided).

---

## Trading Calculation Conventions

- **Long Gross P&L** = `(Exit Execution Price - Entry Execution Price) × Quantity`
- **Short Gross P&L** = `(Entry Execution Price - Exit Execution Price) × Quantity`
- **Slippage**: Applied adversely at entry and exit (`entry_execution_price`, `exit_execution_price`) and tracked separately in `entry_slippage` / `exit_slippage`.
- **Net P&L** = `Gross P&L - Proportional Entry Fees - Exit Fees`
- **Return % (ROI)**: `Net P&L ÷ Invested Capital × 100`.
  - For **LONG** trades, `Invested Capital = Entry Execution Price × Quantity`.
  - For **SHORT** trades, `Invested Capital = Position Notional × (short_margin_pct / 100)` (configurable under **Risk Management**, default `100%` collateralized).
- **Partial Exits**: Each partial close creates an independent `TradeExecution` row and aggregates realized P&L, fees, slippage, and weighted-average exit price onto the parent `Trade`.
