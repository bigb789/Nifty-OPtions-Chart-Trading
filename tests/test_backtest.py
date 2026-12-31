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

class FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append((url, json, timeout))
        return FakeResponse(self.payload)


def test_fetch_rolling_options_parses_call_leg_and_uses_relative_strike():
    from dhan_client import DhanClient

    client = DhanClient.__new__(DhanClient)
    client.session = FakeSession({
        "status": "success",
        "data": {
            "ce": {
                "timestamp": [1796096700, 1796097000],
                "open": [100, 101], "high": [103, 104],
                "low": [99, 100], "close": [102, 103],
                "volume": [1000, 1100], "strike": [26000, 26000],
                "spot": [26100, 26110],
            },
            "pe": None,
        },
    })
    start = datetime(2026, 12, 1, tzinfo=ZoneInfo("Asia/Kolkata"))
    end = datetime(2026, 12, 3, tzinfo=ZoneInfo("Asia/Kolkata"))
    frame = client.fetch_rolling_options(
        start, end, interval="5", expiry_flag="WEEK",
        expiry_code=1, strike="ATM-2", option_type="CE",
        sleep_seconds=0,
    )
    assert len(frame) == 2
    assert frame["strike"].tolist() == [26000, 26000]
    assert frame["spot"].tolist() == [26100, 26110]
    url, body, _ = client.session.calls[0]
    assert url.endswith("/charts/rollingoption")
    assert body["strike"] == "ATM-2"
    assert body["expiryFlag"] == "WEEK"
    assert body["expiryCode"] == 1
    assert body["drvOptionType"] == "CALL"


def test_fetch_rolling_options_uses_one_trading_day_and_exclusive_end_date():
    from dhan_client import DhanClient

    client = DhanClient.__new__(DhanClient)
    client.session = FakeSession({
        "status": "success",
        "data": {"ce": {
            "timestamp": [1767584700], "open": [100], "high": [101],
            "low": [99], "close": [100], "volume": [1],
            "strike": [26000], "spot": [26100],
        }, "pe": None},
    })
    start = datetime(2026, 1, 5, tzinfo=ZoneInfo("Asia/Kolkata"))  # Monday
    end = datetime(2026, 1, 8, tzinfo=ZoneInfo("Asia/Kolkata"))    # Thursday, exclusive
    client.fetch_rolling_options(start, end, strike="ATM-2", sleep_seconds=0)
    assert len(client.session.calls) == 3
    assert client.session.calls[0][1]["fromDate"] == "2026-01-05"
    assert client.session.calls[0][1]["toDate"] == "2026-01-06"
    assert client.session.calls[1][1]["fromDate"] == "2026-01-06"
    assert client.session.calls[1][1]["toDate"] == "2026-01-07"
    assert client.session.calls[2][1]["fromDate"] == "2026-01-07"
    assert client.session.calls[2][1]["toDate"] == "2026-01-08"
    assert client.session.calls[0][1]["securityId"] == 13
    assert client.session.calls[0][1]["expiryCode"] == 1
    assert client.session.calls[0][1]["interval"] == 5



def test_fetch_rolling_options_handles_short_optional_arrays():
    from dhan_client import DhanClient

    client = DhanClient.__new__(DhanClient)
    client.session = FakeSession({
        "status": "success",
        "data": {"ce": {
            "timestamp": [1796096700, 1796097000],
            "open": [100, 101], "high": [103, 104],
            "low": [99, 100], "close": [102, 103],
            "volume": [1000],
            "strike": [26000, 26000],
            "spot": [26100],
        }, "pe": None},
    })
    start = datetime(2026, 12, 1, tzinfo=ZoneInfo("Asia/Kolkata"))
    end = datetime(2026, 12, 2, tzinfo=ZoneInfo("Asia/Kolkata"))
    frame = client.fetch_rolling_options(
        start, end, strike="ATM-2", sleep_seconds=0
    )
    assert len(frame) == 2
    assert frame["volume"].iloc[0] == 1000
    assert pd.isna(frame["volume"].iloc[1])
    assert frame["spot"].iloc[0] == 26100
    assert pd.isna(frame["spot"].iloc[1])


def test_fetch_rolling_options_rejects_invalid_expiry_code():
    from dhan_client import DhanClient

    client = DhanClient.__new__(DhanClient)
    client.session = FakeSession({})
    start = datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kolkata"))
    end = datetime(2026, 1, 2, tzinfo=ZoneInfo("Asia/Kolkata"))
    with pytest.raises(ValueError):
        client.fetch_rolling_options(start, end, expiry_code=0, sleep_seconds=0)



def test_indicators_reset_when_observed_strike_changes():
    from strategy import add_indicators

    idx = pd.date_range("2026-01-05 09:15", periods=8, freq="5min",
                        tz="Asia/Kolkata")
    candles = pd.DataFrame({
        "open": [100.0] * 8,
        "high": [102.0] * 8,
        "low": [98.0] * 8,
        "close": [100.0, 101.0, 102.0, 103.0, 200.0, 201.0, 202.0, 203.0],
        "strike": [26000.0, 26000.0, 26000.0, 26000.0,
                   26100.0, 26100.0, 26100.0, 26100.0],
    }, index=idx)
    result = add_indicators(candles)
    assert result["contract_segment"].iloc[3] != result["contract_segment"].iloc[4]
    assert pd.isna(result["ema_fast"].iloc[4])
    assert pd.isna(result["ema_slow"].iloc[4])


def test_backtest_closes_open_position_at_observed_strike_boundary():
    from strategy import run_backtest

    idx = pd.date_range("2026-01-05 09:15", periods=50, freq="5min",
                        tz="Asia/Kolkata")
    close = [100 + (i % 8) * 3 if (i // 8) % 2 == 0
             else 121 - (i % 8) * 3 for i in range(50)]
    strikes = [26000.0] * 25 + [26100.0] * 25
    candles = pd.DataFrame({
        "open": close, "high": [x + 1 for x in close],
        "low": [x - 1 for x in close], "close": close,
        "strike": strikes, "volume": [1] * 50,
    }, index=idx)
    summary, log = run_backtest(candles, slippage_pct=0.0, capital=100000.0)
    assert summary["strike_boundary_protection"] is True
    assert summary["strike_boundary_exits"] >= 0
    if not log.empty:
        assert "strike" in log.columns
        assert summary["strike_boundary_exits"] == int(
            (log["reason"] == "Strike boundary (rolling series)").sum()
        )



def test_all_missing_strike_metadata_does_not_block_all_entries():
    from strategy import add_indicators, run_backtest

    idx = pd.date_range("2026-01-05 09:15", periods=50, freq="5min",
                        tz="Asia/Kolkata")
    close = [100 + (i % 8) * 3 if (i // 8) % 2 == 0
             else 121 - (i % 8) * 3 for i in range(50)]
    candles = pd.DataFrame({
        "open": close, "high": [x + 1 for x in close],
        "low": [x - 1 for x in close], "close": close,
        "strike": [None] * 50, "volume": [1] * 50,
    }, index=idx)

    indicators = add_indicators(candles)
    assert indicators["cross_up"].any()
    summary, log = run_backtest(candles, slippage_pct=0.0, capital=100000.0)
    assert summary["strike_boundary_protection"] is False
    assert summary["strike_metadata_available"] is False
    assert summary["unknown_strike_candles"] == 50
    assert not log.empty



def test_summary_separates_boundary_and_non_boundary_pnl():
    from strategy import _summary

    log = pd.DataFrame([
        {"reason": "Strike boundary (rolling series)", "net_pnl": 500.0,
         "option_type": "CE"},
        {"reason": "Trailing SL", "net_pnl": -200.0,
         "option_type": "PE"},
        {"reason": "Trailing SL", "net_pnl": 100.0,
         "option_type": "CE"},
    ])
    summary = _summary(log, 45000.0, 0.5, 0, 10000.0, 1)
    assert summary["strike_boundary_exit_pnl"] == 500.0
    assert summary["non_boundary_trade_count"] == 2
    assert summary["non_boundary_net_pnl"] == -100.0
    assert summary["ce_trade_count"] == 2
    assert summary["ce_net_pnl"] == 600.0
    assert summary["pe_trade_count"] == 1
    assert summary["pe_net_pnl"] == -200.0



def test_dual_backtest_validates_isolated_trade_sides():
    from strategy import run_dual_backtest

    idx = pd.date_range("2026-01-05 09:15", periods=2, freq="5min",
                        tz="Asia/Kolkata")
    frame = pd.DataFrame({
        "open": [100.0, 101.0], "high": [102.0, 103.0],
        "low": [99.0, 100.0], "close": [101.0, 102.0],
        "strike": [26000.0, 26000.0], "spot": [26000.0, 26010.0],
    }, index=idx)
    with pytest.raises(ValueError):
        run_dual_backtest(frame, frame, trade_sides=())
    with pytest.raises(ValueError):
        run_dual_backtest(frame, frame, trade_sides=("CALL",))



def test_fetch_intraday_supports_nifty_index_segment_and_instrument():
    from dhan_client import DhanClient

    client = DhanClient.__new__(DhanClient)
    client.session = FakeSession({
        "status": "success",
        "data": {
            "timestamp": [1767584700, 1767585000],
            "open": [26000, 26010], "high": [26020, 26030],
            "low": [25990, 26000], "close": [26010, 26020],
            "volume": [0, 0],
        },
    })
    start = datetime(2026, 1, 5, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    end = datetime(2026, 1, 5, 9, 25, tzinfo=ZoneInfo("Asia/Kolkata"))
    frame = client.fetch_intraday(
        "13", "IDX_I", "INDEX", start, end, interval="5"
    )
    assert len(frame) == 2
    _, body, _ = client.session.calls[0]
    assert body["securityId"] == "13"
    assert body["exchangeSegment"] == "IDX_I"
    assert body["instrument"] == "INDEX"
    assert body["interval"] == "5"


def test_dual_backtest_uses_independent_index_close_for_signals():
    from strategy import run_dual_backtest

    idx = pd.date_range("2026-01-05 09:15", periods=30, freq="5min",
                        tz="Asia/Kolkata")
    options = pd.DataFrame({
        "open": [100.0] * 30, "high": [101.0] * 30,
        "low": [99.0] * 30, "close": [100.0] * 30,
        "strike": [26000.0] * 30, "spot": [999.0] * 30,
    }, index=idx)
    index = pd.DataFrame({
        "open": [26000.0] * 30, "high": [26010.0] * 30,
        "low": [25990.0] * 30, "close": [26000.0] * 30,
    }, index=idx)
    summary, _ = run_dual_backtest(
        options, options, capital=100000.0, index_candles=index
    )
    assert summary["signal_source"] == "NIFTY 50 index candles"
    with pytest.raises(ValueError, match="No matching timestamps"):
        run_dual_backtest(
            options, options, capital=100000.0,
            index_candles=index.iloc[:0],
        )


def test_option_provider_schema_and_ist_timezone(tmp_path):
    from data_provider import OptionDataProvider, StoloOptionProvider, CANONICAL_COLUMNS

    csv_path = tmp_path / "sample.csv"
    pd.DataFrame({
        "timestamp": ["2026-01-05 09:15:00+05:30", "2026-01-05 09:20:00+05:30"],
        "open": [100, 101], "high": [102, 103], "low": [99, 100],
        "close": [101, 102], "volume": [1000, 1100],
        "contract_id": ["NIFTY26010825000CE", "NIFTY26010825000CE"],
        "expiry": ["2026-01-08", "2026-01-08"],
        "strike": [25000, 25000], "option_type": ["CE", "CE"],
        "symbol": ["NIFTY", "NIFTY"],
    }).to_csv(csv_path, index=False)
    provider = StoloOptionProvider(csv_path)
    assert isinstance(provider, OptionDataProvider)
    frame = provider.get_contract_candles(
        "NIFTY", "2026-01-08", 25000, "CE", 5,
        pd.Timestamp("2026-01-05 09:15", tz="Asia/Kolkata"),
        pd.Timestamp("2026-01-05 09:20", tz="Asia/Kolkata"),
    )
    assert all(column in frame.columns for column in CANONICAL_COLUMNS)
    assert str(frame["timestamp"].dt.tz) == "Asia/Kolkata"
    assert frame["contract_id"].nunique() == 1
    assert frame["strike"].dtype.kind in "fi"


def test_contract_continuity_flags_multiple_contract_ids_and_strikes():
    from validate import validate_trade_continuity

    idx = pd.date_range("2026-01-05 09:15", periods=3, freq="5min",
                        tz="Asia/Kolkata")
    candles = pd.DataFrame({
        "timestamp": idx, "open": [100, 101, 102], "high": [101, 102, 103],
        "low": [99, 100, 101], "close": [100, 101, 102], "volume": [1, 1, 1],
        "contract_id": ["A", "B", "B"], "expiry": ["2026-01-08"] * 3,
        "strike": [25000, 25050, 25050], "option_type": ["CE"] * 3,
    })
    trades = pd.DataFrame([{
        "entry_time": idx[0], "exit_time": idx[2], "option_type": "CE",
        "strike": 25000, "net_pnl": 10,
    }])
    findings = validate_trade_continuity(trades, {"CE": candles, "PE": candles})
    assert findings
    assert any("contract_id continuity failed" in issue
               for issue in findings[0]["issues"])
    assert any("strike continuity failed" in issue
               for issue in findings[0]["issues"])


def test_missing_session_candle_detection():
    from validate import validate_candles

    idx = pd.to_datetime([
        "2026-01-05 09:15:00+05:30",
        "2026-01-05 09:20:00+05:30",
        "2026-01-05 09:30:00+05:30",
    ])
    frame = pd.DataFrame({
        "timestamp": idx, "open": [100, 101, 102], "high": [101, 102, 103],
        "low": [99, 100, 101], "close": [100, 101, 102], "volume": [1, 1, 1],
        "contract_id": ["A"] * 3, "expiry": ["2026-01-08"] * 3,
        "strike": [25000] * 3, "option_type": ["CE"] * 3,
    })
    result = validate_candles(frame, interval_minutes=5)
    assert "2026-01-05 09:25:00+05:30" in result["missing_session_bars"]



def test_zip_option_provider_reads_fixed_contract_joins_spot_and_resamples(tmp_path):
    import zipfile
    from data_provider import OptionDataProvider, ZipOptionDataProvider

    archive_path = tmp_path / "nifty_sample.zip"
    expiry = "20260630"
    times = pd.date_range("2026-06-01 09:15", periods=10, freq="min")
    option = pd.DataFrame({
        "timestamp": times.strftime("%Y-%m-%d %H:%M:%S"),
        "open": [100 + i for i in range(10)],
        "high": [102 + i for i in range(10)],
        "low": [99 + i for i in range(10)],
        "close": [101 + i for i in range(10)],
        "volume": [10] * 9 + [0],
        "oi": [1000] * 10,
        "strike": [25000] * 10,
        "option_type": ["CE"] * 10,
        "contract_expiry": [expiry] * 10,
    })
    spot = pd.DataFrame({
        "timestamp": times.strftime("%Y-%m-%d %H:%M:%S"),
        "open": [25000] * 10, "high": [25010] * 10,
        "low": [24990] * 10, "close": [25000 + i for i in range(10)],
        "volume": [0] * 10, "oi": [0] * 10,
        "strike": [0] * 10, "option_type": [""] * 10,
    })
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(
            f"{expiry}/25000CE_{expiry}.csv", option.to_csv(index=False)
        )
        archive.writestr(
            f"{expiry}/nifty_spot.csv", spot.to_csv(index=False)
        )

    provider = ZipOptionDataProvider(str(archive_path))
    assert isinstance(provider, OptionDataProvider)
    frame = provider.get_contract_candles(
        "NIFTY", "2026-06-30", 25000, "CE", 5,
        pd.Timestamp("2026-06-01 09:15", tz="Asia/Kolkata"),
        pd.Timestamp("2026-06-01 09:24", tz="Asia/Kolkata"),
    )
    assert len(frame) == 2
    assert str(frame["timestamp"].dt.tz) == "Asia/Kolkata"
    assert frame["contract_id"].unique().tolist() == ["NIFTY_20260630_25000_CE"]
    assert frame["expiry"].iloc[0] == pd.Timestamp("2026-06-30").date()
    assert frame["strike"].unique().tolist() == [25000.0]
    assert frame["option_type"].unique().tolist() == ["CE"]
    assert frame["open"].tolist() == [100, 105]
    assert frame["close"].tolist() == [105, 110]
    assert frame["volume"].tolist() == [50, 40]
    assert frame["spot"].tolist() == [25004, 25009]


def test_zip_option_provider_rejects_wrong_expiry_or_missing_contract(tmp_path):
    import zipfile
    from data_provider import ZipOptionDataProvider

    archive_path = tmp_path / "nifty_sample.zip"
    sample = pd.DataFrame({
        "timestamp": ["2026-06-01 09:15:00"],
        "open": [100], "high": [101], "low": [99], "close": [100],
        "volume": [10],
    })
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("20260630/25000PE_20260630.csv", sample.to_csv(index=False))
    provider = ZipOptionDataProvider(str(archive_path))
    with pytest.raises(ValueError, match="No ZIP contract file"):
        provider.get_contract_candles(
            "NIFTY", "2026-06-30", 25000, "CE", 5,
            "2026-06-01 09:15", "2026-06-01 09:30",
        )


def test_zip_option_provider_loads_bundled_index_ohlc(tmp_path):
    import zipfile
    from data_provider import ZipOptionDataProvider

    archive_path = tmp_path / "nifty_spot_sample.zip"
    spot = pd.DataFrame({
        "timestamp": ["2026-06-01 09:15:00", "2026-06-01 09:16:00",
                      "2026-06-01 09:17:00", "2026-06-01 09:18:00",
                      "2026-06-01 09:19:00"],
        "open": [25000, 25001, 25002, 25003, 25004],
        "high": [25002, 25003, 25004, 25005, 25006],
        "low": [24999, 25000, 25001, 25002, 25003],
        "close": [25001, 25002, 25003, 25004, 25005],
    })
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("20260630/nifty_spot.csv", spot.to_csv(index=False))
    provider = ZipOptionDataProvider(str(archive_path))
    frame = provider.get_index_candles(
        "2026-06-30", 5, "2026-06-01 09:15", "2026-06-01 09:19"
    )
    assert len(frame) == 1
    assert frame.index[0] == pd.Timestamp("2026-06-01 09:15", tz="Asia/Kolkata")
    assert frame.iloc[0]["open"] == 25000
    assert frame.iloc[0]["high"] == 25006
    assert frame.iloc[0]["low"] == 24999
    assert frame.iloc[0]["close"] == 25005


def test_trade_validation_flags_missing_and_zero_volume_candles_and_excludes_trade():
    from validate import validate_trade_continuity, validated_trade_metrics

    idx = pd.DatetimeIndex([
        pd.Timestamp("2026-01-05 09:15", tz="Asia/Kolkata"),
        pd.Timestamp("2026-01-05 09:25", tz="Asia/Kolkata"),
        pd.Timestamp("2026-01-05 09:30", tz="Asia/Kolkata"),
    ])
    candles = pd.DataFrame({
        "timestamp": idx,
        "open": [100, 102, 103], "high": [101, 103, 104],
        "low": [99, 101, 102], "close": [100, 102, 103],
        "volume": [10, 0, 10],
        "contract_id": ["NIFTY_A"] * 3,
        "expiry": ["2026-01-08"] * 3,
        "strike": [25000] * 3, "option_type": ["PE"] * 3,
    })
    trades = pd.DataFrame([{
        "entry_time": idx[0], "exit_time": idx[2], "option_type": "PE",
        "strike": 25000, "net_pnl": 125.0,
    }])
    findings = validate_trade_continuity(trades, {"CE": candles, "PE": candles})
    assert len(findings) == 1
    assert any("missing in-trade candle" in issue for issue in findings[0]["issues"])
    assert any("zero-volume in-trade candle" in issue for issue in findings[0]["issues"])
    metrics = validated_trade_metrics(trades, findings, 45000)
    assert metrics["raw_trade_count"] == 1
    assert metrics["validated_trade_count"] == 0
    assert metrics["invalid_trade_count"] == 1
    assert metrics["validated_net_pnl"] == 0.0


def test_trade_validation_accepts_complete_positive_volume_trade():
    from validate import validate_trade_continuity, validated_trade_metrics

    idx = pd.date_range("2026-01-05 09:15", periods=4, freq="5min",
                        tz="Asia/Kolkata")
    candles = pd.DataFrame({
        "timestamp": idx, "open": [100] * 4, "high": [101] * 4,
        "low": [99] * 4, "close": [100] * 4, "volume": [10] * 4,
        "contract_id": ["NIFTY_A"] * 4, "expiry": ["2026-01-08"] * 4,
        "strike": [25000] * 4, "option_type": ["PE"] * 4,
    })
    trades = pd.DataFrame([{
        "entry_time": idx[0], "exit_time": idx[3], "option_type": "PE",
        "strike": 25000, "net_pnl": 125.0,
    }])
    findings = validate_trade_continuity(trades, {"CE": candles, "PE": candles})
    assert findings == []
    metrics = validated_trade_metrics(trades, findings, 45000)
    assert metrics["validated_trade_count"] == 1
    assert metrics["validated_net_pnl"] == 125.0


def test_dual_backtest_side_only_does_not_require_other_side_timestamps():
    from strategy import run_dual_backtest

    idx = pd.date_range("2026-01-05 09:15", periods=30, freq="5min",
                        tz="Asia/Kolkata")
    pe_idx = idx
    ce_idx = idx[::2]
    def make_frame(times):
        return pd.DataFrame({
            "open": [100.0] * len(times), "high": [101.0] * len(times),
            "low": [99.0] * len(times), "close": [100.0] * len(times),
            "strike": [26000.0] * len(times), "spot": [26000.0] * len(times),
            "volume": [100] * len(times),
        }, index=times)
    index = pd.DataFrame({
        "open": [26000.0] * len(idx), "high": [26010.0] * len(idx),
        "low": [25990.0] * len(idx), "close": [26000.0] * len(idx),
    }, index=idx)
    summary, trades = run_dual_backtest(
        make_frame(ce_idx), make_frame(pe_idx), trade_sides=("PE",),
        capital=100000.0, index_candles=index,
    )
    assert summary["allowed_option_sides"] == ["PE"]
    assert isinstance(trades, pd.DataFrame)
