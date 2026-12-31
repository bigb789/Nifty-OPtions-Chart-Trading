"""EMA crossover options backtest with rolling-strike boundary protection."""
import math
import pandas as pd
from config import NiftyBacktestConfig as Config


def add_indicators(candles):
    data = candles.copy().sort_index()
    strike_data_available = (
        "strike" in data.columns
        and pd.to_numeric(data["strike"], errors="coerce").notna().any()
    )
    if strike_data_available:
        strike = pd.to_numeric(data["strike"], errors="coerce")
        changed = strike.ne(strike.shift()) | strike.isna() | strike.shift().isna()
        data["contract_segment"] = changed.cumsum().astype(int)
        data["contract_strike"] = strike
        data["contract_known"] = strike.notna()
        groups = data.groupby("contract_segment", sort=False)["close"]
        data["ema_fast"] = groups.transform(
            lambda values: values.ewm(span=Config.fast_ema, adjust=False,
                                      min_periods=Config.fast_ema).mean()
        )
        data["ema_slow"] = groups.transform(
            lambda values: values.ewm(span=Config.slow_ema, adjust=False,
                                      min_periods=Config.slow_ema).mean()
        )
    else:
        # Compatibility for unit tests / fixed-contract input. Main rolling
        # workflow reports that contract-boundary protection is unavailable.
        data["contract_segment"] = 0
        data["contract_strike"] = float("nan")
        data["contract_known"] = False
        data["ema_fast"] = data["close"].ewm(
            span=Config.fast_ema, adjust=False, min_periods=Config.fast_ema
        ).mean()
        data["ema_slow"] = data["close"].ewm(
            span=Config.slow_ema, adjust=False, min_periods=Config.slow_ema
        ).mean()

    same_segment = data["contract_segment"].eq(data["contract_segment"].shift())
    data["cross_up"] = (
        same_segment & (data["ema_fast"] > data["ema_slow"])
        & (data["ema_fast"].shift(1) <= data["ema_slow"].shift(1))
    )
    data["cross_down"] = (
        same_segment & (data["ema_fast"] < data["ema_slow"])
        & (data["ema_fast"].shift(1) >= data["ema_slow"].shift(1))
    )
    if strike_data_available:
        data.loc[~data["contract_known"], ["cross_up", "cross_down"]] = False
    return data


def _ratcheted_stop(entry, peak):
    initial_stop = entry - Config.initial_sl_pts
    if peak <= entry:
        return initial_stop
    raw_stop = peak - Config.trail_sl_pts
    step = Config.trail_sl_step_pts
    if step and step > 0:
        gained = max(0.0, peak - entry)
        locked_steps = int(gained // step)
        raw_stop = max(initial_stop, entry + locked_steps * step - Config.trail_sl_pts)
    return max(initial_stop, raw_stop)


def run_backtest(candles, quantity=None, slippage_pct=0.0, capital=100000.0):
    """Backtest rolling candles, closing positions at known strike boundaries.

    Strike changes are detectable when Dhan supplies the optional strike array.
    Expiry identity is not supplied by this endpoint and cannot be verified.
    """
    if slippage_pct < 0 or slippage_pct >= 100:
        raise ValueError("slippage_pct must be between 0 and 100.")
    if capital <= 0:
        raise ValueError("capital must be greater than zero.")
    if quantity is not None and int(quantity) <= 0:
        raise ValueError("quantity must be greater than zero.")

    data = add_indicators(candles)
    # Dhan can include an optional strike column filled entirely with nulls.
    # Treat that as unavailable metadata, not as a reason to block every trade.
    has_strike = (
        "strike" in candles.columns
        and pd.to_numeric(candles["strike"], errors="coerce").notna().any()
    )
    slip_rate = float(slippage_pct) / 100.0
    trades, position = [], None
    previous_day = None
    skipped_for_capital = 0
    peak_capital_deployed = 0.0
    contract_boundary_exits = 0

    for i in range(1, len(data)):
        timestamp, row, previous = data.index[i], data.iloc[i], data.iloc[i - 1]
        session_day = timestamp.date()
        segment_changed = row["contract_segment"] != previous["contract_segment"]

        if position is not None and segment_changed:
            trades.append(_close_trade(position, timestamp, float(previous["close"]),
                                       "Strike boundary (rolling series)", slip_rate))
            position = None
            contract_boundary_exits += 1

        if position is not None and session_day != previous_day:
            trades.append(_close_trade(position, timestamp, float(previous["close"]),
                                       "Session boundary", slip_rate))
            position = None

        if position is not None:
            old_peak = position["peak"]
            stop_level = _ratcheted_stop(position["entry_market"], old_peak)
            ttp_level = old_peak - Config.tp_trail_pts
            reason, fill = None, None
            if float(row["low"]) <= stop_level:
                reason, fill = "Trailing SL", stop_level
            elif position["tp_armed"] and float(row["low"]) <= ttp_level:
                reason, fill = "Trailing TP", ttp_level
            elif bool(row["cross_down"]):
                reason, fill = "EMA 9/21 bearish cross", float(row["close"])
            elif timestamp.time() >= Config.eod_exit_time:
                reason, fill = "EOD 15:20", float(row["close"])

            if reason:
                trades.append(_close_trade(position, timestamp, fill, reason, slip_rate))
                position = None
            else:
                position["peak"] = max(old_peak, float(row["high"]))
                if float(row["high"]) >= position["entry_market"] + Config.tp_arm_pts:
                    position["tp_armed"] = True

        # Never enter on a candle where the strike is unknown or changed.
        entry_contract_valid = (
            bool(row["contract_known"]) if has_strike else True
        )
        same_contract_signal = not segment_changed and entry_contract_valid
        if (position is None and same_contract_signal and bool(previous["cross_up"])
                and Config.entry_time <= timestamp.time() < Config.eod_exit_time):
            raw_entry = float(row["open"])
            entry_fill = raw_entry * (1.0 + slip_rate)
            if quantity is not None:
                qty = int(quantity)
                required_capital = entry_fill * qty
                if required_capital > capital:
                    skipped_for_capital += 1
                    previous_day = session_day
                    continue
            else:
                lot_cost = entry_fill * Config.lot_size
                affordable_lots = int(math.floor(capital / lot_cost)) if lot_cost > 0 else 0
                lots = min(Config.lots, affordable_lots)
                if lots < 1:
                    skipped_for_capital += 1
                    previous_day = session_day
                    continue
                qty = lots * Config.lot_size
                required_capital = entry_fill * qty

            peak_capital_deployed = max(peak_capital_deployed, required_capital)
            position = {
                "entry_time": timestamp, "entry": entry_fill,
                "entry_market": raw_entry, "peak": raw_entry,
                "tp_armed": False, "quantity": qty,
                "entry_strike": float(row["contract_strike"])
                    if has_strike and pd.notna(row["contract_strike"]) else None,
            }

        previous_day = session_day

    if position is not None and len(data):
        trades.append(_close_trade(position, data.index[-1], float(data.iloc[-1]["close"]),
                                   "End of available data", slip_rate))

    columns = ["entry_time", "exit_time", "entry", "peak", "exit", "qty",
               "reason", "net_pnl", "strike"]
    log = pd.DataFrame(trades, columns=columns)
    net_pnl = float(log["net_pnl"].sum()) if not log.empty else 0.0
    if log.empty:
        max_drawdown, win_rate = 0.0, 0.0
    else:
        equity = log["net_pnl"].cumsum()
        max_drawdown = float((equity - equity.cummax().clip(lower=0)).min())
        win_rate = float((log["net_pnl"] > 0).mean() * 100)
    summary = {
        "total_trades": int(len(log)),
        "net_pnl": round(net_pnl, 2),
        "win_rate_pct": round(win_rate, 2),
        "max_drawdown": round(max_drawdown, 2),
        "capital": round(float(capital), 2),
        "return_on_capital_pct": round(net_pnl / float(capital) * 100, 2),
        "slippage_pct_each_side": round(float(slippage_pct), 4),
        "max_capital_deployed": round(peak_capital_deployed, 2),
        "entries_skipped_insufficient_capital": skipped_for_capital,
        "strike_boundary_exits": contract_boundary_exits,
        "strike_boundary_protection": bool(has_strike),
        "strike_metadata_available": bool(has_strike),
        "unknown_strike_candles": int(data["contract_known"].eq(False).sum())
            if has_strike else int(len(data)),
    }
    return summary, log


def _close_trade(position, exit_time, raw_exit, reason, slip_rate):
    exit_price = max(0.0, float(raw_exit) * (1.0 - slip_rate))
    qty = int(position["quantity"])
    net = (exit_price - position["entry"]) * qty - Config.fee_per_trade
    return {
        "entry_time": position["entry_time"], "exit_time": exit_time,
        "entry": round(float(position["entry"]), 2),
        "peak": round(float(position["peak"]), 2),
        "exit": round(exit_price, 2), "qty": qty, "reason": reason,
        "net_pnl": round(net, 2), "strike": position.get("entry_strike"),
    }
