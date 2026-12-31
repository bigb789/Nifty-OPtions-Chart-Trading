"""Provider adapters for normalized historical NIFTY option candles.

All providers return a DataFrame with the canonical columns and an IST
DatetimeIndex named timestamp. The timestamp column is retained as well.
"""
from pathlib import Path
from typing import Protocol, runtime_checkable

import pandas as pd

from config import NiftyBacktestConfig as Config
from dhan_client import DhanClient


CANONICAL_COLUMNS = [
    "timestamp", "open", "high", "low", "close", "volume",
    "contract_id", "expiry", "strike", "option_type",
]
IST = "Asia/Kolkata"


@runtime_checkable
class OptionDataProvider(Protocol):
    def get_contract_candles(
        self, symbol: str, expiry, strike, option_type: str,
        interval: int, start, end,
    ) -> pd.DataFrame:
        """Return normalized candles for the requested option contract."""
        ...


def normalize_candles(frame: pd.DataFrame, option_type: str) -> pd.DataFrame:
    """Normalize provider output to canonical columns and an IST time index."""
    if option_type not in ("CE", "PE"):
        raise ValueError("option_type must be CE or PE.")
    data = frame.copy()
    if "timestamp" not in data.columns:
        if isinstance(data.index, pd.DatetimeIndex):
            data["timestamp"] = data.index
        else:
            raise ValueError("Candle data must contain a timestamp column or DatetimeIndex.")

    timestamps = pd.to_datetime(data["timestamp"], errors="coerce")
    if timestamps.isna().any():
        raise ValueError("Candle data contains invalid timestamps.")
    if timestamps.dt.tz is None:
        timestamps = timestamps.dt.tz_localize(IST)
    else:
        timestamps = timestamps.dt.tz_convert(IST)
    data["timestamp"] = timestamps

    for column in ("open", "high", "low", "close"):
        if column not in data.columns:
            raise ValueError(f"Candle data missing required column: {column}")
        data[column] = pd.to_numeric(data[column], errors="coerce")
    if "volume" not in data.columns:
        data["volume"] = pd.NA
    data["volume"] = pd.to_numeric(data["volume"], errors="coerce")
    for column in ("contract_id", "expiry", "strike"):
        if column not in data.columns:
            data[column] = pd.NA
    data["expiry"] = pd.to_datetime(data["expiry"], errors="coerce").dt.date
    data["strike"] = pd.to_numeric(data["strike"], errors="coerce")
    if "spot" not in data.columns:
        data["spot"] = pd.NA
    else:
        data["spot"] = pd.to_numeric(data["spot"], errors="coerce")
    data["option_type"] = option_type
    data = data[CANONICAL_COLUMNS + ["spot"]]
    data = data.sort_values("timestamp").set_index("timestamp", drop=False)
    return data


class DhanOptionProvider:
    """Adapter over Dhan's rolling-options endpoint.

    Dhan's rolling ATM-relative endpoint does not guarantee fixed historical
    contract identity. contract_id and expiry therefore remain missing unless
    the provider response supplies them; this adapter must not invent them.
    """

    def __init__(self, client=None, access_token=None, expiry_flag="WEEK",
                 expiry_code=1, sleep_seconds=1.05):
        self.client = client or DhanClient(access_token or Config.access_token)
        self.expiry_flag = expiry_flag
        self.expiry_code = int(expiry_code)
        self.sleep_seconds = sleep_seconds

    def get_contract_candles(self, symbol, expiry, strike, option_type,
                             interval, start, end):
        if symbol.upper() not in ("NIFTY", "NIFTY 50"):
            raise ValueError("DhanOptionProvider currently supports NIFTY only.")
        frame = self.client.fetch_rolling_options(
            start, end, interval=interval, expiry_flag=self.expiry_flag,
            expiry_code=self.expiry_code, strike=strike,
            option_type=option_type, sleep_seconds=self.sleep_seconds,
        ).reset_index(names="timestamp")
        # Rolling API returns observed strike but not a verified fixed contract ID/expiry.
        frame["contract_id"] = pd.NA
        frame["expiry"] = pd.NA
        return normalize_candles(frame, option_type)


class StoloOptionProvider:
    """CSV adapter for a local Stolo (or equivalent) expired-contract export.

    Expected CSV columns are timestamp, OHLC, volume, contract_id, expiry,
    strike and option_type. An optional symbol column is filtered when present.
    """

    def __init__(self, csv_path):
        self.csv_path = Path(csv_path)

    def get_contract_candles(self, symbol, expiry, strike, option_type,
                             interval, start, end):
        if not self.csv_path.is_file():
            raise FileNotFoundError(f"Historical options CSV not found: {self.csv_path}")
        frame = pd.read_csv(self.csv_path)
        required = set(CANONICAL_COLUMNS)
        missing = required.difference(frame.columns)
        if missing:
            raise ValueError("CSV missing canonical columns: " + ", ".join(sorted(missing)))
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce")
        frame["expiry"] = pd.to_datetime(frame["expiry"], errors="coerce").dt.date
        frame["strike"] = pd.to_numeric(frame["strike"], errors="coerce")
        frame["option_type"] = frame["option_type"].astype(str).str.upper()
        if "symbol" in frame.columns:
            frame = frame[frame["symbol"].astype(str).str.upper() == symbol.upper()]
        frame = frame[frame["option_type"] == option_type.upper()]
        if strike is not None:
            frame = frame[frame["strike"] == float(strike)]
        if expiry is not None:
            requested_expiry = pd.Timestamp(expiry).date()
            frame = frame[frame["expiry"] == requested_expiry]
        start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
        if start_ts.tzinfo is None:
            start_ts = start_ts.tz_localize(IST)
        else:
            start_ts = start_ts.tz_convert(IST)
        if end_ts.tzinfo is None:
            end_ts = end_ts.tz_localize(IST)
        else:
            end_ts = end_ts.tz_convert(IST)
        frame_ts = frame["timestamp"]
        if frame_ts.dt.tz is None:
            frame_ts = frame_ts.dt.tz_localize(IST)
        else:
            frame_ts = frame_ts.dt.tz_convert(IST)
        frame["timestamp"] = frame_ts
        frame = frame[(frame["timestamp"] >= start_ts) & (frame["timestamp"] <= end_ts)]
        if frame.empty:
            raise ValueError("No CSV candles match the requested symbol/expiry/strike/side/window.")
        return normalize_candles(frame, option_type)
