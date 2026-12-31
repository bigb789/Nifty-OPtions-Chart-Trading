"""EMA crossover strategy using NIFTY spot signals and CE/PE option execution."""
import math
import pandas as pd
from config import NiftyBacktestConfig as Config


def add_indicators(candles):
    """Legacy single-option indicator path retained for existing tests."""
    data = candles.copy().sort_index()
    has_strike = ("strike" in data.columns and
                  pd.to_numeric(data["strike"], errors="coerce").notna().any())
    if has_strike:
        strike = pd.to_numeric(data["strike"], errors="coerce")
        changed = strike.ne(strike.shift()) | strike.isna() | strike.shift().isna()
        data["contract_segment"] = changed.cumsum().astype(int)
        data["contract_strike"] = strike
        data["contract_known"] = strike.notna()
        groups = data.groupby("contract_segment", sort=False)["close"]
        data["ema_fast"] = groups.transform(
            lambda x: x.ewm(span=Config.fast_ema, adjust=False,
                            min_periods=Config.fast_ema).mean())
        data["ema_slow"] = groups.transform(
            lambda x: x.ewm(span=Config.slow_ema, adjust=False,
                            min_periods=Config.slow_ema).mean())
    else:
        data["contract_segment"] = 0
        data["contract_strike"] = float("nan")
        data["contract_known"] = False
        data["ema_fast"] = data["close"].ewm(
            span=Config.fast_ema, adjust=False, min_periods=Config.fast_ema).mean()
        data["ema_slow"] = data["close"].ewm(
            span=Config.slow_ema, adjust=False, min_periods=Config.slow_ema).mean()
    same = data["contract_segment"].eq(data["contract_segment"].shift())
    data["cross_up"] = same & (data["ema_fast"] > data["ema_slow"]) & (
        data["ema_fast"].shift(1) <= data["ema_slow"].shift(1))
    data["cross_down"] = same & (data["ema_fast"] < data["ema_slow"]) & (
        data["ema_fast"].shift(1) >= data["ema_slow"].shift(1))
    if has_strike:
        data.loc[~data["contract_known"], ["cross_up", "cross_down"]] = False
    return data


def _effective_slippage_pct(base_pct, premium, volume, model="uniform"):
    """Return adverse per-side slippage percentage under an explicit proxy model.

    The premium/liquidity tiers are assumptions, not measured historical spreads.
    """
    base = float(base_pct)
    if model == "uniform":
        return base
    if model != "premium_liquidity":
        raise ValueError("execution_model must be 'uniform' or 'premium_liquidity'.")
    premium = max(0.0, float(premium))
    if premium < 50:
        premium_add = 0.50
    elif premium < 100:
        premium_add = 0.25
    elif premium < 200:
        premium_add = 0.10
    else:
        premium_add = 0.05
    try:
        volume_value = float(volume)
    except (TypeError, ValueError):
        volume_value = 0.0
    if math.isnan(volume_value) or volume_value <= 0:
        liquidity_add = 0.50
    elif volume_value < 1000:
        liquidity_add = 0.25
    elif volume_value < 5000:
        liquidity_add = 0.10
    else:
        liquidity_add = 0.0
    return base + premium_add + liquidity_add


def _ratcheted_stop(entry, peak):
    initial = entry - Config.initial_sl_pts
    if peak <= entry:
        return initial
    raw = peak - Config.trail_sl_pts
    step = Config.trail_sl_step_pts
    if step and step > 0:
        locked = int(max(0.0, peak - entry) // step)
        raw = max(initial, entry + locked * step - Config.trail_sl_pts)
    return max(initial, raw)


def _summary(log, capital, slippage_pct, skipped, peak_deployed, boundary_exits):
    net = float(log["net_pnl"].sum()) if not log.empty else 0.0
    if log.empty:
        drawdown, win_rate = 0.0, 0.0
    else:
        equity = log["net_pnl"].cumsum()
        drawdown = float((equity - equity.cummax().clip(lower=0)).min())
        win_rate = float((log["net_pnl"] > 0).mean() * 100)
    boundary_mask = (log["reason"] == "Strike boundary (rolling series)") if not log.empty and "reason" in log else pd.Series(False, index=log.index)
    non_boundary = log.loc[~boundary_mask] if not log.empty else log
    side_summary = {}
    if not log.empty and "option_type" in log:
        for side in ("CE", "PE"):
            side_log = log.loc[log["option_type"] == side]
            side_summary[f"{side.lower()}_trade_count"] = int(len(side_log))
            side_summary[f"{side.lower()}_net_pnl"] = round(float(side_log["net_pnl"].sum()), 2)
    return {
        "total_trades": int(len(log)), "net_pnl": round(net, 2),
        "win_rate_pct": round(win_rate, 2), "max_drawdown": round(drawdown, 2),
        "capital": round(float(capital), 2),
        "return_on_capital_pct": round(net / float(capital) * 100, 2),
        "slippage_pct_each_side": round(float(slippage_pct), 4),
        "max_capital_deployed": round(peak_deployed, 2),
        "entries_skipped_insufficient_capital": skipped,
        "strike_boundary_exits": boundary_exits,
        "strike_boundary_exit_pnl": round(float(log.loc[boundary_mask, "net_pnl"].sum()), 2) if not log.empty else 0.0,
        "non_boundary_trade_count": int(len(non_boundary)),
        "non_boundary_net_pnl": round(float(non_boundary["net_pnl"].sum()), 2) if not non_boundary.empty else 0.0,
        "strike_boundary_protection": True,
        "strike_metadata_available": True,
        **side_summary,
    }


def run_dual_backtest(call_candles, put_candles, slippage_pct=0.0,
                      capital=100000.0, trade_sides=("CE", "PE"),
                      index_candles=None, execution_model="uniform",
                      min_entry_volume=0.0):
    """Use NIFTY spot EMA crossovers; buy CE on bullish and PE on bearish crosses.

    Option OHLC is used only for fills/risk management. A position is closed
    when its observed rolling strike changes. No live orders are placed.
    """
    if slippage_pct < 0 or slippage_pct >= 100:
        raise ValueError("slippage_pct must be between 0 and 100.")
    if capital <= 0:
        raise ValueError("capital must be greater than zero.")
    allowed_sides = {str(side).upper() for side in trade_sides}
    if not allowed_sides or not allowed_sides.issubset({"CE", "PE"}):
        raise ValueError("trade_sides must contain CE, PE, or both.")

    def side_frame(frame, prefix):
        required = {"open", "high", "low", "close", "strike", "spot"}
        missing = required.difference(frame.columns)
        if missing:
            raise ValueError(f"{prefix} data missing columns: {sorted(missing)}")
        selected = set(required)
        data = frame.copy()
        if "volume" not in data.columns:
            data["volume"] = pd.NA
        selected.add("volume")
        renamed = data[list(selected)].copy()
        return renamed.rename(columns={c: f"{prefix}_{c}" for c in renamed.columns})

    ce_data = side_frame(call_candles, "ce")
    pe_data = side_frame(put_candles, "pe")
    if allowed_sides == {"CE"}:
        data = ce_data.copy()
    elif allowed_sides == {"PE"}:
        data = pe_data.copy()
    else:
        data = ce_data.join(pe_data, how="inner")
    data = data.sort_index()
    if index_candles is not None:
        required_index = {"open", "high", "low", "close"}
        missing_index = required_index.difference(index_candles.columns)
        if missing_index:
            raise ValueError(
                "NIFTY index data missing columns: "
                + ", ".join(sorted(missing_index))
            )
        index_data = index_candles[["open", "high", "low", "close"]].copy()
        index_data = index_data.sort_index()
        index_data = index_data[~index_data.index.duplicated(keep="last")]
        index_data["spot"] = pd.to_numeric(index_data["close"], errors="coerce")
        index_data["ema_fast"] = index_data["spot"].ewm(
            span=Config.fast_ema, adjust=False,
            min_periods=Config.fast_ema).mean()
        index_data["ema_slow"] = index_data["spot"].ewm(
            span=Config.slow_ema, adjust=False,
            min_periods=Config.slow_ema).mean()
        index_data["cross_up"] = (
            (index_data["ema_fast"] > index_data["ema_slow"])
            & (index_data["ema_fast"].shift(1) <= index_data["ema_slow"].shift(1))
        )
        index_data["cross_down"] = (
            (index_data["ema_fast"] < index_data["ema_slow"])
            & (index_data["ema_fast"].shift(1) >= index_data["ema_slow"].shift(1))
        )
        signal_columns = ["spot", "ema_fast", "ema_slow", "cross_up", "cross_down"]
        data = data.join(index_data[signal_columns], how="inner")
        data = data.dropna(subset=["spot"])
        if data.empty:
            raise ValueError(
                "No matching timestamps between NIFTY index candles and CE/PE options."
            )
    else:
        spot_columns = [column for column in ("ce_spot", "pe_spot") if column in data.columns]
        if not spot_columns:
            raise ValueError("Option data has no spot field and no independent index candles.")
        data["spot"] = data[spot_columns].bfill(axis=1).iloc[:, 0]
        data["ema_fast"] = data["spot"].ewm(
            span=Config.fast_ema, adjust=False, min_periods=Config.fast_ema).mean()
        data["ema_slow"] = data["spot"].ewm(
            span=Config.slow_ema, adjust=False, min_periods=Config.slow_ema).mean()
        data["cross_up"] = ((data["ema_fast"] > data["ema_slow"]) &
                            (data["ema_fast"].shift(1) <= data["ema_slow"].shift(1)))
        data["cross_down"] = ((data["ema_fast"] < data["ema_slow"]) &
                              (data["ema_fast"].shift(1) >= data["ema_slow"].shift(1)))

    if execution_model not in ("uniform", "premium_liquidity"):
        raise ValueError("execution_model must be 'uniform' or 'premium_liquidity'.")
    if float(min_entry_volume) < 0:
        raise ValueError("min_entry_volume must be zero or greater.")
    trades, position = [], None
    skipped, peak_deployed, boundary_exits = 0, 0.0, 0

    for i in range(1, len(data)):
        ts, row, prev = data.index[i], data.iloc[i], data.iloc[i - 1]
        day_change = ts.date() != prev.name.date() if hasattr(prev.name, "date") else False

        exited_this_bar = False
        if position is not None:
            strike_col = "ce_strike" if position["option_type"] == "CE" else "pe_strike"
            close_col = "ce_close" if position["option_type"] == "CE" else "pe_close"
            high_col = "ce_high" if position["option_type"] == "CE" else "pe_high"
            low_col = "ce_low" if position["option_type"] == "CE" else "pe_low"
            current_strike = row[strike_col]
            boundary = pd.isna(current_strike) or float(current_strike) != position["strike"]
            if boundary:
                exit_raw = float(prev[close_col])
                reason = "Strike boundary (rolling series)"
                boundary_exits += 1
            elif day_change:
                exit_raw = float(prev[close_col])
                reason = "Session boundary"
            else:
                stop = _ratcheted_stop(position["entry_market"], position["peak"])
                target_trail = position["peak"] - Config.tp_trail_pts
                reason, exit_raw = None, None
                if float(row[low_col]) <= stop:
                    reason, exit_raw = "Trailing SL", stop
                elif position["tp_armed"] and float(row[low_col]) <= target_trail:
                    reason, exit_raw = "Trailing TP", target_trail
                elif ((position["option_type"] == "CE" and bool(row["cross_down"])) or
                      (position["option_type"] == "PE" and bool(row["cross_up"]))):
                    reason, exit_raw = "Opposite NIFTY spot EMA crossover", float(row[close_col])
                elif ts.time() >= Config.eod_exit_time:
                    reason, exit_raw = "EOD 15:20", float(row[close_col])
                else:
                    position["peak"] = max(position["peak"], float(row[high_col]))
                    if float(row[high_col]) >= position["entry_market"] + Config.tp_arm_pts:
                        position["tp_armed"] = True

            if reason:
                exit_volume = prev.get(f"{'ce' if position['option_type'] == 'CE' else 'pe'}_volume", pd.NA) if reason in ("Session boundary", "Strike boundary (rolling series)") else row.get(f"{'ce' if position['option_type'] == 'CE' else 'pe'}_volume", pd.NA)
                exit_slip_pct = _effective_slippage_pct(
                    slippage_pct, exit_raw, exit_volume, execution_model
                )
                exit_fill = max(0.0, float(exit_raw) * (1.0 - exit_slip_pct / 100.0))
                pnl = (exit_fill - position["entry"]) * position["quantity"] - Config.fee_per_trade
                trades.append({
                    "entry_time": position["entry_time"],
                    "exit_time": prev.name if reason in ("Session boundary", "Strike boundary (rolling series)") else ts,
                    "option_type": position["option_type"], "strike": position["strike"],
                    "entry": round(position["entry"], 2),
                    "peak": round(position["peak"], 2),
                    "exit": round(exit_fill, 2), "qty": position["quantity"],
                    "reason": reason, "net_pnl": round(pnl, 2),
                    "entry_slippage_pct": position["entry_slippage_pct"],
                    "exit_slippage_pct": round(exit_slip_pct, 4),
                    "execution_model": execution_model,
                })
                position = None
                exited_this_bar = True

        if position is None and not exited_this_bar and Config.entry_time <= ts.time() < Config.eod_exit_time:
            if bool(prev["cross_up"]):
                side = "CE"
            elif bool(prev["cross_down"]):
                side = "PE"
            else:
                side = None
            if side and side in allowed_sides:
                prefix = "ce" if side == "CE" else "pe"
                strike = row[f"{prefix}_strike"]
                option_open = row[f"{prefix}_open"]
                volume = row.get(f"{prefix}_volume", pd.NA)
                volume_ok = (
                    (pd.isna(volume) and execution_model == "uniform"
                     and float(min_entry_volume) == 0.0)
                    or (pd.notna(volume) and float(volume) >= float(min_entry_volume))
                )
                if pd.notna(strike) and pd.notna(option_open) and volume_ok:
                    raw_entry = float(option_open)
                    entry_slip_pct = _effective_slippage_pct(
                        slippage_pct, raw_entry, volume, execution_model
                    )
                    entry_fill = raw_entry * (1.0 + entry_slip_pct / 100.0)
                    lot_cost = entry_fill * Config.lot_size
                    lots = min(Config.lots, int(math.floor(capital / lot_cost))) if lot_cost > 0 else 0
                    if lots < 1:
                        skipped += 1
                    else:
                        qty = lots * Config.lot_size
                        required = entry_fill * qty
                        peak_deployed = max(peak_deployed, required)
                        position = {
                            "entry_time": ts, "option_type": side,
                            "strike": float(strike), "entry": entry_fill,
                            "entry_market": raw_entry, "peak": raw_entry,
                            "tp_armed": False, "quantity": qty,
                            "entry_slippage_pct": round(entry_slip_pct, 4),
                        }

    if position is not None and len(data):
        prefix = "ce" if position["option_type"] == "CE" else "pe"
        raw_exit = float(data.iloc[-1][f"{prefix}_close"])
        last_row = data.iloc[-1]
        last_volume = last_row.get(f"{prefix}_volume", pd.NA)
        exit_slip_pct = _effective_slippage_pct(
            slippage_pct, raw_exit, last_volume, execution_model
        )
        exit_fill = max(0.0, raw_exit * (1.0 - exit_slip_pct / 100.0))
        pnl = (exit_fill - position["entry"]) * position["quantity"] - Config.fee_per_trade
        trades.append({
            "entry_time": position["entry_time"], "exit_time": data.index[-1],
            "option_type": position["option_type"], "strike": position["strike"],
            "entry": round(position["entry"], 2), "peak": round(position["peak"], 2),
            "exit": round(exit_fill, 2), "qty": position["quantity"],
            "reason": "End of available data", "net_pnl": round(pnl, 2),
            "entry_slippage_pct": position["entry_slippage_pct"],
            "exit_slippage_pct": round(exit_slip_pct, 4),
            "execution_model": execution_model,
        })

    columns = ["entry_time", "exit_time", "option_type", "strike", "entry",
               "peak", "exit", "qty", "reason", "net_pnl",
               "entry_slippage_pct", "exit_slippage_pct", "execution_model"]
    log = pd.DataFrame(trades, columns=columns)
    summary = _summary(log, capital, slippage_pct, skipped, peak_deployed, boundary_exits)
    summary["allowed_option_sides"] = sorted(allowed_sides)
    summary["signal_source"] = (
        "NIFTY 50 index candles" if index_candles is not None
        else "Rolling-option spot field (legacy fallback)"
    )
    return summary, log


def run_backtest(candles, quantity=None, slippage_pct=0.0, capital=100000.0):
    """Legacy single-option backtest retained for backwards compatibility."""
    if slippage_pct < 0 or slippage_pct >= 100:
        raise ValueError("slippage_pct must be between 0 and 100.")
    if capital <= 0:
        raise ValueError("capital must be greater than zero.")
    if quantity is not None and int(quantity) <= 0:
        raise ValueError("quantity must be greater than zero.")
    data = add_indicators(candles)
    has_strike = ("strike" in candles.columns and
                  pd.to_numeric(candles["strike"], errors="coerce").notna().any())
    slip = float(slippage_pct) / 100.0
    trades, position = [], None
    skipped, peak_deployed, boundary_exits = 0, 0.0, 0
    previous_day = None
    for i in range(1, len(data)):
        ts, row, prev = data.index[i], data.iloc[i], data.iloc[i - 1]
        segment_changed = row["contract_segment"] != prev["contract_segment"]
        if position is not None and segment_changed:
            reason, raw_exit = "Strike boundary (rolling series)", float(prev["close"])
            boundary_exits += 1
        elif position is not None and ts.date() != previous_day:
            reason, raw_exit = "Session boundary", float(prev["close"])
        elif position is not None:
            stop = _ratcheted_stop(position["entry_market"], position["peak"])
            target = position["peak"] - Config.tp_trail_pts
            reason, raw_exit = None, None
            if float(row["low"]) <= stop:
                reason, raw_exit = "Trailing SL", stop
            elif position["tp_armed"] and float(row["low"]) <= target:
                reason, raw_exit = "Trailing TP", target
            elif bool(row["cross_down"]):
                reason, raw_exit = "EMA 9/21 bearish cross", float(row["close"])
            elif ts.time() >= Config.eod_exit_time:
                reason, raw_exit = "EOD 15:20", float(row["close"])
            else:
                position["peak"] = max(position["peak"], float(row["high"]))
                if float(row["high"]) >= position["entry_market"] + Config.tp_arm_pts:
                    position["tp_armed"] = True
        else:
            reason, raw_exit = None, None
        if position is not None and reason:
            exit_fill = max(0.0, float(raw_exit) * (1.0 - slip))
            pnl = (exit_fill - position["entry"]) * position["quantity"] - Config.fee_per_trade
            trades.append({"entry_time": position["entry_time"], "exit_time": ts,
                           "entry": round(position["entry"], 2),
                           "peak": round(position["peak"], 2), "exit": round(exit_fill, 2),
                           "qty": position["quantity"], "reason": reason,
                           "net_pnl": round(pnl, 2), "strike": position.get("strike")})
            position = None
        valid = bool(row["contract_known"]) if has_strike else True
        if position is None and not segment_changed and valid and bool(prev["cross_up"]) and Config.entry_time <= ts.time() < Config.eod_exit_time:
            raw = float(row["open"])
            entry = raw * (1.0 + slip)
            if quantity is not None:
                qty = int(quantity)
                if entry * qty > capital:
                    skipped += 1
                    previous_day = ts.date()
                    continue
            else:
                lots = min(Config.lots, int(math.floor(capital / (entry * Config.lot_size)))) if entry > 0 else 0
                if lots < 1:
                    skipped += 1
                    previous_day = ts.date()
                    continue
                qty = lots * Config.lot_size
            peak_deployed = max(peak_deployed, entry * qty)
            position = {"entry_time": ts, "entry": entry, "entry_market": raw,
                        "peak": raw, "tp_armed": False, "quantity": qty,
                        "strike": float(row["contract_strike"]) if has_strike else None}
        previous_day = ts.date()
    if position is not None and len(data):
        raw = float(data.iloc[-1]["close"])
        exit_fill = max(0.0, raw * (1.0 - slip))
        pnl = (exit_fill - position["entry"]) * position["quantity"] - Config.fee_per_trade
        trades.append({"entry_time": position["entry_time"], "exit_time": data.index[-1],
                       "entry": round(position["entry"], 2), "peak": round(position["peak"], 2),
                       "exit": round(exit_fill, 2), "qty": position["quantity"],
                       "reason": "End of available data", "net_pnl": round(pnl, 2),
                       "strike": position.get("strike")})
    log = pd.DataFrame(trades, columns=["entry_time", "exit_time", "entry", "peak",
                                        "exit", "qty", "reason", "net_pnl", "strike"])
    summary = _summary(log, capital, slippage_pct, skipped, peak_deployed, boundary_exits)
    summary["strike_boundary_protection"] = bool(has_strike)
    summary["strike_metadata_available"] = bool(has_strike)
    summary["unknown_strike_candles"] = int(data["contract_known"].eq(False).sum()) if has_strike else int(len(data))
    return summary, log


def _close_trade(position, exit_time, raw_exit, reason, slip_rate):
    exit_price = max(0.0, float(raw_exit) * (1.0 - slip_rate))
    qty = int(position["quantity"])
    net = (exit_price - position["entry"]) * qty - Config.fee_per_trade
    return {"entry_time": position["entry_time"], "exit_time": exit_time,
            "entry": round(float(position["entry"]), 2),
            "peak": round(float(position["peak"]), 2),
            "exit": round(exit_price, 2), "qty": qty, "reason": reason,
            "net_pnl": round(net, 2), "strike": position.get("entry_strike")}
