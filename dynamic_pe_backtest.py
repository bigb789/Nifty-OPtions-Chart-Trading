"""Dynamic ATM-2 PE versus fixed-strike PE backtest on a NIFTY ZIP archive.

Contract selection uses the previous completed NIFTY spot candle. The selected
PE contract is re-evaluated on each bar; if its strike changes while a trade is
open, the existing engine exits at the prior selected contract's close. This
is an explicit conservative roll/exit rule, not a continuously held contract.
No live orders are placed.
"""
import argparse
import re
import zipfile

import pandas as pd

from config import NiftyBacktestConfig as Config
from data_provider import ZipOptionDataProvider
from strategy import run_dual_backtest
from validate import validate_trade_continuity, validated_trade_metrics


CONTRACT_RE = re.compile(
    r"(?P<strike>\d+(?:\.\d+)?)(?P<side>CE|PE)_(?P<expiry>\d{8})\.csv$",
    re.IGNORECASE,
)


def discover_pe_strikes(zip_path, expiry):
    """Return the sorted PE strike ladder for one expiry folder."""
    expiry_key = pd.Timestamp(expiry).strftime("%Y%m%d")
    strikes = set()
    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.namelist():
            match = CONTRACT_RE.search(member)
            if not match:
                continue
            folder = member.split("/")[-2] if "/" in member else ""
            if folder == expiry_key and match.group("expiry") == expiry_key and match.group("side").upper() == "PE":
                strikes.add(float(match.group("strike")))
    return sorted(strikes)


def select_atm_minus_n_strike(spot, strikes, steps_below=2):
    """Choose N listed strike steps below the nearest listed ATM strike."""
    ladder = sorted({float(value) for value in strikes})
    steps_below = int(steps_below)
    if steps_below < 0:
        raise ValueError("steps_below must be zero or greater.")
    if len(ladder) <= steps_below:
        raise ValueError(
            f"At least {steps_below + 1} listed PE strikes are required "
            f"for ATM-{steps_below} selection."
        )
    if pd.isna(spot) or float(spot) <= 0:
        raise ValueError("A positive prior NIFTY spot close is required.")
    atm_index = min(range(len(ladder)), key=lambda i: (abs(ladder[i] - float(spot)), ladder[i]))
    target_index = max(0, atm_index - steps_below)
    return ladder[target_index]


def select_atm_minus_two_strike(spot, strikes):
    """Choose two listed strike steps below the nearest listed ATM strike."""
    return select_atm_minus_n_strike(spot, strikes, steps_below=2)


def select_atm_minus_one_strike(spot, strikes):
    """Choose one listed strike step below the nearest listed ATM strike."""
    return select_atm_minus_n_strike(spot, strikes, steps_below=1)


def build_dynamic_pe_frame(index_candles, contract_frames, steps_below=2):
    """Build one selected PE candle per timestamp using only prior spot close.

    contract_frames maps strike -> canonical fixed-contract candle DataFrame.
    If the selected contract has no candle at a timestamp, that timestamp is
    omitted; downstream continuity validation then excludes affected trades.
    """
    if not contract_frames:
        raise ValueError("No PE contract frames were supplied.")
    strikes = sorted(float(value) for value in contract_frames)
    index = index_candles.sort_index()
    if "close" not in index.columns:
        raise ValueError("NIFTY index candles must contain close.")
    spot = pd.to_numeric(index["close"], errors="coerce")
    prior_spot = spot.shift(1)
    if len(prior_spot):
        prior_spot.iloc[0] = spot.iloc[0]
    lookup = {}
    for strike, frame in contract_frames.items():
        data = frame.copy().sort_index()
        if data.index.has_duplicates:
            raise ValueError(f"Duplicate timestamps in PE contract strike {strike:g}.")
        lookup[float(strike)] = data

    selected_rows = []
    for timestamp in index.index:
        reference_spot = prior_spot.loc[timestamp]
        if pd.isna(reference_spot):
            continue
        strike = select_atm_minus_n_strike(reference_spot, strikes, steps_below=steps_below)
        contract = lookup[strike]
        if timestamp not in contract.index:
            continue
        row = contract.loc[timestamp]
        if isinstance(row, pd.DataFrame):
            raise ValueError(f"Duplicate selected PE candle at {timestamp}.")
        record = row.to_dict()
        record["timestamp"] = timestamp
        record["selection_reference_spot"] = float(reference_spot)
        record["spot"] = float(spot.loc[timestamp])
        selected_rows.append(record)

    if not selected_rows:
        raise ValueError("No selected ATM-2 PE candles overlap the NIFTY index timestamps.")
    result = pd.DataFrame(selected_rows).set_index("timestamp").sort_index()
    result.index.name = "timestamp"
    return result


def run_comparison(zip_path, capital=45000.0,
                   slippages=(0.0, 0.25, 0.5, 0.75), fees=40.0,
                   min_entry_volume=1000.0):
    provider = ZipOptionDataProvider(zip_path)
    expiry_keys = sorted({
        member.split("/")[-2]
        for member in zipfile.ZipFile(zip_path).namelist()
        if "/" in member and member.lower().endswith("/nifty_spot.csv")
    })
    rows, findings_rows = [], []
    original_fee = Config.fee_per_trade
    try:
        Config.fee_per_trade = float(fees)
        for expiry_key in expiry_keys:
            expiry = pd.Timestamp(expiry_key).strftime("%Y-%m-%d")
            index = provider.get_index_candles(
                expiry, int(Config.interval_minutes),
                pd.Timestamp(expiry) - pd.offsets.MonthBegin(1),
                pd.Timestamp(expiry) + pd.Timedelta(days=1),
            )
            if index.empty:
                continue
            strikes = discover_pe_strikes(zip_path, expiry)
            if len(strikes) < 3:
                print(f"SKIP {expiry}: fewer than three PE strikes")
                continue
            start, end = index.index.min(), index.index.max()
            contract_frames = {}
            for strike in strikes:
                try:
                    contract_frames[strike] = provider.get_contract_candles(
                        "NIFTY", expiry, strike, "PE",
                        int(Config.interval_minutes), start, end,
                    )
                except ValueError:
                    continue
            if len(contract_frames) < 3:
                print(f"SKIP {expiry}: fewer than three usable PE contracts")
                continue
            dynamic_pe = build_dynamic_pe_frame(index, contract_frames, steps_below=2)
            dynamic_pe_atm1 = build_dynamic_pe_frame(index, contract_frames, steps_below=1)
            first_spot = float(index["close"].dropna().iloc[0])
            fixed_strike = min(strikes, key=lambda value: abs(value - first_spot))
            fixed_pe = contract_frames.get(fixed_strike)
            if fixed_pe is None or fixed_pe.empty:
                print(f"SKIP {expiry}: fixed baseline contract unavailable")
                continue

            for slip in slippages:
                for execution_model in ("uniform", "premium_liquidity"):
                    for mode, pe_frame in (
                        ("DYNAMIC_ATM_MINUS_2_PE", dynamic_pe),
                        ("DYNAMIC_ATM_MINUS_1_PE", dynamic_pe_atm1),
                        ("FIXED_NEAREST_INITIAL_ATM_PE", fixed_pe),
                    ):
                        summary, trades = run_dual_backtest(
                            pe_frame, pe_frame, slippage_pct=float(slip),
                            capital=float(capital), trade_sides=("PE",),
                            index_candles=index, execution_model=execution_model,
                            min_entry_volume=(
                                min_entry_volume
                                if execution_model == "premium_liquidity" else 0.0
                            ),
                        )
                        validation_frame = pe_frame.copy()
                        if "timestamp" not in validation_frame.columns:
                            validation_frame = validation_frame.reset_index()
                            if "timestamp" not in validation_frame.columns:
                                validation_frame = validation_frame.rename(
                                    columns={validation_frame.columns[0]: "timestamp"}
                                )
                        continuity = validate_trade_continuity(
                            trades, {"CE": validation_frame, "PE": validation_frame}
                        )
                        for finding in continuity:
                            for issue in finding["issues"]:
                                findings_rows.append({
                                    "expiry": expiry,
                                    "mode": mode,
                                    "execution_model": execution_model,
                                    "slippage_pct_each_side": float(slip),
                                    "trade_number": finding["trade_number"],
                                    "issue": issue,
                                })
                        metrics = validated_trade_metrics(trades, continuity, capital)
                        rows.append({
                            "expiry": expiry,
                            "mode": mode,
                            "execution_model": execution_model,
                            "min_entry_volume": (
                                float(min_entry_volume)
                                if execution_model == "premium_liquidity" else 0.0
                            ),
                            "fixed_baseline_strike": fixed_strike,
                            "available_pe_strikes": len(contract_frames),
                            "slippage_pct_each_side": float(slip),
                            "fees_per_completed_trade": float(fees),
                            "raw_trades": metrics["raw_trade_count"],
                            "validated_trades": metrics["validated_trade_count"],
                            "invalid_trades": metrics["invalid_trade_count"],
                            "validated_net_pnl": metrics["validated_net_pnl"],
                            "validated_return_pct": metrics["validated_return_pct"],
                            "validated_win_rate_pct": metrics["validated_win_rate_pct"],
                            "validated_max_drawdown": metrics["validated_max_drawdown"],
                            "raw_net_pnl": summary["net_pnl"],
                            "continuity_valid": len(continuity) == 0,
                        })
                        print(
                            f"{expiry} {mode} model={execution_model} "
                            f"slip={slip:.2f}% "
                            f"valid={metrics['validated_trade_count']}/"
                            f"{metrics['raw_trade_count']} "
                            f"P&L={metrics['validated_net_pnl']:.2f}"
                        )
    finally:
        Config.fee_per_trade = original_fee

    result = pd.DataFrame(rows)
    pd.DataFrame(findings_rows).to_csv("dynamic_pe_continuity_findings.csv", index=False)
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Compare dynamic ATM-2, ATM-1 and fixed PE using ZIP data."
    )
    parser.add_argument("--zip", dest="zip_path", required=True)
    parser.add_argument("--capital", type=float, default=45000.0)
    parser.add_argument("--slippages", default="0,0.25,0.5,0.75")
    parser.add_argument("--fees", type=float, default=40.0)
    parser.add_argument("--min-entry-volume", type=float, default=1000.0,
                        help="Minimum option volume for premium/liquidity model entries.")
    parser.add_argument("--output", default="dynamic_pe_execution_comparison.csv")
    args = parser.parse_args()
    slippages = tuple(float(value.strip()) for value in args.slippages.split(","))
    if not slippages or any(value < 0 or value >= 100 for value in slippages):
        parser.error("--slippages must contain values from 0 (inclusive) to 100 (exclusive).")
    results = run_comparison(
        args.zip_path, args.capital, slippages, args.fees,
        min_entry_volume=args.min_entry_volume,
    )
    if results.empty:
        raise SystemExit("No dynamic PE comparison results generated.")
    results.to_csv(args.output, index=False)
    print("\nSummary by mode and slippage:")
    print(results.groupby(["execution_model", "mode", "slippage_pct_each_side"])["validated_net_pnl"]
          .agg(["count", "mean", "median", "sum"]).round(2).to_string())
    print("Saved:", args.output)


if __name__ == "__main__":
    main()
