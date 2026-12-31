from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.optimization import cost_aware_adaptive_regime_switch_v25 as v25
from research.optimization.cost_aware_adaptive_regime_switch_v25 import bt
from research.real_data.manifest import build_manifest
from research.real_data.validator import validate_ohlcv


def _daily_bars(*, touch_both_on_final_bar: bool = False) -> pd.DataFrame:
    index = pd.date_range("2024-03-04 00:00:00", periods=70, freq="5min", tz="UTC", name="Timestamp")
    data = pd.DataFrame(
        {
            "Open": np.full(len(index), 1.0),
            "High": np.full(len(index), 1.0002),
            "Low": np.full(len(index), 0.9998),
            "Close": np.full(len(index), 1.0),
            "ATR": np.full(len(index), 0.001),
            "ADX": np.full(len(index), 10.0),
            "RSI": np.full(len(index), 20.0),
            "EMA20": np.full(len(index), 1.001),
            "EMA50": np.full(len(index), 1.002),
        },
        index=index,
    )
    data["day"] = data.index.date
    if touch_both_on_final_bar:
        data.iloc[-1, data.columns.get_loc("High")] = 1.002
        data.iloc[-1, data.columns.get_loc("Low")] = 0.998
    return data


def _short_daily_bars() -> pd.DataFrame:
    data = _daily_bars()
    data["RSI"] = 80.0
    data["EMA20"] = 0.999
    data["EMA50"] = 0.998
    return data


PARAMS = {
    "lookback": 12,
    "adx_threshold": 18,
    "atr_stop": 1.0,
    "rr": 1.5,
    "rsi_low": 25,
    "rsi_high": 70,
    "mode": "adaptive",
}


def test_long_round_trip_charges_one_spread_and_two_slippage_fills() -> None:
    result = bt(_daily_bars(), PARAMS)

    assert result["entries"] == 1
    assert result["exits"] == 1
    assert result["trades"] == 1
    assert result["entries_equal_exits"] is True
    assert result["assumed_bid_ask_spread_pips"] == 0.5
    assert result["slippage_pips_per_fill"] == 0.2
    assert result["round_trip_cost_pips"] == 0.9
    # Long entry is Ask (+0.5 spread +0.2 slippage); exit is Bid (-0.2 slippage).
    assert result["total_R"] == -0.09


def test_short_round_trip_charges_one_spread_and_two_slippage_fills() -> None:
    result = bt(_short_daily_bars(), PARAMS)

    assert result["entries"] == 1
    assert result["exits"] == 1
    assert result["entries_equal_exits"] is True
    assert result["round_trip_cost_pips"] == 0.9
    # Short entry is Bid (-0.2 slippage); exit is Ask (+0.5 spread +0.2 slippage).
    assert result["total_R"] == -0.09


def test_final_bar_both_long_sl_and_tp_touched_resolves_sl_first() -> None:
    result = bt(_daily_bars(touch_both_on_final_bar=True), PARAMS)

    assert result["entries"] == 1
    assert result["exits"] == 1
    assert result["entries_equal_exits"] is True
    # Long stop is 0.99907; adverse Bid exit slippage moves the fill to 0.99905.
    assert result["total_R"] == -1.02


def test_short_stop_is_triggered_on_synthetic_ask_not_bid() -> None:
    data = _short_daily_bars()
    # Ask high = 1.00094 + 0.00005 = 1.00099, just beyond the 1.00098 stop.
    # Bid high alone remains below the stop, so a Bid-only trigger would miss it.
    data.iloc[61, data.columns.get_loc("High")] = 1.00094
    # Prevent a second independent short signal after the first trade is stopped.
    data.loc[data.index[62:], "RSI"] = 50.0

    result = bt(data, PARAMS)

    assert result["entries"] == 1
    assert result["exits"] == 1
    assert result["entries_equal_exits"] is True
    assert result["total_R"] == -1.02


def test_stop_loss_is_checked_even_when_current_bar_indicator_is_missing() -> None:
    data = _daily_bars()
    data.iloc[61, data.columns.get_loc("Low")] = 0.998
    data.iloc[61, data.columns.get_loc("ADX")] = np.nan
    data.loc[data.index[62:], "RSI"] = 50.0

    result = bt(data, PARAMS)

    assert result["entries"] == 1
    assert result["exits"] == 1
    assert result["entries_equal_exits"] is True
    assert result["total_R"] == -1.02



def test_v25_cli_stops_before_reading_market_data_when_source_contract_is_hold(monkeypatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["v25", "--data", "does-not-exist.csv", "--timeframe", "M5", "--output", "unused.json"],
    )
    observed = {}

    def reject_unverified_source(status_path, *, source, symbol, timeframe):
        observed.update(
            status_path=status_path,
            source=source,
            symbol=symbol,
            timeframe=timeframe,
        )
        raise RuntimeError("REAL_DATA_SOURCE_CONTRACT_HOLD:HistData.com:unresolved")

    monkeypatch.setattr(v25, "require_approved_source_contract", reject_unverified_source)
    with pytest.raises(RuntimeError, match="REAL_DATA_SOURCE_CONTRACT_HOLD"):
        v25.main()

    assert observed["source"] == "HistData.com"
    assert observed["symbol"] == "EURUSD"
    assert observed["timeframe"] == "M1"


def _write_real_m5_dataset(tmp_path: Path):
    bars = _daily_bars()
    raw = pd.DataFrame({
        "timestamp": bars.index,
        "open": bars["Open"].to_numpy(),
        "high": bars["High"].to_numpy(),
        "low": bars["Low"].to_numpy(),
        "close": bars["Close"].to_numpy(),
        "volume": np.ones(len(bars)),
        "spread": np.full(len(bars), np.nan),
    })
    data_path = tmp_path / "EURUSD_M5_fixture.csv"
    manifest_path = tmp_path / "EURUSD_M5_fixture.manifest.json"
    raw.to_csv(data_path, index=False)
    report = validate_ohlcv(raw, symbol="EURUSD", timeframe="M5")
    manifest = build_manifest(
        raw,
        dataset_id="fixture-20240304",
        symbol="EURUSD",
        timeframe="M5",
        source="HistData.com Generic ASCII M1 resampled to M5",
        source_hash="a" * 64,
        quality_status=report.status,
        output_path=manifest_path,
        dataset_path=data_path,
    )
    return data_path, manifest_path, manifest


def test_real_dataset_requires_matching_histdata_manifest(tmp_path: Path) -> None:
    data_path, manifest_path, manifest = _write_real_m5_dataset(tmp_path)

    raw, provenance = v25.verify_real_dataset_manifest(
        data_path, manifest_path, timeframe="M5"
    )

    assert len(raw) == manifest["rows"]
    assert provenance["verified"] is True
    assert provenance["dataset_sha256"] == manifest["data_sha256"]
    assert provenance["source"] == "HistData.com Generic ASCII M1 resampled to M5"


def test_real_dataset_rejects_missing_expected_trading_session_bars(tmp_path: Path) -> None:
    bars = _daily_bars()
    bars = bars.drop(index=bars.index[10]).copy()
    raw = pd.DataFrame({
        "timestamp": bars.index,
        "open": bars["Open"].to_numpy(),
        "high": bars["High"].to_numpy(),
        "low": bars["Low"].to_numpy(),
        "close": bars["Close"].to_numpy(),
        "volume": np.ones(len(bars)),
        "spread": np.full(len(bars), np.nan),
    })
    data_path = tmp_path / "EURUSD_M5_gap.csv"
    manifest_path = tmp_path / "EURUSD_M5_gap.manifest.json"
    raw.to_csv(data_path, index=False)
    # Legacy ingest quality used the default non-strict mode and could label this PASS.
    report = validate_ohlcv(raw, symbol="EURUSD", timeframe="M5")
    assert report.status == "PASS"
    assert report.missing_bars == 1
    build_manifest(
        raw,
        dataset_id="fixture-gap",
        symbol="EURUSD",
        timeframe="M5",
        source="HistData.com Generic ASCII M1 resampled to M5",
        source_hash="b" * 64,
        quality_status=report.status,
        output_path=manifest_path,
        dataset_path=data_path,
    )

    with pytest.raises(RuntimeError, match="REAL_DATA_REQUIRED:dataset_quality_not_pass"):
        v25.verify_real_dataset_manifest(data_path, manifest_path, timeframe="M5")


def test_real_dataset_rejects_tampered_bytes_after_manifest_creation(tmp_path: Path) -> None:
    data_path, manifest_path, _ = _write_real_m5_dataset(tmp_path)
    with data_path.open("ab") as handle:
        handle.write(b"\\n")

    with pytest.raises(RuntimeError, match="REAL_DATA_MANIFEST_DATA_HASH_MISMATCH"):
        v25.verify_real_dataset_manifest(data_path, manifest_path, timeframe="M5")


def test_real_dataset_rejects_manifest_timeframe_mismatch(tmp_path: Path) -> None:
    import json

    data_path, manifest_path, manifest = _write_real_m5_dataset(tmp_path)
    manifest["timeframe"] = "M1"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(RuntimeError, match="REAL_DATA_MANIFEST_TIMEFRAME_MISMATCH"):
        v25.verify_real_dataset_manifest(data_path, manifest_path, timeframe="M5")


def test_real_dataset_rejects_missing_manifest(tmp_path: Path) -> None:
    data_path, manifest_path, _ = _write_real_m5_dataset(tmp_path)
    manifest_path.unlink()

    with pytest.raises(RuntimeError, match="REAL_DATA_MANIFEST_REQUIRED"):
        v25.verify_real_dataset_manifest(data_path, manifest_path, timeframe="M5")
