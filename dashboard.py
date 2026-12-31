"""Streamlit dashboard for completed NIFTY rolling-options backtests.

Run with: streamlit run dashboard.py
This dashboard reads local output files created by main.py. It does not
connect to Dhan or place orders.
"""
import json
from pathlib import Path

import pandas as pd
import streamlit as st


st.set_page_config(page_title="NIFTY Options Backtest", page_icon="📈", layout="wide")
SUMMARY_FILE = Path("backtest_summary.json")
TRADES_FILE = Path("backtest_trades.csv")
CANDLES_FILE = Path("backtest_candles.csv")


@st.cache_data
def load_results():
    if not SUMMARY_FILE.exists() or not TRADES_FILE.exists():
        return None, pd.DataFrame(), pd.DataFrame()
    with SUMMARY_FILE.open("r", encoding="utf-8") as source:
        metadata = json.load(source)
    trades = pd.read_csv(TRADES_FILE)
    candles = pd.read_csv(CANDLES_FILE) if CANDLES_FILE.exists() else pd.DataFrame()
    for column in ("entry_time", "exit_time"):
        if column in trades.columns:
            trades[column] = pd.to_datetime(trades[column], errors="coerce")
    if "net_pnl" in trades.columns:
        trades["net_pnl"] = pd.to_numeric(trades["net_pnl"], errors="coerce").fillna(0)
        trades = trades.sort_values("exit_time").reset_index(drop=True)
        trades["equity"] = trades["net_pnl"].cumsum()
        trades["peak_equity"] = trades["equity"].cummax().clip(lower=0)
        trades["drawdown"] = trades["equity"] - trades["peak_equity"]
    return metadata, trades, candles


def money(value):
    return f"₹{float(value):,.2f}"


st.title("NIFTY Options Backtest Dashboard")
st.caption("Historical analysis only · No live trading or order execution")

with st.sidebar:
    st.header("Dashboard")
    if st.button("Refresh results", use_container_width=True):
        st.cache_data.clear()
        st.rerun()
    st.caption("Run the backtest first, then refresh this dashboard.")

metadata, trades, candles = load_results()
if metadata is None:
    st.info(
        "No completed backtest output found. Run python main.py and allow it "
        "to finish. It will create backtest_summary.json and backtest_trades.csv "
        "in this folder."
    )
    st.stop()

summary = metadata.get("summary", {})
coverage = metadata.get("coverage", {})
settings = metadata.get("settings", {})

st.subheader("Latest run")
a, b, c, d = st.columns(4)
a.metric("Period", f"{settings.get('period_months', '—')} months")
b.metric("Options", "CE + PE")
c.metric("Rolling strike", str(settings.get("rolling_strike", "—")))
d.metric("Candle interval", f"{settings.get('interval_minutes', '—')} min")

st.subheader("Performance overview")
total_pnl = float(summary.get("net_pnl", 0))
win_rate = float(summary.get("win_rate_pct", 0))
total_trades = int(summary.get("total_trades", len(trades)))
gross_profit = float(trades.loc[trades["net_pnl"] > 0, "net_pnl"].sum()) if not trades.empty else 0
gross_loss = abs(float(trades.loc[trades["net_pnl"] < 0, "net_pnl"].sum())) if not trades.empty else 0
profit_factor = gross_profit / gross_loss if gross_loss else (float("inf") if gross_profit else 0)
pf_text = "∞" if profit_factor == float("inf") else f"{profit_factor:.2f}"

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Net P&L", money(total_pnl))
m2.metric("Return on capital", f"{float(summary.get('return_on_capital_pct', 0)):.2f}%")
m3.metric("Win rate", f"{win_rate:.2f}%")
m4.metric("Total trades", f"{total_trades:,}")
m5.metric("Profit factor", pf_text)

m6, m7, m8, m9 = st.columns(4)
m6.metric("Max drawdown", money(summary.get("max_drawdown", 0)))
m7.metric("Capital", money(summary.get("capital", 0)))
m8.metric("Max deployed", money(summary.get("max_capital_deployed", 0)))
m9.metric("Skipped entries", int(summary.get("entries_skipped_insufficient_capital", 0)))

st.subheader("Reliability checks")
r1, r2, r3 = st.columns(3)
r1.metric("Boundary-exit P&L", money(summary.get("strike_boundary_exit_pnl", 0)))
r2.metric("P&L excluding boundary exits", money(summary.get("non_boundary_net_pnl", total_pnl)))
r3.metric("Non-boundary trades", int(summary.get("non_boundary_trade_count", total_trades)))
st.caption("Boundary-exit P&L is shown separately because rolling data does not confirm the exact historical contract or expiry.")
if "ce_net_pnl" in summary or "pe_net_pnl" in summary:
    side_rows = []
    for side in ("CE", "PE"):
        side_rows.append({
            "Option side": side,
            "Trades": int(summary.get(f"{side.lower()}_trade_count", 0)),
            "Net P&L": money(summary.get(f"{side.lower()}_net_pnl", 0)),
        })
    st.dataframe(pd.DataFrame(side_rows), use_container_width=True, hide_index=True)

if not trades.empty:
    st.subheader("Equity curve and drawdown")
    left, right = st.columns(2)
    with left:
        st.line_chart(trades.set_index("exit_time")["equity"], y_label="Cumulative net P&L (₹)")
    with right:
        st.area_chart(trades.set_index("exit_time")["drawdown"], y_label="Drawdown (₹)")

    st.subheader("Trade distribution")
    left, right = st.columns(2)
    with left:
        outcomes = pd.Series({
            "Winning": int((trades["net_pnl"] > 0).sum()),
            "Losing": int((trades["net_pnl"] < 0).sum()),
            "Breakeven": int((trades["net_pnl"] == 0).sum()),
        })
        st.bar_chart(outcomes, y_label="Number of trades")
    with right:
        if "reason" in trades.columns:
            reasons = trades.groupby("reason").agg(
                trades=("net_pnl", "size"), net_pnl=("net_pnl", "sum")
            ).sort_values("trades", ascending=False)
            st.bar_chart(reasons["trades"], y_label="Trades by exit reason")
            st.dataframe(reasons.round(2), use_container_width=True)

    st.subheader("Daily performance")
    daily = trades.dropna(subset=["exit_time"]).copy()
    if not daily.empty:
        daily["day"] = daily["exit_time"].dt.date
        st.bar_chart(daily.groupby("day")["net_pnl"].sum(), y_label="Daily net P&L (₹)")

    st.subheader("Trade log")
    reasons_available = sorted(trades["reason"].dropna().astype(str).unique()) if "reason" in trades.columns else []
    selected_reasons = st.multiselect("Filter exit reasons", reasons_available, default=reasons_available)
    filtered = trades[trades["reason"].astype(str).isin(selected_reasons)] if "reason" in trades.columns else trades
    st.dataframe(filtered, use_container_width=True, hide_index=True)
    st.download_button(
        "Download filtered trade log",
        data=filtered.to_csv(index=False).encode("utf-8"),
        file_name="nifty_backtest_trades.csv",
        mime="text/csv",
    )
else:
    st.warning("The latest run completed with no qualifying trades.")

st.subheader("Data coverage and model safeguards")
index_coverage = coverage.get("NIFTY_INDEX", {})
st.markdown("**NIFTY 50 index signal data**")
ix1, ix2, ix3 = st.columns(3)
ix1.metric("Index candles", int(index_coverage.get("candles", 0)))
ix2.write("First candle: " + str(index_coverage.get("first_candle", "Not available")))
ix3.write("Last candle: " + str(index_coverage.get("last_candle", "Not available")))
st.write("Signal source:", summary.get("signal_source", settings.get("signal_source", "Not reported")))
coverage_cols = st.columns(4)
for side in ("CE", "PE"):
    side_coverage = coverage.get(side, {})
    st.markdown(f"**{side} data coverage**")
    coverage_cols = st.columns(4)
    coverage_cols[0].metric("Candles", int(side_coverage.get("candles", 0)))
    coverage_cols[1].metric("Known-strike candles", int(side_coverage.get("known_strike_candles", 0)))
    coverage_cols[2].metric("Unknown-strike candles", int(side_coverage.get("unknown_strike_candles", 0)))
    coverage_cols[3].metric("Strike changes", int(side_coverage.get("strike_change_count", 0)))
    st.write("First candle:", side_coverage.get("first_candle", "Not available"))
    st.write("Last candle:", side_coverage.get("last_candle", "Not available"))
    st.write("Observed strikes:", side_coverage.get("strike_values", "Not supplied by Dhan"))
st.write("Strike-boundary protection:", summary.get("strike_boundary_protection", "Not reported"))
st.write("Strike-boundary exits:", summary.get("strike_boundary_exits", 0))
st.warning(
    "Dhan rolling-option history is an approximation. Strike-boundary resets "
    "cannot verify expiry or contract identity when those fields are absent. "
    "Results are not contract-accurate execution evidence or a guarantee of future returns."
)

with st.expander("Backtest configuration"):
    st.json(settings)
with st.expander("Raw summary"):
    st.json(summary)

if not candles.empty:
    with st.expander("Underlying downloaded candle data"):
        st.dataframe(candles.tail(500), use_container_width=True, hide_index=True)
