"""Run a Dhan rolling-options backtest with strike-boundary safeguards."""
from datetime import datetime
from zoneinfo import ZoneInfo
import json

from config import NiftyBacktestConfig as Config
from dhan_client import DhanClient
from strategy import run_backtest


def subtract_months(value, months):
    import calendar
    month_index = value.month - 1 - months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def ask_choice():
    print("\nSelect backtest period:")
    print("1. 1 month")
    print("2. 3 months")
    print("3. 6 months")
    print("4. 1 year")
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


def main():
    Config.validate()
    months = ask_choice()
    slippage_pct = ask_float("Slippage percentage per side (e.g. 0.10)", 0.10,
                             minimum=0.0, maximum=20.0)
    capital = ask_float("Backtest capital in INR", 100000.0, minimum=1.0)

    end_dt = datetime.now(ZoneInfo("Asia/Kolkata"))
    start_dt = subtract_months(end_dt, months)
    end_exclusive = end_dt.replace(hour=0, minute=0, second=0, microsecond=0)

    rolling_strike = "ATM-2"
    expiry_flag = "WEEK"
    expiry_code = 1
    option_type = Config.option_type

    print(f"\nFetching {months}-month NIFTY rolling options history...")
    print({
        "underlying_security_id": Config.underlying_security_id,
        "expiry_type": expiry_flag,
        "expiry_selection": "near",
        "rolling_strike": rolling_strike,
        "option_type": option_type,
        "interval_minutes": Config.interval_minutes,
        "capital_inr": capital,
        "slippage_pct_each_side": slippage_pct,
    })

    client = DhanClient(Config.access_token)
    candles = client.fetch_rolling_options(
        start_dt, end_exclusive, interval=Config.interval_minutes,
        expiry_flag=expiry_flag, expiry_code=expiry_code,
        strike=rolling_strike, option_type=option_type,
    )

    coverage = {
        "first_candle": str(candles.index.min()),
        "last_candle": str(candles.index.max()),
        "candles": int(len(candles)),
    }
    if "strike" in candles.columns:
        known = candles["strike"].dropna()
        coverage["strike_values"] = sorted(float(x) for x in known.unique())
        coverage["known_strike_candles"] = int(known.size)
        coverage["unknown_strike_candles"] = int(candles["strike"].isna().sum())
        coverage["strike_change_count"] = int(
            (candles["strike"].ne(candles["strike"].shift())
             & candles["strike"].notna() & candles["strike"].shift().notna()).sum()
        )
    else:
        coverage["strike_values"] = "not supplied by Dhan"
    print("Actual candle coverage:", coverage)

    summary, trade_log = run_backtest(
        candles, slippage_pct=slippage_pct, capital=capital
    )
    print("\nBACKTEST SUMMARY")
    print(summary)
    print("\nFULL TRADE LOG")
    if trade_log.empty:
        print("No qualifying trades in the downloaded candle history.")
    else:
        print(trade_log.to_string(index=False))

    # Persist the latest completed backtest for the Streamlit dashboard.
    with open("backtest_summary.json", "w", encoding="utf-8") as output:
        json.dump({"summary": summary, "coverage": coverage, "settings": {
            "period_months": months, "slippage_pct_each_side": slippage_pct,
            "capital_inr": capital, "rolling_strike": rolling_strike,
            "expiry_flag": expiry_flag, "expiry_code": expiry_code,
            "option_type": option_type, "interval_minutes": Config.interval_minutes,
            "fast_ema": Config.fast_ema, "slow_ema": Config.slow_ema,
        }}, output, indent=2, default=str)
    trade_log.to_csv("backtest_trades.csv", index=False)
    candles.to_csv("backtest_candles.csv")
    print("\\nSaved dashboard files: backtest_summary.json, backtest_trades.csv, backtest_candles.csv")

    print("\nDATA / MODEL LIMITATIONS")
    print(
        "EMA values and crossover signals reset at each observed strike change. "
        "Open positions close at the previous candle close when the observed "
        "strike changes, and entries are blocked on unknown-strike candles. "
        "This reduces contamination from visible strike rolls. Dhan's rolling "
        "response does not expose a verified historical expiry/contract ID for "
        "every candle, so expiry changes without a strike change cannot be "
        "detected. This remains a rolling-series approximation, not a "
        "contract-accurate historical execution simulation. It does not model "
        "expiry settlement, historical lot-size changes, bid/ask spreads, or "
        "every exchange charge. Do not interpret this as validated live "
        "strategy performance."
    )


if __name__ == "__main__":
    main()
