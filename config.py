"""Configuration for a DhanHQ historical-data-only NIFTY options backtest.

No live order functionality is included in this project.
"""
from datetime import datetime, timedelta, time


class NiftyBacktestConfig:
    # Paste a valid Dhan access token here. Keep this value private.
    access_token = ""

    # Dhan instrument identifiers
    underlying_name = "NIFTY"
    underlying_security_id = "13"  # NIFTY 50 index in Dhan's IDX_I segment
    underlying_exchange_segment = "IDX_I"
    option_exchange_segment = "NSE_FNO"
    option_instrument = "OPTIDX"

    # Contract selection
    option_type = "CE"  # "CE" or "PE"
    strike_offset_points = 100
    strike_step_points = 50
    lot_size = 65
    lots = 1

    # Data window and candle interval
    lookback_days = 90
    chunk_days = 30
    interval_minutes = "5"  # Dhan supports "1", "5", "15", "25", "60"

    # Strategy
    fast_ema = 9
    slow_ema = 21
    initial_sl_pts = 15.0
    trail_sl_pts = 12.0
    trail_sl_step_pts = 0.0  # 0 = continuous trailing; >0 = ratchet in steps
    tp_arm_pts = 25.0
    tp_trail_pts = 8.0

    # Execution assumptions
    slippage_points = 1.0  # Applied to TSL and TTP exits only
    fee_per_trade = 40.0   # Round-trip fee per completed position
    entry_time = time(9, 15)
    eod_exit_time = time(15, 20)

    # API
    scrip_master_url = "https://images.dhan.co/api-data/api-scrip-master.csv"
    intraday_url = "https://api.dhan.co/v2/charts/intraday"
    request_timeout_seconds = 45

    @classmethod
    def validate(cls):
        if not cls.access_token.strip():
            raise ValueError(
                "Set NiftyBacktestConfig.access_token in config.py before running."
            )
        if cls.option_type not in ("CE", "PE"):
            raise ValueError('option_type must be "CE" or "PE".')
        if cls.lot_size <= 0 or cls.lots <= 0:
            raise ValueError("lot_size and lots must be positive.")
        if cls.interval_minutes not in ("1", "5", "15", "25", "60"):
            raise ValueError("Unsupported Dhan intraday interval.")
