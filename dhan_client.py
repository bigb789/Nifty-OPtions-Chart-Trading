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
                "The instrument may not have data for the requested range. "
                "Check security ID, segment, instrument type, API entitlement, "
                "and the provider's historical intraday retention limits."
            )
        result = pd.concat(chunks).sort_index()
        result = result[~result.index.duplicated(keep="last")]
        start = pd.Timestamp(start_dt)
        end = pd.Timestamp(end_dt)
        if start.tzinfo is None:
            start = start.tz_localize("Asia/Kolkata")
        else:
            start = start.tz_convert("Asia/Kolkata")
        if end.tzinfo is None:
            end = end.tz_localize("Asia/Kolkata")
        else:
            end = end.tz_convert("Asia/Kolkata")
        return result[(result.index >= start) & (result.index <= end)]

    def fetch_rolling_options(self, start_dt, end_dt, interval=None,
                              expiry_flag="WEEK", expiry_code=1,
                              strike="ATM-2", option_type="CE",
                              sleep_seconds=1.05):
        """Fetch rolling expired-option candles one trading day per request.

        Dhan documents toDate as non-inclusive. Each request therefore uses
        fromDate=the trading date and toDate=the following calendar date.
        """
        import time

        if expiry_flag not in ("WEEK", "MONTH"):
            raise ValueError("expiry_flag must be WEEK or MONTH.")
        if expiry_code not in (1, 2, 3):
            raise ValueError("expiry_code must be 1 (near), 2 (next), or 3 (far).")
        if option_type not in ("CE", "PE"):
            raise ValueError("option_type must be CE or PE.")
        if not (strike == "ATM" or
                (strike.startswith("ATM+") or strike.startswith("ATM-"))):
            raise ValueError("strike must be ATM or an ATM-relative strike such as ATM-2.")
        interval = int(interval or Config.interval_minutes)
        if interval not in (1, 5, 15, 25, 60):
            raise ValueError("Unsupported Dhan rolling-option interval.")

        cursor = pd.Timestamp(start_dt).date()
        final_date = pd.Timestamp(end_dt).date() + timedelta(days=1)
        chunks = []
        side = "ce" if option_type == "CE" else "pe"

        while cursor < final_date:
            # No NSE F&O candles on weekends. toDate is exclusive, so the
            # following date is required to request the complete cursor day.
            if cursor.weekday() < 5:
                next_date = cursor + timedelta(days=1)
                body = {
                    "exchangeSegment": Config.option_exchange_segment,
                    "interval": interval,
                    "securityId": int(Config.underlying_security_id),
                    "instrument": Config.option_instrument,
                    "expiryFlag": expiry_flag,
                    "expiryCode": int(expiry_code),
                    "strike": strike,
                    "drvOptionType": "CALL" if option_type == "CE" else "PUT",
                    "requiredData": [
                        "open", "high", "low", "close",
                        "volume", "strike", "spot", "oi", "iv",
                    ],
                    "fromDate": cursor.strftime("%Y-%m-%d"),
                    "toDate": next_date.strftime("%Y-%m-%d"),
                }
                response = self.session.post(
                    "https://api.dhan.co/v2/charts/rollingoption",
                    json=body,
                    timeout=Config.request_timeout_seconds,
                )
                if response.status_code >= 400:
                    raise DhanDataError(
                        f"Dhan rolling-options API HTTP {response.status_code}. "
                        f"Safe request body: {body}. "
                        f"Response: {response.text[:1000]}"
                    )
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise DhanDataError(
                        "Dhan returned non-JSON rolling-options data."
                    ) from exc
                if not isinstance(payload, dict) or payload.get("status") == "failure":
                    raise DhanDataError(
                        f"Dhan rolling-options API failure on {cursor}: {payload}"
                    )

                data = payload.get("data", payload)
                leg = data.get(side) if isinstance(data, dict) else None
                if isinstance(leg, dict) and leg.get("timestamp"):
                    required = ("timestamp", "open", "high", "low", "close")
                    lengths = {key: len(leg.get(key, [])) for key in required}
                    if len(set(lengths.values())) != 1:
                        raise DhanDataError(
                            "Dhan rolling-options response arrays have inconsistent lengths: "
                            + str(lengths)
                        )
                    row_count = lengths["timestamp"]
                    columns = {
                        key: leg.get(key, []) for key in
                        ("timestamp", "open", "high", "low", "close")
                    }
                    # Dhan may omit optional series or return fewer values for
                    # volume/strike/spot. Align them to timestamp rows instead
                    # of letting pandas fail with "All arrays must be same length".
                    for key in ("volume", "strike", "spot", "oi", "iv"):
                        values = leg.get(key)
                        if values is not None:
                            values = list(values)
                            columns[key] = (values[:row_count]
                                            + [None] * max(0, row_count - len(values)))
                    frame = pd.DataFrame(columns)
                    frame["timestamp"] = pd.to_datetime(
                        pd.to_numeric(frame["timestamp"]), unit="s", utc=True
                    ).dt.tz_convert("Asia/Kolkata")
                    for column in ("open", "high", "low", "close", "volume", "strike", "spot", "oi", "iv"):
                        if column in frame:
                            frame[column] = pd.to_numeric(frame[column], errors="coerce")
                    frame = frame.dropna(
                        subset=["timestamp", "open", "high", "low", "close"]
                    )
                    chunks.append(frame.set_index("timestamp").sort_index())

                # Stay below the documented one-request-per-second data limit.
                if sleep_seconds > 0:
                    time.sleep(sleep_seconds)

            cursor += timedelta(days=1)

        if not chunks:
            raise DhanDataError(
                "Dhan returned no rolling option candles for the requested range. "
                "Check API entitlement, expiryFlag/expiryCode, strike range, "
                "and requested dates."
            )
        result = pd.concat(chunks).sort_index()
        result = result[~result.index.duplicated(keep="last")]
        if result.empty:
            raise DhanDataError("Rolling option response contained no valid OHLC candles.")
        start = pd.Timestamp(start_dt)
        end = pd.Timestamp(end_dt)
        if start.tzinfo is None:
            start = start.tz_localize("Asia/Kolkata")
        else:
            start = start.tz_convert("Asia/Kolkata")
        if end.tzinfo is None:
            end = end.tz_localize("Asia/Kolkata")
        else:
            end = end.tz_convert("Asia/Kolkata")
        result = result[(result.index >= start) & (result.index <= end)]
        if result.empty:
            raise DhanDataError("No rolling option candles remain inside the requested time window.")
        return result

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
