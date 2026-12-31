"""Run a Dhan rolling-options CE/PE backtest using NIFTY spot signals."""
from datetime import datetime
from zoneinfo import ZoneInfo
import json
import pandas as pd

from config import NiftyBacktestConfig as Config
from dhan_client import DhanClient
from data_provider import DhanOptionProvider
from strategy import run_dual_backtest


def subtract_months(value, months):
    import calendar
    month_index = value.month - 1 - months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def ask_choice():
    print("\nSelect backtest period:")
    print("1. 1 month\n2. 3 months\n3. 6 months\n4. 1 year")
    mapping = {"1": 1, "2": 3, "3": 6, "4": 12}
    while True:
        choice = input("Choose 1-4 [1]: ").strip() or "1"
        if choice in mapping:
            return mapping[choice]
        print("Please enter 1-4.")


def ask_float(label, default, minimum=0.0, maximum=None):
    while True:
        raw = input(f"{label} [{default}]: ").strip()
        try:
            value = float(raw) if raw else float(default)
            if value < minimum or (maximum is not None and value > maximum):
                raise ValueError
            return value
        except ValueError:
            upper = f" and <= {maximum}" if maximum is not None else ""
            print(f"Enter a valid number >= {minimum}{upper}.")


def coverage_for(frame):
    known = frame["strike"].dropna() if "strike" in frame else pd.Series(dtype=float)
    return {
        "first_candle": str(frame.index.min()),
        "last_candle": str(frame.index.max()),
        "candles": int(len(frame)),
        "strike_values": sorted(float(x) for x in known.unique()),
        "known_strike_candles": int(known.size),
        "unknown_strike_candles": int(frame["strike"].isna().sum()) if "strike" in frame else int(len(frame)),
        "strike_change_count": int((frame["strike"].ne(frame["strike"].shift()) &
                                    frame["strike"].notna() & frame["strike"].shift().notna()).sum())
                                  if "strike" in frame else 0,
    }


def main():
    Config.validate()
    months = ask_choice()
    slippage_pct = ask_float("Slippage percentage per side (e.g. 0.10)", 0.10,
                             minimum=0.0, maximum=20.0)
    capital = ask_float("Backtest capital in INR", 100000.0, minimum=1.0)

    # Use one common, completed-candle window for index and option data.
    interval_minutes = int(Config.interval_minutes)
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    end_dt = now.replace(second=0, microsecond=0)
    end_dt = end_dt.replace(
        minute=(end_dt.minute // interval_minutes) * interval_minutes
    )
    start_dt = subtract_months(end_dt, months).replace(
        hour=9, minute=15, second=0, microsecond=0
    )
    rolling_strike, expiry_flag, expiry_code = "ATM-2", "WEEK", 1

    print(f"\nFetching {months}-month NIFTY index and rolling CE/PE history...")
    print({
        "underlying_security_id": Config.underlying_security_id,
        "expiry_type": expiry_flag, "expiry_selection": "near",
        "rolling_strike": rolling_strike, "option_types": ["CE", "PE"],
        "signal_source": "Independent NIFTY 50 index candles EMA 9/21",
        "interval_minutes": Config.interval_minutes,
        "capital_inr": capital, "slippage_pct_each_side": slippage_pct,
    })

    client = DhanClient(Config.access_token)
    common = dict(
        interval=Config.interval_minutes, expiry_flag=expiry_flag,
        expiry_code=expiry_code, strike=rolling_strike,
    )
    index_candles = client.fetch_intraday(
        Config.underlying_security_id,
        Config.underlying_exchange_segment,
        "INDEX",
        start_dt,
        end_dt,
        interval=Config.interval_minutes,
    )
    option_provider = DhanOptionProvider(
        client=client, expiry_flag=expiry_flag, expiry_code=expiry_code
    )
    ce = option_provider.get_contract_candles(
        "NIFTY", expiry=None, strike=rolling_strike, option_type="CE",
        interval=Config.interval_minutes, start=start_dt, end=end_dt,
    )
    pe = option_provider.get_contract_candles(
        "NIFTY", expiry=None, strike=rolling_strike, option_type="PE",
        interval=Config.interval_minutes, start=start_dt, end=end_dt,
    )

    # Save both legs separately and align them by timestamp for the simulator.
    coverage = {
        "NIFTY_INDEX": {
            "first_candle": str(index_candles.index.min()),
            "last_candle": str(index_candles.index.max()),
            "candles": int(len(index_candles)),
        },
        "CE": coverage_for(ce),
        "PE": coverage_for(pe),
    }
    print("NIFTY index coverage:", coverage["NIFTY_INDEX"])
    print("CE coverage:", coverage["CE"])
    print("PE coverage:", coverage["PE"])

    summary, trade_log = run_dual_backtest(
        ce, pe, slippage_pct=slippage_pct, capital=capital,
        index_candles=index_candles,
    )
    ce_summary, ce_only_log = run_dual_backtest(
        ce, pe, slippage_pct=slippage_pct, capital=capital,
        trade_sides=("CE",), index_candles=index_candles,
    )
    pe_summary, pe_only_log = run_dual_backtest(
        ce, pe, slippage_pct=slippage_pct, capital=capital,
        trade_sides=("PE",), index_candles=index_candles,
    )
    diagnostics = {"dual_ce_pe": summary, "ce_only": ce_summary,
                   "pe_only": pe_summary}
    print("\nISOLATED SIDE DIAGNOSTICS (each starts with the same capital)")
    for label, result in diagnostics.items():
        print(label, {
            "trades": result["total_trades"],
            "net_pnl": result["net_pnl"],
            "win_rate_pct": result["win_rate_pct"],
            "max_drawdown": result["max_drawdown"],
            "boundary_exit_pnl": result["strike_boundary_exit_pnl"],
            "non_boundary_net_pnl": result["non_boundary_net_pnl"],
        })
    print("\nBACKTEST SUMMARY")
    print(summary)
    print("\nFULL TRADE LOG")
    print(trade_log.to_string(index=False) if not trade_log.empty
          else "No qualifying trades in the downloaded candle history.")

    with open("backtest_summary.json", "w", encoding="utf-8") as output:
        json.dump({"summary": summary, "diagnostics": diagnostics, "coverage": coverage, "settings": {
            "period_months": months, "slippage_pct_each_side": slippage_pct,
            "capital_inr": capital, "rolling_strike": rolling_strike,
            "expiry_flag": expiry_flag, "expiry_code": expiry_code,
            "option_types": ["CE", "PE"], "signal_source": "Independent NIFTY 50 index candles EMA 9/21",
            "interval_minutes": Config.interval_minutes,
            "fast_ema": Config.fast_ema, "slow_ema": Config.slow_ema,
        }}, output, indent=2, default=str)
    trade_log.to_csv("backtest_trades.csv", index=False)
    ce_only_log.to_csv("backtest_ce_only_trades.csv", index=False)
    pe_only_log.to_csv("backtest_pe_only_trades.csv", index=False)
    index_candles.to_csv("backtest_nifty_index_candles.csv")
    ce.to_csv("backtest_ce_candles.csv")
    pe.to_csv("backtest_pe_candles.csv")
    ce.join(pe, how="inner", lsuffix="_ce", rsuffix="_pe").to_csv("backtest_candles.csv")
    print("\nSaved: backtest_summary.json, backtest_trades.csv, backtest_ce_only_trades.csv, backtest_pe_only_trades.csv, backtest_nifty_index_candles.csv, backtest_ce_candles.csv, backtest_pe_candles.csv, backtest_candles.csv")

    print("\nMODEL NOTES")
    print("Bullish crossover on independently downloaded NIFTY 50 index candles buys ATM-2 CE; bearish crossover buys ATM-2 PE.")
    print("EMA signals use the actual NIFTY index close. Option OHLC drives entry, SL and trailing exits.")
    print("Dhan provider is a rolling-series adapter; contract_id and expiry remain unverified.")
    print("Dhan rolling data does not verify historical expiry/contract ID on every candle. This remains an approximation, not a contract-accurate execution simulation.")
    print("No live orders are placed.")


if __name__ == "__main__":
    main()
