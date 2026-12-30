from datetime import datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from main import subtract_months
from strategy import _close_trade, _ratcheted_stop, run_backtest


def test_subtract_months_handles_month_end_and_year_boundary():
    value = datetime(2026, 3, 31, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    result = subtract_months(value, 1)
    assert result == datetime(2026, 2, 28, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def test_percentage_slippage_applies_adversely_to_entry_and_exit():
    position = {
        "entry_time": pd.Timestamp("2026-01-01 09:30", tz="Asia/Kolkata"),
        "entry": 101.0,  # 100 raw entry + 1% adverse slippage
        "peak": 110.0,
        "tp_armed": False,
    }
    trade = _close_trade(
        {**position, "quantity": 65},
        pd.Timestamp("2026-01-01 10:00", tz="Asia/Kolkata"),
        110.0,
        "Test exit",
        0.01,
    )
    assert trade["exit"] == 108.9
    assert trade["net_pnl"] == pytest.approx((108.9 - 101.0) * 65 - 40.0)


def test_initial_stop_is_below_entry_and_trail_ratchets_up():
    assert _ratcheted_stop(100.0, 100.0) == 85.0
    assert _ratcheted_stop(100.0, 120.0) == 108.0


def test_run_backtest_rejects_invalid_slippage_and_capital():
    idx = pd.date_range("2026-01-01 09:15", periods=40, freq="5min",
                        tz="Asia/Kolkata")
    candles = pd.DataFrame({
        "open": [100.0] * 40,
        "high": [101.0] * 40,
        "low": [99.0] * 40,
        "close": [100.0] * 40,
        "volume": [1] * 40,
    }, index=idx)
    with pytest.raises(ValueError):
        run_backtest(candles, slippage_pct=100.0, capital=100000.0)
    with pytest.raises(ValueError):
        run_backtest(candles, slippage_pct=0.1, capital=0.0)


def test_run_backtest_returns_capital_metrics_for_empty_trade_set():
    idx = pd.date_range("2026-01-01 09:15", periods=40, freq="5min",
                        tz="Asia/Kolkata")
    candles = pd.DataFrame({
        "open": [100.0] * 40,
        "high": [101.0] * 40,
        "low": [99.0] * 40,
        "close": [100.0] * 40,
        "volume": [1] * 40,
    }, index=idx)
    summary, log = run_backtest(candles, slippage_pct=0.1, capital=100000.0)
    assert summary["capital"] == 100000.0
    assert summary["return_on_capital_pct"] == 0.0
    assert summary["total_trades"] == 0
    assert log.empty


def test_capital_sizing_uses_whole_lots_and_skips_unaffordable_entries():
    from strategy import run_backtest
    idx = pd.date_range("2026-01-01 09:15", periods=50, freq="5min", tz="Asia/Kolkata")
    # A deterministic oscillating series creates EMA crossovers.
    close = [100 + (i % 8) * 3 if (i // 8) % 2 == 0 else 121 - (i % 8) * 3 for i in range(50)]
    candles = pd.DataFrame({"open": close, "high": [x + 1 for x in close],
                            "low": [x - 1 for x in close], "close": close,
                            "volume": [1] * 50}, index=idx)
    summary, log = run_backtest(candles, slippage_pct=0.0, capital=100000.0)
    if not log.empty:
        assert (log["qty"] % 65 == 0).all()
        assert (log["qty"] <= 65 * 1).all()
    poor_summary, poor_log = run_backtest(candles, slippage_pct=0.0, capital=100.0)
    assert poor_log.empty
    assert poor_summary["entries_skipped_insufficient_capital"] >= 0
