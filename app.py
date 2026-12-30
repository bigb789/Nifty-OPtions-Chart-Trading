import os
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv


load_dotenv()


st.set_page_config(page_title="NIFTY ATM-100 Options Backtest", page_icon="📈", layout="wide")

REQUIRED_COLUMNS = {"date", "symbol", "entry_price", "exit_price", "quantity", "side"}
ALIASES = {
    "timestamp": "date", "trade_date": "date", "instrument": "symbol",
    "tradingsymbol": "symbol", "entry": "entry_price", "entryprice": "entry_price",
    "exit": "exit_price", "exitprice": "exit_price", "qty": "quantity",
    "profit_loss": "pnl", "exitreason": "exit_reason",
}


def get_dhan_access_token():
    """Read the Dhan token from environment or Streamlit Cloud secrets."""
    token = os.environ.get("DHAN_ACCESS_TOKEN")
    if token:
        return token
    try:
        return st.secrets.get("DHAN_ACCESS_TOKEN")
    except (FileNotFoundError, RuntimeError):
        return None


def normalize_trades(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df.columns = [
        str(c).strip().lower().replace(" ", "_").replace("-", "_") for c in df.columns
    ]
    df = df.rename(columns={c: ALIASES.get(c, c) for c in df.columns})
    missing = REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise ValueError("CSV is missing required columns: " + ", ".join(sorted(missing)))

    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    for column in ("entry_price", "exit_price", "quantity"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    df["side"] = df["side"].astype(str).str.strip().str.upper()
    df = df.dropna(subset=["date", "entry_price", "exit_price", "quantity"])
    df = df[df["side"].isin(["BUY", "SELL"])].copy()

    if "pnl" in df.columns:
        df["pnl"] = pd.to_numeric(df["pnl"], errors="coerce")
    else:
        direction = df["side"].map({"BUY": 1, "SELL": -1})
        df["pnl"] = (df["exit_price"] - df["entry_price"]) * df["quantity"] * direction
    df = df.dropna(subset=["pnl"]).sort_values("date").reset_index(drop=True)
    if "exit_reason" not in df.columns:
        df["exit_reason"] = "Not specified"
    df["exit_reason"] = df["exit_reason"].fillna("Not specified").astype(str)
    df["equity"] = df["pnl"].cumsum()
    df["peak_equity"] = df["equity"].cummax().clip(lower=0)
    df["drawdown"] = df["equity"] - df["peak_equity"]
    return df


def make_template() -> bytes:
    columns = ["date", "symbol", "side", "entry_price", "exit_price",
               "quantity", "pnl", "exit_reason"]
    return pd.DataFrame(columns=columns).to_csv(index=False).encode("utf-8")


st.title("NIFTY ATM-100 Options Backtest")
st.caption("Trade analytics dashboard · Upload the completed backtest trade log to inspect results.")

with st.sidebar:
    st.header("Data")
    uploaded_file = st.file_uploader("Upload trades CSV", type=["csv"])
    st.download_button("Download CSV template", data=make_template(),
                       file_name="trades_template.csv", mime="text/csv",
                       use_container_width=True)
    st.divider()
    token_configured = bool(get_dhan_access_token())
    st.caption("Dhan access token: configured" if token_configured
               else "Dhan access token: not configured")

trades = None
load_error = None
if uploaded_file is not None:
    try:
        trades = normalize_trades(pd.read_csv(uploaded_file))
    except Exception as exc:
        load_error = str(exc)
else:
    local_file = Path("data/trades.csv")
    if local_file.exists():
        try:
            trades = normalize_trades(pd.read_csv(local_file))
        except Exception as exc:
            load_error = str(exc)

if load_error:
    st.error(f"Could not read the trade file: {load_error}")

if trades is None or trades.empty:
    st.info(
        "Upload a CSV containing the completed NIFTY ATM-100 backtest trades. "
        "This repository was empty when inspected, so it contains no backtest "
        "engine or trade-history file and cannot show genuine performance figures yet."
    )
    st.markdown(
        "Required columns: date, symbol, side (BUY or SELL), entry_price, "
        "exit_price, and quantity. An optional pnl column is used as supplied; "
        "otherwise P&L is calculated from entry/exit prices, quantity, and side. "
        "exit_reason is optional."
    )
    st.stop()

total_trades = len(trades)
total_pnl = float(trades["pnl"].sum())
wins = int((trades["pnl"] > 0).sum())
win_rate = wins / total_trades * 100 if total_trades else 0.0
gross_profit = float(trades.loc[trades["pnl"] > 0, "pnl"].sum())
gross_loss = abs(float(trades.loc[trades["pnl"] < 0, "pnl"].sum()))
profit_factor = gross_profit / gross_loss if gross_loss else (float("inf") if gross_profit else 0.0)
max_drawdown = float(trades["drawdown"].min())

st.subheader("Performance overview")
m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Net P&L", f"₹{total_pnl:,.2f}")
m2.metric("Total trades", f"{total_trades:,}")
m3.metric("Win rate", f"{win_rate:.1f}%")
m4.metric("Profit factor", "∞" if profit_factor == float("inf") else f"{profit_factor:.2f}")
m5.metric("Max drawdown", f"₹{max_drawdown:,.2f}")

left, right = st.columns(2)
with left:
    st.subheader("Equity curve")
    st.line_chart(trades.set_index("date")["equity"], y_label="Cumulative P&L (₹)", x_label="Date")
with right:
    st.subheader("Drawdown")
    st.area_chart(trades.set_index("date")["drawdown"], y_label="Drawdown (₹)", x_label="Date")

st.subheader("Exit-reason breakdown")
exit_summary = trades.groupby("exit_reason", dropna=False).agg(
    trades=("pnl", "size"), net_pnl=("pnl", "sum")
).sort_values("trades", ascending=False)
exit_summary["net_pnl"] = exit_summary["net_pnl"].round(2)
st.bar_chart(exit_summary["trades"], y_label="Number of trades")
st.dataframe(exit_summary, use_container_width=True)

st.subheader("Trade log")
display_columns = [c for c in [
    "date", "symbol", "side", "entry_price", "exit_price", "quantity",
    "pnl", "exit_reason", "equity", "drawdown"
] if c in trades.columns]
st.dataframe(trades[display_columns], use_container_width=True, hide_index=True)
st.download_button("Download trades.csv",
                   data=trades[display_columns].to_csv(index=False).encode("utf-8"),
                   file_name="trades.csv", mime="text/csv", use_container_width=True)
