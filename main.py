"""Run period-selectable NIFTY ATM-100 historical options backtests. No orders are placed."""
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

    client = DhanClient(Config.access_token)
    end_dt = datetime.now(ZoneInfo("Asia/Kolkata"))
    start_dt = subtract_months(end_dt, months)

    print(f"\nFetching {months}-month NIFTY spot history...")
    spot = client.fetch_intraday(
        Config.underlying_security_id,
        Config.underlying_exchange_segment,
        "INDEX",
        start_dt,
        end_dt,
        interval=Config.interval_minutes,
    )
    latest_spot = float(spot["close"].dropna().iloc[-1])
    atm = int(round(latest_spot / Config.strike_step_points)
              * Config.strike_step_points)
    selected_strike = atm - Config.strike_offset_points

    master = client.fetch_scrip_master()
    contract = client.select_option_contract(
        master, selected_strike, Config.option_type, as_of=end_dt.date()
    )

    print("Selected contract:", {
        "underlying": "NIFTY 50",
        "latest_spot": round(latest_spot, 2),
        "rounded_atm": atm,
        "selected_strike": selected_strike,
        "option_type": Config.option_type,
        "security_id": contract["security_id"],
        "expiry": str(contract["expiry"].date()),
        "quantity": Config.lot_size * Config.lots,
        "capital_inr": capital,
        "slippage_pct_each_side": slippage_pct,
    })

    print(f"Fetching {months}-month option candles in 30-day chunks...")
    option_candles = client.fetch_intraday(
        contract["security_id"],
        Config.option_exchange_segment,
        Config.option_instrument,
        start_dt,
        end_dt,
        interval=Config.interval_minutes,
    )
    print("Actual candle coverage:", {
        "first_candle": str(option_candles.index.min()),
        "last_candle": str(option_candles.index.max()),
        "candles": int(len(option_candles)),
    })

    summary, trade_log = run_backtest(
        option_candles,
        quantity=Config.lot_size * Config.lots,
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

    print("\nDATA COVERAGE WARNING")
    print(
        "This run uses one currently selected option securityId. If the contract "
        "expired or was listed partway through the selected period, the actual "
        "option candle coverage may be shorter than the requested period. "
        "Do not interpret missing history as a complete 3/6/12-month rolling "
        "options backtest. Full rolling-expiry history needs historical contract "
        "mapping and an expiry-roll rule."
    )


if __name__ == "__main__":
    main()
