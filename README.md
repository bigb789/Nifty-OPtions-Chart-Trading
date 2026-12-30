# NIFTY ATM-100 Options Backtest Dashboard

Streamlit Community Cloud entry point: `app.py` (repository root).

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

## Trade data

Upload a completed backtest CSV in the app. Required columns: `date`, `symbol`, `side` (`BUY` or `SELL`), `entry_price`, `exit_price`, and `quantity`. Optional columns: `pnl` and `exit_reason`. If `pnl` is omitted, it is calculated from entry/exit prices, quantity, and side. A local `data/trades.csv` is also loaded automatically when present; the `data/` directory is intentionally git-ignored.

The dashboard reports net P&L, trade count, win rate, profit factor, maximum drawdown, equity curve, drawdown chart, exit-reason breakdown, and a downloadable processed `trades.csv`.

## Dhan token

Set `DHAN_ACCESS_TOKEN` as an environment variable locally, or add it under Streamlit Community Cloud app Settings → Secrets:

```toml
DHAN_ACCESS_TOKEN = "your-token"
```

The token is read from the environment first and then from `st.secrets`. Never commit `.env` or Streamlit secrets.

## Important scope note

This repository was empty when inspected. This commit adds a deployable dashboard shell, not a Dhan historical-data adapter or an options backtest strategy. The dashboard cannot produce authentic NIFTY ATM-100 results until a completed trade log is supplied or the backtest engine is added.
