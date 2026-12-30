"""Read-only DhanHQ v2 market-data client. This module has no order endpoints."""
from datetime import datetime, timedelta
from io import StringIO

import pandas as pd
import requests

from config import NiftyBacktestConfig as Config


class DhanDataError(RuntimeError):
    pass


class DhanClient:
    def __init__(self, access_token):
        if not access_token or not access_token.strip():
            raise ValueError("Dhan access token is empty.")
        self.session = requests.Session()
        self.session.headers.update({
            "access-token": access_token.strip(),
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

    def fetch_scrip_master(self):
        response = requests.get(
            Config.scrip_master_url, timeout=Config.request_timeout_seconds
        )
        response.raise_for_status()
        master = pd.read_csv(StringIO(response.text), low_memory=False)
        master.columns = master.columns.str.strip()
        required = {
            "SEM_EXM_EXCH_ID", "SEM_SEGMENT", "SEM_SMST_SECURITY_ID",
            "SEM_INSTRUMENT_NAME", "SEM_EXPIRY_DATE", "SEM_STRIKE_PRICE",
            "SEM_OPTION_TYPE", "SEM_LOT_UNITS", "SEM_TRADING_SYMBOL",
            "SEM_CUSTOM_SYMBOL",
        }
        missing = required.difference(master.columns)
        if missing:
            raise DhanDataError(
                "Scrip master is missing columns: " + ", ".join(sorted(missing))
            )
        return master

    @staticmethod
    def _decode_candles(payload):
        if not isinstance(payload, dict) or not payload.get("timestamp"):
            raise DhanDataError(
                "Dhan returned no candles. Check token/data subscription, "
                "securityId, contract activity, and requested date range. "
                f"Response: {payload}"
            )
        frame = pd.DataFrame({
            "timestamp": payload.get("timestamp", []),
            "open": payload.get("open", []),
            "high": payload.get("high", []),
            "low": payload.get("low", []),
            "close": payload.get("close", []),
            "volume": payload.get("volume", []),
        })
        if frame.empty:
            raise DhanDataError("Dhan response contained no candle rows.")
        frame["timestamp"] = pd.to_datetime(
            pd.to_numeric(frame["timestamp"]), unit="s", utc=True
        ).dt.tz_convert("Asia/Kolkata")
        for column in ("open", "high", "low", "close", "volume"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame = frame.dropna(subset=["timestamp", "open", "high", "low", "close"])
        return frame.set_index("timestamp").sort_index()

    def fetch_intraday(self, security_id, exchange_segment, instrument,
                       start_dt, end_dt, interval=None):
        interval = interval or Config.interval_minutes
        chunks = []
        cursor = start_dt
        while cursor < end_dt:
            chunk_end = min(cursor + timedelta(days=Config.chunk_days), end_dt)
            body = {
                "securityId": str(security_id),
                "exchangeSegment": exchange_segment,
                "instrument": instrument,
                "interval": str(interval),
                "oi": False,
                "fromDate": cursor.strftime("%Y-%m-%d %H:%M:%S"),
                "toDate": chunk_end.strftime("%Y-%m-%d %H:%M:%S"),
            }
            response = self.session.post(
                Config.intraday_url,
                json=body,
                timeout=Config.request_timeout_seconds,
            )
            if response.status_code >= 400:
                raise DhanDataError(
                    f"Dhan intraday API HTTP {response.status_code}: "
                    f"{response.text[:1000]}"
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise DhanDataError("Dhan returned non-JSON intraday data.") from exc
            if isinstance(payload, dict) and payload.get("status") == "failure":
                raise DhanDataError(f"Dhan API failure: {payload}")
            if isinstance(payload, dict) and payload.get("data"):
                payload = payload["data"]
            if isinstance(payload, dict) and payload.get("timestamp"):
                chunks.append(self._decode_candles(payload))
            cursor = chunk_end

        if not chunks:
            raise DhanDataError(
                f"No candles returned for securityId={security_id}. "
                "The selected option contract may not have existed for the "
                "full 90-day lookback or may no longer be active."
            )
        result = pd.concat(chunks).sort_index()
        return result[~result.index.duplicated(keep="last")]

    @staticmethod
    def select_option_contract(master, strike, option_type, as_of=None):
        as_of = pd.Timestamp(as_of or datetime.now().date()).normalize()
        data = master.copy()
        data["expiry"] = pd.to_datetime(data["SEM_EXPIRY_DATE"], errors="coerce")
        data["strike"] = pd.to_numeric(data["SEM_STRIKE_PRICE"], errors="coerce")
        data["lot_units"] = pd.to_numeric(data["SEM_LOT_UNITS"], errors="coerce")
        # For NSE index options, SM_SYMBOL_NAME may be blank. Use the
        # documented trading/custom symbol columns to identify NIFTY instead.
        trading_symbol = data["SEM_TRADING_SYMBOL"].fillna("").astype(str).str.upper()
        custom_symbol = data["SEM_CUSTOM_SYMBOL"].fillna("").astype(str).str.upper()
        is_nifty = (
            trading_symbol.str.startswith("NIFTY")
            | custom_symbol.str.startswith("NIFTY")
        )
        matches = data[
            (data["SEM_EXM_EXCH_ID"].astype(str).str.upper() == "NSE")
            & (data["SEM_SEGMENT"].astype(str).str.upper() == "D")
            & (data["SEM_INSTRUMENT_NAME"].astype(str).str.upper() == "OPTIDX")
            & is_nifty
            & (data["SEM_OPTION_TYPE"].astype(str).str.upper() == option_type)
            & (data["strike"].sub(float(strike)).abs() < 0.001)
            & (data["expiry"].dt.normalize() >= as_of)
        ].copy()
        if matches.empty:
            raise DhanDataError(
                f"No active NIFTY {option_type} OPTIDX contract found at "
                f"strike {strike} in the Dhan scrip master."
            )
        matches = matches.sort_values(["expiry", "SEM_SMST_SECURITY_ID"])
        row = matches.iloc[0]
        return {
            "security_id": str(row["SEM_SMST_SECURITY_ID"]),
            "expiry": row["expiry"],
            "strike": float(row["strike"]),
            "option_type": option_type,
            "master_lot_size": int(row["lot_units"])
                if pd.notna(row["lot_units"]) else None,
        }
