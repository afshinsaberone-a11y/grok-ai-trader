from __future__ import annotations

import sys

import numpy as np
import pandas as pd
import pytest

from research.optimization import cost_aware_adaptive_regime_switch_v25 as v25
from research.optimization.cost_aware_adaptive_regime_switch_v25 import bt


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
