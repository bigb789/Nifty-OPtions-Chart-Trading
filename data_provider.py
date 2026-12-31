"""Provider adapters for normalized historical NIFTY option candles.

All providers return canonical candles with Asia/Kolkata timestamps. The ZIP
adapter reads fixed-contract files from the user's local historical archive.
"""
import io
import re
import zipfile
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


def _as_ist(value):
    stamp = pd.Timestamp(value)
    return stamp.tz_localize(IST) if stamp.tzinfo is None else stamp.tz_convert(IST)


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

    The rolling ATM-relative endpoint does not guarantee fixed historical
    contract identity, so contract_id and expiry remain missing.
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
        frame["contract_id"] = pd.NA
        frame["expiry"] = pd.NA
        return normalize_candles(frame, option_type)


class StoloOptionProvider:
    """CSV adapter for a consolidated fixed-contract historical export."""

    def __init__(self, csv_path):
        self.csv_path = str(csv_path)

    def get_contract_candles(self, symbol, expiry, strike, option_type,
                             interval, start, end):
        try:
            frame = pd.read_csv(self.csv_path)
        except FileNotFoundError:
            raise FileNotFoundError(f"Historical options CSV not found: {self.csv_path}")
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
            frame = frame[frame["expiry"] == pd.Timestamp(expiry).date()]
        frame["timestamp"] = frame["timestamp"].apply(_as_ist)
        frame = frame[(frame["timestamp"] >= _as_ist(start)) &
                      (frame["timestamp"] <= _as_ist(end))]
        if frame.empty:
            raise ValueError("No CSV candles match the requested symbol/expiry/strike/side/window.")
        return normalize_candles(frame, option_type)


class ZipOptionDataProvider:
    """Read individual fixed-contract option CSVs and matching spot CSVs from ZIP.

    Expected members look like YYYYMMDD/25000CE_YYYYMMDD.csv and
    YYYYMMDD/nifty_spot.csv. Naive source timestamps are interpreted as IST.
    One-minute data is resampled to the requested interval; zero-volume bars
    are retained and remain visible to downstream validation.
    """

    _contract_pattern = re.compile(
        r"(?P<strike>\d+(?:\.\d+)?)(?P<side>CE|PE)_(?P<expiry>\d{8})\.csv$",
        re.IGNORECASE,
    )

    def __init__(self, zip_path):
        self.zip_path = str(zip_path)

    def _read_member(self, archive, member):
        with archive.open(member) as source:
            return pd.read_csv(io.BytesIO(source.read()))

    def get_contract_candles(self, symbol, expiry, strike, option_type,
                             interval, start, end):
        if symbol.upper() not in ("NIFTY", "NIFTY 50"):
            raise ValueError("ZipOptionDataProvider currently supports NIFTY only.")
        side = option_type.upper()
        if side not in ("CE", "PE"):
            raise ValueError("option_type must be CE or PE.")
        interval = int(interval)
        if interval < 1:
            raise ValueError("interval must be a positive number of minutes.")
        requested_expiry = pd.Timestamp(expiry).strftime("%Y%m%d") if expiry is not None else None
        requested_strike = float(strike) if strike is not None else None
        start_ts, end_ts = _as_ist(start), _as_ist(end)

        with zipfile.ZipFile(self.zip_path, "r") as archive:
            matches = []
            for member in archive.namelist():
                if member.endswith("/"):
                    continue
                match = self._contract_pattern.search(member)
                if not match:
                    continue
                file_expiry = match.group("expiry")
                file_strike = float(match.group("strike"))
                file_side = match.group("side").upper()
                folder_expiry = member.split("/")[-2] if "/" in member else ""
                if requested_expiry and file_expiry != requested_expiry:
                    continue
                if requested_expiry and folder_expiry and folder_expiry != requested_expiry:
                    continue
                if requested_strike is not None and file_strike != requested_strike:
                    continue
                if file_side == side:
                    matches.append((member, file_expiry, file_strike))
            if not matches:
                raise ValueError("No ZIP contract file matches the requested expiry/strike/side.")

            frames = []
            for member, file_expiry, file_strike in matches:
                frame = self._read_member(archive, member)
                required = {"timestamp", "open", "high", "low", "close", "volume"}
                missing = required.difference(frame.columns)
                if missing:
                    raise ValueError(f"{member} missing columns: {', '.join(sorted(missing))}")
                frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce")
                if frame["timestamp"].isna().any():
                    raise ValueError(f"{member} contains invalid timestamps.")
                frame["timestamp"] = frame["timestamp"].apply(_as_ist)
                if "contract_expiry" in frame.columns:
                    raw_expiry = frame["contract_expiry"].astype("string").str.strip()
                    compact_mask = raw_expiry.str.fullmatch(r"\\d{8}", na=False)
                    actual_expiry = pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns]")
                    if compact_mask.any():
                        actual_expiry.loc[compact_mask] = pd.to_datetime(
                            raw_expiry.loc[compact_mask], format="%Y%m%d", errors="coerce"
                        )
                    if (~compact_mask).any():
                        actual_expiry.loc[~compact_mask] = pd.to_datetime(
                            raw_expiry.loc[~compact_mask], errors="coerce"
                        )
                    actual_expiry = actual_expiry.dropna()
                    if not actual_expiry.empty and actual_expiry.dt.strftime("%Y%m%d").ne(file_expiry).any():
                        raise ValueError(f"{member} contract_expiry disagrees with its filename.")
                frame["expiry"] = pd.Timestamp(file_expiry).date()
                frame["strike"] = file_strike
                frame["option_type"] = side
                frame["contract_id"] = f"NIFTY_{file_expiry}_{file_strike:g}_{side}"
                frame = frame[(frame["timestamp"] >= start_ts) &
                              (frame["timestamp"] <= end_ts)]
                if frame.empty:
                    continue

                spot_member = member.rsplit("/", 1)[0] + "/nifty_spot.csv"
                if spot_member in archive.namelist():
                    spot = self._read_member(archive, spot_member)
                    if {"timestamp", "close"}.issubset(spot.columns):
                        spot["timestamp"] = pd.to_datetime(spot["timestamp"], errors="coerce")
                        spot = spot.dropna(subset=["timestamp"])
                        spot["timestamp"] = spot["timestamp"].apply(_as_ist)
                        spot = spot[["timestamp", "close"]].rename(columns={"close": "spot"})
                        frame = frame.merge(spot, on="timestamp", how="left")
                frames.append(frame)

        if not frames:
            raise ValueError("Matching contract file has no candles in the requested time window.")
        data = pd.concat(frames, ignore_index=True).sort_values("timestamp")
        if data["timestamp"].duplicated().any():
            raise ValueError("ZIP contains duplicate timestamps for the requested contract.")
        if interval > 1:
            indexed = data.set_index("timestamp")
            aggregations = {
                "open": "first", "high": "max", "low": "min",
                "close": "last", "volume": "sum", "contract_id": "first",
                "expiry": "first", "strike": "first", "option_type": "first",
            }
            if "spot" in indexed.columns:
                aggregations["spot"] = "last"
            data = indexed.resample(
                f"{interval}min", origin="start_day", offset="15min",
                label="left", closed="left",
            ).agg(aggregations)
            data = data.dropna(subset=["open", "high", "low", "close"]).reset_index()
        return normalize_candles(data, side)


    def get_index_candles(self, expiry, interval, start, end):
        """Load the matching expiry folder's NIFTY spot OHLC candles."""
        expiry_key = pd.Timestamp(expiry).strftime("%Y%m%d")
        start_ts, end_ts = _as_ist(start), _as_ist(end)
        member = f"{expiry_key}/nifty_spot.csv"
        with zipfile.ZipFile(self.zip_path, "r") as archive:
            if member not in archive.namelist():
                raise ValueError(f"ZIP archive is missing {member}.")
            frame = self._read_member(archive, member)
        required = {"timestamp", "open", "high", "low", "close"}
        missing = required.difference(frame.columns)
        if missing:
            raise ValueError(f"{member} missing columns: {', '.join(sorted(missing))}")
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce")
        if frame["timestamp"].isna().any():
            raise ValueError(f"{member} contains invalid timestamps.")
        frame["timestamp"] = frame["timestamp"].apply(_as_ist)
        frame = frame[(frame["timestamp"] >= start_ts) &
                      (frame["timestamp"] <= end_ts)]
        frame = frame.sort_values("timestamp").set_index("timestamp")
        interval = int(interval)
        if interval > 1:
            aggregations = {
                "open": "first", "high": "max", "low": "min", "close": "last",
            }
            if "volume" in frame.columns:
                aggregations["volume"] = "sum"
            frame = frame.resample(
                f"{interval}min", origin="start_day", offset="15min",
                label="left", closed="left",
            ).agg(aggregations).dropna(subset=["open", "high", "low", "close"])
        return frame
