"""Run a NIFTY rolling-expiry options backtest using Dhan's expired-options API."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from config import NiftyBacktestConfig as Config
from dhan_client import DhanClient
from strategy import run_backtest


def subtract_months(value, months):
    """Calendar-month subtraction without a third-party date dependency."""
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
        print("Please enter 1, 2, 3, or 4.")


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

    # Dhan's rolling-options endpoint treats toDate as non-inclusive.
    # Use today's date (not tomorrow) to avoid sending a future end date.
    end_dt = datetime.now(ZoneInfo("Asia/Kolkata"))
    start_dt = subtract_months(end_dt, months)
    end_exclusive = end_dt.replace(hour=0, minute=0, second=0, microsecond=0)

    # ATM-2 means two NIFTY strikes below the contemporaneous ATM (normally
    # 100 index points); unlike a fixed strike, it rolls with spot and expiry.
    rolling_strike = "ATM-2"
    expiry_flag = "WEEK"
    expiry_code = 1  # Dhan rolling-options API: 1=near, 2=next, 3=far.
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
        start_dt,
        end_exclusive,
        interval=Config.interval_minutes,
        expiry_flag=expiry_flag,
        expiry_code=expiry_code,
        strike=rolling_strike,
        option_type=option_type,
    )

    coverage = {
        "first_candle": str(candles.index.min()),
        "last_candle": str(candles.index.max()),
        "candles": int(len(candles)),
    }
    if "strike" in candles and candles["strike"].notna().any():
        coverage["historical_strikes"] = sorted(
            int(value) for value in candles["strike"].dropna().unique()
        )
    print("Actual candle coverage:", coverage)

    summary, trade_log = run_backtest(
        candles,
        slippage_pct=slippage_pct,
        capital=capital,
    )
    print("\nBACKTEST SUMMARY")
    print(summary)
    print("\nFULL TRADE LOG")
    if trade_log.empty:
        print("No qualifying trades in the downloaded candle history.")
    else:
        print(trade_log.to_string(index=False))

    print("\nDATA / MODEL NOTES")
    print(
        "This run uses Dhan's rolling expired-options series: ATM-2 is recalculated "
        "relative to spot and the near weekly expiry is selected through the API. "
        "The returned OHLC series is continuous by rolling strike/expiry, not one "
        "fixed absolute-strike contract. Confirm Dhan data entitlement and inspect "
        "the printed coverage before interpreting results. The backtest still "
        "models one continuous option-price series; it does not simulate actual "
        "expiry-day settlement, contract-specific lot-size changes, or every "
        "exchange charge."
    )


if __name__ == "__main__":
    main()
