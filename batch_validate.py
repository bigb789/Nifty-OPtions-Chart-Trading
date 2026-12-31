"""Batch fixed-contract NIFTY expiry comparison across a ZIP archive.

For each expiry folder, selects the listed strike nearest the first available
NIFTY spot close, then runs CE-only, PE-only and combined tests at each
requested slippage level. No live orders are placed.
"""
import argparse
import re
import zipfile

import pandas as pd

from validate import validate_trade_continuity, validated_trade_metrics
from config import NiftyBacktestConfig as Config
from data_provider import ZipOptionDataProvider
from strategy import run_dual_backtest


CONTRACT_RE = re.compile(
    r"(?P<strike>\d+(?:\.\d+)?)(?P<side>CE|PE)_(?P<expiry>\d{8})\.csv$",
    re.IGNORECASE,
)


def discover_expiries(archive_path):
    """Return expiry folders with both CE and PE files, plus listed strikes."""
    found = {}
    with zipfile.ZipFile(archive_path, "r") as archive:
        for member in archive.namelist():
            match = CONTRACT_RE.search(member)
            if not match:
                continue
            expiry = match.group("expiry")
            strike = float(match.group("strike"))
            side = match.group("side").upper()
            folder = member.split("/")[-2] if "/" in member else ""
            if folder != expiry:
                continue
            found.setdefault(expiry, {}).setdefault(strike, set()).add(side)
    return {
        expiry: sorted(strike for strike, sides in strikes.items()
                       if {"CE", "PE"}.issubset(sides))
        for expiry, strikes in sorted(found.items())
        if any({"CE", "PE"}.issubset(sides) for sides in strikes.values())
    }


def run_batch(zip_path, capital=45000.0, slippages=(0.0, 0.25, 0.5, 0.75),
              round_trip_fees=40.0):
    provider = ZipOptionDataProvider(zip_path)
    expiries = discover_expiries(zip_path)
    rows = []
    continuity_rows = []
    original_fee = Config.fee_per_trade
    try:
        Config.fee_per_trade = float(round_trip_fees)
        for expiry_key, strikes in expiries.items():
            expiry = pd.Timestamp(expiry_key).strftime("%Y-%m-%d")
            index = provider.get_index_candles(
                expiry, int(Config.interval_minutes),
                pd.Timestamp(expiry) - pd.offsets.MonthBegin(1),
                pd.Timestamp(expiry) + pd.Timedelta(days=1),
            )
            if index.empty:
                print(f"SKIP {expiry}: no bundled NIFTY spot candles")
                continue
            first_spot = float(index["close"].dropna().iloc[0])
            strike = min(strikes, key=lambda value: abs(value - first_spot))
            start, end = index.index.min(), index.index.max()
            ce = provider.get_contract_candles(
                "NIFTY", expiry, strike, "CE", int(Config.interval_minutes), start, end
            )
            pe = provider.get_contract_candles(
                "NIFTY", expiry, strike, "PE", int(Config.interval_minutes), start, end
            )
            common_index = index.index.intersection(ce.index).intersection(pe.index)
            index, ce, pe = index.loc[common_index], ce.loc[common_index], pe.loc[common_index]
            if common_index.empty:
                print(f"SKIP {expiry}: no common index/CE/PE timestamps")
                continue
            for slip in slippages:
                for label, sides in (
                    ("CE_ONLY", ("CE",)),
                    ("PE_ONLY", ("PE",)),
                    ("COMBINED", ("CE", "PE")),
                ):
                    summary, trades = run_dual_backtest(
                        ce, pe, slippage_pct=float(slip), capital=float(capital),
                        trade_sides=sides, index_candles=index,
                    )
                    continuity = validate_trade_continuity(
                        trades, {"CE": ce, "PE": pe}
                    )
                    for finding in continuity:
                        for issue in finding["issues"]:
                            continuity_rows.append({
                                "expiry": expiry, "strike": strike, "mode": label,
                                "slippage_pct_each_side": float(slip),
                                "trade_number": finding["trade_number"],
                                "issue": issue,
                            })
                    validated = validated_trade_metrics(trades, continuity, capital)
                    rows.append({
                        "expiry": expiry, "strike": strike, "first_spot": first_spot,
                        "start": str(common_index.min()), "end": str(common_index.max()),
                        "mode": label, "slippage_pct_each_side": float(slip),
                        "round_trip_fees_per_trade": float(round_trip_fees),
                        "trades": validated["validated_trade_count"],
                        "raw_trades": validated["raw_trade_count"],
                        "invalid_trades": validated["invalid_trade_count"],
                        "net_pnl": validated["validated_net_pnl"],
                        "return_pct": validated["validated_return_pct"],
                        "win_rate_pct": validated["validated_win_rate_pct"],
                        "max_drawdown": validated["validated_max_drawdown"],
                        "raw_net_pnl": summary["net_pnl"],
                        "raw_return_pct": summary["return_on_capital_pct"],
                        "skipped_entries": summary["entries_skipped_insufficient_capital"],
                        "raw_ce_pnl": summary.get("ce_net_pnl", 0.0),
                        "raw_pe_pnl": summary.get("pe_net_pnl", 0.0),
                        "continuity_checked": True,
                        "continuity_findings": len(continuity),
                        "continuity_valid": len(continuity) == 0,
                    })
                    print(
                        f"{expiry} strike={strike:g} {label} slip={slip:.2f}% "
                        f"valid={validated['validated_trade_count']}/"
                        f"{validated['raw_trade_count']} "
                        f"invalid={validated['invalid_trade_count']} "
                        f"P&L={validated['validated_net_pnl']:.2f} "
                        f"DD={validated['validated_max_drawdown']:.2f}"
                    )
    finally:
        Config.fee_per_trade = original_fee
    result = pd.DataFrame(rows)
    details = pd.DataFrame(continuity_rows)
    details.to_csv("continuity_findings.csv", index=False)
    print("\\nSaved continuity details: continuity_findings.csv")
    if not details.empty:
        print("\\nContinuity issue types:")
        print(details["issue"].value_counts().to_string())
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Compare CE-only, PE-only and combined fixed-contract results across ZIP expiries."
    )
    parser.add_argument("--zip", dest="zip_path", required=True)
    parser.add_argument("--capital", type=float, default=45000.0)
    parser.add_argument("--slippages", default="0,0.25,0.5,0.75",
                        help="Comma-separated adverse slippage percentages per side.")
    parser.add_argument("--fees", type=float, default=40.0,
                        help="Aggregate round-trip fees per completed trade, in INR.")
    parser.add_argument("--output", default="expiry_comparison.csv")
    args = parser.parse_args()
    slippages = tuple(float(value.strip()) for value in args.slippages.split(","))
    if not slippages or any(value < 0 or value >= 100 for value in slippages):
        parser.error("--slippages must contain values from 0 (inclusive) to 100 (exclusive).")
    results = run_batch(args.zip_path, args.capital, slippages, args.fees)
    if results.empty:
        raise SystemExit("No expiry results generated. Check ZIP folder structure and contract coverage.")
    results.to_csv(args.output, index=False)
    print("\nSaved comparison:", args.output)
    print("\nSummary by mode and slippage:")
    print(results.groupby(["mode", "slippage_pct_each_side"])["net_pnl"].agg(
        ["count", "mean", "median", "sum"]
    ).round(2).to_string())


if __name__ == "__main__":
    main()
