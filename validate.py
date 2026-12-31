"""Data-quality checks and two-stage parity runner for fixed-contract options data."""
from datetime import time
import argparse
import json

import pandas as pd

from config import NiftyBacktestConfig as Config
from data_provider import StoloOptionProvider, ZipOptionDataProvider
from strategy import run_dual_backtest


def _as_ist(value):
    ts = pd.Timestamp(value)
    return ts.tz_localize("Asia/Kolkata") if ts.tzinfo is None else ts.tz_convert("Asia/Kolkata")


def validate_candles(frame, interval_minutes=5):
    """Return explicit duplicate, metadata, session-gap and schema findings."""
    required = {
        "timestamp", "open", "high", "low", "close", "volume",
        "contract_id", "expiry", "strike", "option_type",
    }
    missing_columns = sorted(required.difference(frame.columns))
    if missing_columns:
        return {"valid": False, "missing_columns": missing_columns,
                "duplicate_timestamps": [], "missing_session_bars": [],
                "metadata_issues": ["Canonical columns missing."]}
    timestamps = pd.to_datetime(frame["timestamp"], errors="coerce")
    if timestamps.dt.tz is None:
        timezone_ok = False
    else:
        timezone_ok = str(timestamps.dt.tz) in ("Asia/Kolkata", "Asia/Calcutta")
    duplicates = timestamps[timestamps.duplicated(keep=False)].astype(str).tolist()
    metadata_issues = []
    for column in ("contract_id", "expiry", "strike", "option_type"):
        if frame[column].isna().any():
            metadata_issues.append(f"{column} contains missing values.")
    if not timezone_ok:
        metadata_issues.append("timestamp must be timezone-aware IST.")

    data = frame.copy()
    data["_ts"] = timestamps
    data = data.dropna(subset=["_ts"]).sort_values("_ts")
    expected = pd.Timedelta(minutes=int(interval_minutes))
    gaps = []
    # Check missing bars only between first and last observed bars on each date.
    for day, group in data.groupby(data["_ts"].dt.date):
        observed = set(group["_ts"].tolist())
        if not observed:
            continue
        first, last = min(observed), max(observed)
        session_start = first.normalize() + pd.Timedelta(hours=9, minutes=15)
        session_end = first.normalize() + pd.Timedelta(hours=15, minutes=30)
        cursor = max(first, session_start)
        final = min(last, session_end)
        while cursor <= final:
            if cursor not in observed:
                gaps.append(str(cursor))
            cursor += expected
    return {
        "valid": not missing_columns and not duplicates and not metadata_issues and not gaps,
        "missing_columns": missing_columns,
        "duplicate_timestamps": duplicates,
        "missing_session_bars": gaps,
        "metadata_issues": metadata_issues,
    }


def validate_trade_continuity(trades, candles_by_side):
    """Validate contract identity, complete 5-minute coverage and tradable volume."""
    findings = []
    if trades.empty:
        return findings
    step_minutes = int(Config.interval_minutes)
    step = pd.Timedelta(minutes=step_minutes)
    for number, trade in trades.reset_index(drop=True).iterrows():
        side = str(trade["option_type"]).upper()
        candles = candles_by_side[side].copy()
        candles["timestamp"] = pd.to_datetime(candles["timestamp"], errors="coerce")
        candles["timestamp"] = candles["timestamp"].apply(
            lambda value: _as_ist(value) if pd.notna(value) else pd.NaT
        )
        start, end = _as_ist(trade["entry_time"]), _as_ist(trade["exit_time"])
        window = candles[(candles["timestamp"] >= start) & (candles["timestamp"] <= end)]
        issues = []
        if window.empty:
            issues.append("no candles in trade window")
        else:
            ids = window["contract_id"].dropna().astype(str).unique()
            strikes = pd.to_numeric(window["strike"], errors="coerce").dropna().unique()
            expiries = window["expiry"].dropna().astype(str).unique()
            if len(ids) != 1:
                issues.append(f"contract_id continuity failed: {ids.tolist()}")
            if len(strikes) != 1 or (pd.notna(trade.get("strike")) and
                                     len(strikes) == 1 and float(strikes[0]) != float(trade["strike"])):
                issues.append(f"strike continuity failed: {strikes.tolist()}")
            if len(expiries) != 1:
                issues.append(f"expiry continuity failed: {expiries.tolist()}")
            times = set(window["timestamp"].dropna().tolist())
            for day in pd.date_range(start.normalize(), end.normalize(), freq="D"):
                session_open = day + pd.Timedelta(hours=9, minutes=15)
                session_close = day + pd.Timedelta(hours=15, minutes=30)
                first_expected = max(start, session_open)
                last_expected = min(end, session_close)
                if first_expected <= last_expected:
                    offset_start = (first_expected - session_open) // step
                    offset_end = (last_expected - session_open) // step
                    expected_times = [
                        session_open + n * step
                        for n in range(int(offset_start), int(offset_end) + 1)
                    ]
                    for expected_time in expected_times:
                        if expected_time not in times:
                            issues.append(f"missing in-trade candle: {expected_time}")
            if "volume" not in window.columns:
                issues.append("volume unavailable during trade")
            else:
                volume = pd.to_numeric(window["volume"], errors="coerce")
                if volume.isna().any():
                    issues.append("volume missing during trade")
                zero_times = window.loc[volume.le(0), "timestamp"].tolist()
                for zero_time in zero_times:
                    issues.append(f"zero-volume in-trade candle: {zero_time}")
        if issues:
            findings.append({"trade_number": number + 1, "issues": issues})
    return findings


def validated_trade_metrics(trades, findings, capital):
    """Return performance metrics after excluding every trade with a validation finding."""
    invalid_numbers = {item["trade_number"] for item in findings}
    valid = trades.reset_index(drop=True).copy()
    valid = valid.loc[[i + 1 not in invalid_numbers for i in range(len(valid))]]
    pnl = pd.to_numeric(valid.get("net_pnl", pd.Series(dtype=float)), errors="coerce").fillna(0)
    equity = pnl.cumsum()
    drawdown = (equity - equity.cummax().clip(lower=0)).min() if len(equity) else 0.0
    return {
        "raw_trade_count": int(len(trades)),
        "validated_trade_count": int(len(valid)),
        "invalid_trade_count": int(len(invalid_numbers)),
        "validated_net_pnl": round(float(pnl.sum()), 2),
        "validated_return_pct": round(float(pnl.sum()) / float(capital) * 100, 2) if capital else 0.0,
        "validated_win_rate_pct": round(float((pnl > 0).mean() * 100), 2) if len(pnl) else 0.0,
        "validated_max_drawdown": round(float(drawdown), 2),
        "invalid_trade_numbers": sorted(invalid_numbers),
    }


def run_two_stage_parity(ce, pe, index, capital, realistic_slippage_pct,
                         round_trip_fees=0.0):
    """Run identical strategy rules with zero costs, then realistic costs.

    round_trip_fees is the configurable aggregate brokerage/STT/exchange/other
    charges per completed trade. The existing engine exposes a flat per-trade
    fee, so this is mapped to Config.fee_per_trade without changing strategy.py.
    """
    original_fee = Config.fee_per_trade
    results = {}
    try:
        Config.fee_per_trade = 0.0
        results["stage_1_zero_cost"] = run_dual_backtest(
            ce, pe, slippage_pct=0.0, capital=capital, index_candles=index
        )
        Config.fee_per_trade = float(round_trip_fees)
        results["stage_2_realistic_cost"] = run_dual_backtest(
            ce, pe, slippage_pct=float(realistic_slippage_pct),
            capital=capital, index_candles=index
        )
    finally:
        Config.fee_per_trade = original_fee
    return results


def main():
    parser = argparse.ArgumentParser(
        description="Validate fixed-contract CSV/ZIP candles and run two-stage parity."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv", help="Local consolidated canonical options CSV export.")
    source.add_argument("--zip", dest="zip_path", help="Local ZIP archive of per-contract option CSVs.")
    parser.add_argument("--index-csv", help="Optional independent NIFTY index CSV; ZIP mode can use its bundled nifty_spot.csv.")
    parser.add_argument("--expiry", required=True, help="Expiry date YYYY-MM-DD (or YYYYMMDD).")
    parser.add_argument("--strike", required=True, type=float)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--capital", type=float, default=45000.0)
    parser.add_argument("--slippage-pct", type=float, default=0.5)
    parser.add_argument("--brokerage", type=float, default=20.0)
    parser.add_argument("--stt", type=float, default=0.0)
    parser.add_argument("--exchange-charges", type=float, default=0.0)
    parser.add_argument("--other-fees", type=float, default=20.0)
    args = parser.parse_args()

    provider = ZipOptionDataProvider(args.zip_path) if args.zip_path else StoloOptionProvider(args.csv)
    start, end = _as_ist(args.start), _as_ist(args.end)
    ce = provider.get_contract_candles("NIFTY", args.expiry, args.strike, "CE",
                                       Config.interval_minutes, start, end)
    pe = provider.get_contract_candles("NIFTY", args.expiry, args.strike, "PE",
                                       Config.interval_minutes, start, end)
    if args.index_csv:
        index = pd.read_csv(args.index_csv)
        index["timestamp"] = pd.to_datetime(index["timestamp"])
        if index["timestamp"].dt.tz is None:
            index["timestamp"] = index["timestamp"].dt.tz_localize("Asia/Kolkata")
        index = index.set_index("timestamp").sort_index()
    elif args.zip_path:
        index = provider.get_index_candles(
            args.expiry, Config.interval_minutes, start, end
        )
    else:
        parser.error("--index-csv is required when using --csv.")
    for label, frame in (("CE", ce), ("PE", pe)):
        print(label, json.dumps(validate_candles(frame, int(Config.interval_minutes)), default=str))
    round_trip_fees = args.brokerage + args.stt + args.exchange_charges + args.other_fees
    parity = run_two_stage_parity(ce, pe, index, args.capital,
                                  args.slippage_pct, round_trip_fees)
    for label, (summary, trades) in parity.items():
        continuity = validate_trade_continuity(
            trades, {"CE": ce, "PE": pe}
        )
        validated = validated_trade_metrics(trades, continuity, args.capital)
        print(label, summary)
        print("validated_performance", validated)
        print("trade_continuity_findings", continuity)
        print("entry_exit_timestamps", trades[["entry_time", "exit_time"]].to_dict("records")
              if not trades.empty else [])
    print("NOTE: fixed-contract parity requires separate, complete CE/PE contract files. "
          "The legacy strategy engine's signal and exit rules are unchanged.")


if __name__ == "__main__":
    main()
