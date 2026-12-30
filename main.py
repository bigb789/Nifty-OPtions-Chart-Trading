"""Run the NIFTY ATM-100 historical options backtest. No orders are placed."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from config import NiftyBacktestConfig as Config
from dhan_client import DhanClient
from strategy import run_backtest


def main():
    Config.validate()
    client = DhanClient(Config.access_token)

    end_dt = datetime.now(ZoneInfo("Asia/Kolkata"))
    start_dt = end_dt - timedelta(days=Config.lookback_days)

    # Pull NIFTY 50 spot candles to calculate the current ATM-100 strike.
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
        "configured_quantity": Config.lot_size * Config.lots,
        "master_lot_size": contract["master_lot_size"],
    })

    option_candles = client.fetch_intraday(
        contract["security_id"],
        Config.option_exchange_segment,
        Config.option_instrument,
        start_dt,
        end_dt,
        interval=Config.interval_minutes,
    )
    summary, trade_log = run_backtest(
        option_candles, quantity=Config.lot_size * Config.lots
    )

    print("\nBACKTEST SUMMARY")
    print(summary)
    print("\nFULL TRADE LOG")
    if trade_log.empty:
        print("No qualifying trades in the downloaded candle history.")
    else:
        print(trade_log.to_string(index=False))


if __name__ == "__main__":
    main()
