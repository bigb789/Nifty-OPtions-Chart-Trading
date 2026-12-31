import pandas as pd
import pytest

from dynamic_pe_backtest import (select_atm_minus_two_strike, select_atm_minus_one_strike, build_dynamic_pe_frame)


def test_atm_minus_two_selects_two_listed_steps_below_nearest_atm():
    strikes = [24000, 24050, 24100, 24150, 24200, 24250]
    assert select_atm_minus_two_strike(24210, strikes) == 24100
    assert select_atm_minus_two_strike(24010, strikes) == 24000


def test_atm_minus_two_rejects_insufficient_ladder():
    with pytest.raises(ValueError, match="At least 3"):
        select_atm_minus_two_strike(24000, [23950, 24000])


def test_dynamic_frame_uses_previous_spot_close_not_current_close():
    idx = pd.date_range("2026-06-01 09:15", periods=3, freq="5min",
                        tz="Asia/Kolkata")
    index = pd.DataFrame({"close": [24100, 24200, 24300]}, index=idx)
    frames = {}
    for strike in (24000, 24050, 24100, 24150, 24200, 24250, 24300):
        frames[strike] = pd.DataFrame({
            "open": [100 + strike / 1000] * 3,
            "high": [102 + strike / 1000] * 3,
            "low": [99 + strike / 1000] * 3,
            "close": [101 + strike / 1000] * 3,
            "volume": [100] * 3,
            "strike": [strike] * 3,
            "contract_id": [f"NIFTY_{strike}_PE"] * 3,
            "expiry": [pd.Timestamp("2026-06-30").date()] * 3,
            "option_type": ["PE"] * 3,
        }, index=idx)
    dynamic = build_dynamic_pe_frame(index, frames)
    # First row uses first close only to seed the selector; subsequent rows
    # must use the prior bar's close, not the current bar's close.
    assert dynamic["strike"].tolist() == [24000, 24000, 24100]
    assert dynamic["selection_reference_spot"].tolist() == [24100, 24100, 24200]



def test_atm_minus_one_selects_one_listed_step_below_nearest_atm():
    strikes = [24000, 24050, 24100, 24150, 24200, 24250]
    assert select_atm_minus_one_strike(24210, strikes) == 24150
    assert select_atm_minus_one_strike(24010, strikes) == 24000


def test_dynamic_atm_one_frame_uses_previous_spot_close():
    idx = pd.date_range("2026-06-01 09:15", periods=3, freq="5min",
                        tz="Asia/Kolkata")
    index = pd.DataFrame({"close": [24100, 24200, 24300]}, index=idx)
    frames = {}
    for strike in (24000, 24050, 24100, 24150, 24200, 24250, 24300):
        frames[strike] = pd.DataFrame({
            "open": [100.0] * 3,
            "high": [102.0] * 3,
            "low": [99.0] * 3,
            "close": [101.0] * 3,
            "volume": [100] * 3,
            "strike": [strike] * 3,
            "contract_id": [f"NIFTY_{strike}_PE"] * 3,
            "expiry": [pd.Timestamp("2026-06-30").date()] * 3,
            "option_type": ["PE"] * 3,
        }, index=idx)
    dynamic = build_dynamic_pe_frame(index, frames, steps_below=1)
    assert dynamic["strike"].tolist() == [24050, 24050, 24150]
    assert dynamic["selection_reference_spot"].tolist() == [24100, 24100, 24200]


def test_premium_liquidity_slippage_proxy_increases_for_low_premium_and_low_volume():
    from strategy import _effective_slippage_pct

    uniform = _effective_slippage_pct(0.25, 150.0, 10000, "uniform")
    liquid_high_premium = _effective_slippage_pct(
        0.25, 250.0, 10000, "premium_liquidity"
    )
    illiquid_low_premium = _effective_slippage_pct(
        0.25, 30.0, 500, "premium_liquidity"
    )
    assert uniform == 0.25
    assert liquid_high_premium == 0.30
    assert illiquid_low_premium == 1.0


def test_premium_liquidity_slippage_rejects_unknown_model():
    from strategy import _effective_slippage_pct

    with pytest.raises(ValueError, match="execution_model"):
        _effective_slippage_pct(0.25, 100.0, 1000, "unknown")
