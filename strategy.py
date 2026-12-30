"""EMA crossover options backtest with conservative candle-level exit handling."""
import pandas as pd

from config import NiftyBacktestConfig as Config


def add_indicators(candles):
    data = candles.copy().sort_index()
    data["ema_fast"] = data["close"].ewm(
        span=Config.fast_ema, adjust=False, min_periods=Config.fast_ema
    ).mean()
    data["ema_slow"] = data["close"].ewm(
        span=Config.slow_ema, adjust=False, min_periods=Config.slow_ema
    ).mean()
    data["cross_up"] = (
        (data["ema_fast"] > data["ema_slow"])
        & (data["ema_fast"].shift(1) <= data["ema_slow"].shift(1))
    )
    data["cross_down"] = (
        (data["ema_fast"] < data["ema_slow"])
        & (data["ema_fast"].shift(1) >= data["ema_slow"].shift(1))
    )
    return data


def _ratcheted_stop(entry, peak):
    initial_stop = entry - Config.initial_sl_pts
    # Keep the full initial stop until price has made a favourable new high.
    if peak <= entry:
        return initial_stop
    raw_stop = peak - Config.trail_sl_pts
    step = Config.trail_sl_step_pts
    if step and step > 0:
        gained = max(0.0, peak - entry)
        locked_steps = int(gained // step)
        raw_stop = max(initial_stop,
                       entry + locked_steps * step - Config.trail_sl_pts)
    return max(initial_stop, raw_stop)


def run_backtest(candles, quantity=None):
    """Enter at next candle open after EMA cross; no intrabar look-ahead.

    For same-candle ambiguity, stop checks use the peak known before that candle.
    Newly formed highs update trailing levels for the following candle.
    """
    data = add_indicators(candles)
    qty = int(quantity or (Config.lot_size * Config.lots))
    trades = []
    position = None
    previous_day = None

    for i in range(1, len(data)):
        timestamp = data.index[i]
        row = data.iloc[i]
        previous = data.iloc[i - 1]
        session_day = timestamp.date()

        if position is not None and session_day != previous_day:
            # Safety fallback: do not carry positions across sessions.
            exit_price = float(previous["close"])
            trades.append(_close_trade(position, timestamp, exit_price,
                                       "Session boundary", qty, 0.0))
            position = None

        if position is not None:
            old_peak = position["peak"]
            stop_level = _ratcheted_stop(position["entry"], old_peak)
            ttp_level = old_peak - Config.tp_trail_pts
            reason = None
            fill = None
            slip = 0.0

            # Conservative priority if both barriers are touched in one candle.
            if float(row["low"]) <= stop_level:
                reason, fill, slip = "Trailing SL", stop_level, Config.slippage_points
            elif position["tp_armed"] and float(row["low"]) <= ttp_level:
                reason, fill, slip = "Trailing TP", ttp_level, Config.slippage_points
            elif bool(row["cross_down"]):
                reason, fill = "EMA 9/21 bearish cross", float(row["close"])
            elif timestamp.time() >= Config.eod_exit_time:
                reason, fill = "EOD 15:20", float(row["close"])

            if reason:
                trades.append(_close_trade(
                    position, timestamp, fill, reason, qty, slip
                ))
                position = None
            else:
                position["peak"] = max(old_peak, float(row["high"]))
                if float(row["high"]) >= position["entry"] + Config.tp_arm_pts:
                    position["tp_armed"] = True

        # Entry signal is evaluated at candle close and filled at next candle open.
        if position is None and bool(previous["cross_up"]):
            if timestamp.time() >= Config.entry_time and timestamp.time() < Config.eod_exit_time:
                entry = float(row["open"])
                position = {
                    "entry_time": timestamp,
                    "entry": entry,
                    "peak": entry,
                    "tp_armed": False,
                }

        previous_day = session_day

    if position is not None and len(data):
        last_time = data.index[-1]
        last_close = float(data.iloc[-1]["close"])
        trades.append(_close_trade(
            position, last_time, last_close, "End of available data",
            qty, 0.0
        ))

    columns = [
        "entry_time", "exit_time", "entry", "peak", "exit",
        "qty", "reason", "net_pnl",
    ]
    log = pd.DataFrame(trades, columns=columns)
    if log.empty:
        summary = {
            "total_trades": 0,
            "net_pnl": 0.0,
            "win_rate_pct": 0.0,
            "max_drawdown": 0.0,
        }
        return summary, log

    equity = log["net_pnl"].cumsum()
    peak_equity = equity.cummax().clip(lower=0)
    drawdown = equity - peak_equity
    summary = {
        "total_trades": int(len(log)),
        "net_pnl": round(float(log["net_pnl"].sum()), 2),
        "win_rate_pct": round(float((log["net_pnl"] > 0).mean() * 100), 2),
        "max_drawdown": round(float(drawdown.min()), 2),
    }
    return summary, log


def _close_trade(position, exit_time, raw_exit, reason, quantity, slippage):
    exit_price = max(0.0, float(raw_exit) - float(slippage))
    gross = (exit_price - position["entry"]) * quantity
    net = gross - Config.fee_per_trade
    return {
        "entry_time": position["entry_time"],
        "exit_time": exit_time,
        "entry": round(float(position["entry"]), 2),
        "peak": round(float(position["peak"]), 2),
        "exit": round(exit_price, 2),
        "qty": int(quantity),
        "reason": reason,
        "net_pnl": round(net, 2),
    }
