from __future__ import annotations
import hashlib, json
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
from research.optimization.cost_aware_liquidity_trap_v31 import (
    backtest, build_events, build_pool_levels, catalog, discover, prepare, verify_dataset_manifest,
)

def _bars(n: int = 120) -> pd.DataFrame:
    """Synthetic unit-test fixture only; never accepted as research input."""
    idx=pd.date_range("2024-01-02T00:00:00Z",periods=n,freq="5min")
    close=np.full(n,1.1000)
    return pd.DataFrame({"Open":close.copy(),"High":close+0.0002,"Low":close-0.0002,"Close":close.copy(),"Volume":100.0},index=idx)

def _with_atr(frame):
    d=frame.copy(); d["ATR"]=0.0010; return d

def test_catalog_is_fixed_and_unique():
    items=catalog()
    assert len(items)==384
    assert len({tuple(sorted(x.items())) for x in items})==384

def test_rolling_pool_excludes_current_bar():
    d=_with_atr(_bars()); d.loc[d.index[30],"High"]=1.2500
    upper,lower=build_pool_levels(d,"rolling_24")
    assert np.isnan(upper[23]); assert upper[30]<1.2500
    assert upper[31]==pytest.approx(1.2500); assert lower[30]==pytest.approx(1.0998)

def test_asia_levels_not_available_before_0700_utc():
    d=_with_atr(_bars(240)); upper,lower=build_pool_levels(d,"asia_utc_00_07")
    assert np.isnan(upper[0]); assert np.isnan(upper[83])
    assert upper[84]==pytest.approx(d.loc[d.index[:84],"High"].max())
    assert lower[84]==pytest.approx(d.loc[d.index[:84],"Low"].min())

def test_sweep_reclaim_short_signal_is_created_on_closed_sweep_bar():
    d=_with_atr(_bars()); upper=np.full(len(d),1.1010); lower=np.full(len(d),1.0990)
    d.iloc[50,d.columns.get_loc("Open")]=1.1007; d.iloc[50,d.columns.get_loc("High")]=1.1020
    d.iloc[50,d.columns.get_loc("Low")]=1.1004; d.iloc[50,d.columns.get_loc("Close")]=1.1005
    e=build_events(d,upper,lower,"sweep_reclaim",0.05)
    assert e["signal"][50]==-1; assert e["anchor"][50]==pytest.approx(1.1020); assert e["signal"][51]==0

def test_sweep_reclaim_long_and_ambiguous_two_sided_bar_rejected():
    d=_with_atr(_bars()); upper=np.full(len(d),1.1010); lower=np.full(len(d),1.0990)
    d.iloc[50,d.columns.get_loc("Open")]=1.0993; d.iloc[50,d.columns.get_loc("High")]=1.0996
    d.iloc[50,d.columns.get_loc("Low")]=1.0980; d.iloc[50,d.columns.get_loc("Close")]=1.0995
    e=build_events(d,upper,lower,"sweep_reclaim",0.05); assert e["signal"][50]==1
    d.iloc[51,d.columns.get_loc("Open")]=1.1000; d.iloc[51,d.columns.get_loc("High")]=1.1020
    d.iloc[51,d.columns.get_loc("Low")]=1.0980; d.iloc[51,d.columns.get_loc("Close")]=1.1000
    assert build_events(d,upper,lower,"sweep_reclaim",0.05)["signal"][51]==0

def test_failed_breakout_reclaims_saved_original_level():
    d=_with_atr(_bars()); upper=np.full(len(d),1.1010); lower=np.full(len(d),1.0990)
    d.iloc[50,d.columns.get_loc("Open")]=1.1008; d.iloc[50,d.columns.get_loc("High")]=1.1020
    d.iloc[50,d.columns.get_loc("Close")]=1.1015
    d.iloc[51,d.columns.get_loc("Open")]=1.1014; d.iloc[51,d.columns.get_loc("High")]=1.1016
    d.iloc[51,d.columns.get_loc("Low")]=1.1000; d.iloc[51,d.columns.get_loc("Close")]=1.1005
    e=build_events(d,upper,lower,"failed_breakout",0.05)
    assert e["signal"][50]==0; assert e["signal"][51]==-1; assert e["anchor"][51]==pytest.approx(1.1020)

def test_sweep_mss_waits_for_micro_structure_confirmation():
    d=_with_atr(_bars()); upper=np.full(len(d),1.1010); lower=np.full(len(d),1.0990)
    d.iloc[50,d.columns.get_loc("Open")]=1.0993; d.iloc[50,d.columns.get_loc("High")]=1.0997
    d.iloc[50,d.columns.get_loc("Low")]=1.0980; d.iloc[50,d.columns.get_loc("Close")]=1.0995
    d.iloc[51,d.columns.get_loc("Open")]=1.0995; d.iloc[51,d.columns.get_loc("High")]=1.1018
    d.iloc[51,d.columns.get_loc("Low")]=1.0994; d.iloc[51,d.columns.get_loc("Close")]=1.1015
    e=build_events(d,upper,lower,"sweep_mss",0.05)
    assert e["signal"][50]==0; assert e["signal"][51]==1; assert e["anchor"][51]==pytest.approx(1.0980)

def test_breakout_continuation_requires_impulse_close_outside_pool():
    d=_with_atr(_bars()); upper=np.full(len(d),1.1010); lower=np.full(len(d),1.0990)
    d.iloc[50,d.columns.get_loc("Open")]=1.1011; d.iloc[50,d.columns.get_loc("High")]=1.1022
    d.iloc[50,d.columns.get_loc("Low")]=1.1010; d.iloc[50,d.columns.get_loc("Close")]=1.1021
    e=build_events(d,upper,lower,"breakout_continuation",0.05)
    assert e["signal"][50]==1; assert e["anchor"][50]==pytest.approx(1.1010)

def test_sweep_reclaim_accepts_one_available_pool_side():
    d=_with_atr(_bars()); upper=np.full(len(d),1.1010); lower=np.full(len(d),np.nan)
    d.iloc[50,d.columns.get_loc("Open")]=1.1007; d.iloc[50,d.columns.get_loc("High")]=1.1020
    d.iloc[50,d.columns.get_loc("Low")]=1.1004; d.iloc[50,d.columns.get_loc("Close")]=1.1005
    assert build_events(d,upper,lower,"sweep_reclaim",0.05)["signal"][50]==-1

def test_backtest_costs_and_entry_exit_equivalence():
    d=_with_atr(_bars())
    d.iloc[21,d.columns.get_loc("Open")]=1.1002; d.iloc[21,d.columns.get_loc("High")]=1.1010
    d.iloc[21,d.columns.get_loc("Low")]=1.0998; d.iloc[21,d.columns.get_loc("Close")]=1.1008
    e={"signal":np.zeros(len(d),dtype=np.int8),"anchor":np.full(len(d),np.nan),
       "level":np.full(len(d),np.nan),"depth_atr":np.full(len(d),np.nan)}
    e["signal"][20],e["anchor"][20]=1,1.0990
    result=backtest(d,e,{"stop_buffer_atr":0.1,"rr":1.5,"max_hold_bars":4},
                    spread_pips=0.5,slippage_pips=0.2,start=d.index[0],
                    end=d.index[-1]+pd.Timedelta(minutes=5))
    assert result["trades"]==1 and result["trades"]==result["entries"]==result["exits"]
    assert result["open_position"] is False
    assert result["round_trip_cost_pips"]==pytest.approx(0.9)
    assert result["assumed_bid_ask_spread_pips"]==pytest.approx(0.5)
    assert result["slippage_pips_per_fill"]==pytest.approx(0.2)
    assert result["execution_model"]=="bid_ohlc_assumed_spread_once_adverse_slippage_each_fill_short_triggers_on_ask_stop_first"

def test_manifest_binds_file_bytes_and_rejects_tampering(tmp_path: Path):
    path=tmp_path/"m5.csv"; idx=pd.date_range("2025-01-01",periods=2,freq="5min",tz="UTC")
    frame=pd.DataFrame({"timestamp":idx.astype(str),"open":[1.1,1.1],"high":[1.2,1.2],
      "low":[1.0,1.0],"close":[1.1,1.1],"volume":[10,11],"spread":[np.nan,np.nan]})
    frame.to_csv(path,index=False); manifest_path=tmp_path/"m5.manifest.json"
    m={"symbol":"EURUSD","timeframe":"M5","source":"HistData.com Generic ASCII M1 resampled to M5",
       "quality_status":"PASS","rows":2,"start":idx.min().isoformat(),"end":idx.max().isoformat(),
       "data_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"source_hash":"a"*64}
    manifest_path.write_text(json.dumps(m),encoding="utf-8")
    provenance=verify_dataset_manifest(path,manifest_path)
    assert provenance["status"]=="VERIFIED"
    assert provenance["price_basis"]=="BID"
    assert provenance["spread_available_in_bars"] is False
    path.write_text(path.read_text(encoding="utf-8")+"\\n",encoding="utf-8")
    with pytest.raises(RuntimeError,match="LIQUIDITY_TRAP_DATA_HASH_MISMATCH"):
        verify_dataset_manifest(path,manifest_path)

def test_prepare_rejects_2026_oos_data():
    raw=pd.DataFrame({"timestamp":["2026-01-01T00:00:00Z"],"open":[1.1],"high":[1.2],
                      "low":[1.0],"close":[1.1],"volume":[1.0]})
    with pytest.raises(ValueError,match="2026_OOS_DATA_MUST_REMAIN_HELD_OUT"):
        prepare(raw)


def test_prior_ny_session_uses_1700_new_york_boundary():
    idx = pd.to_datetime([
        "2024-01-02T21:55:00Z",  # 16:55 New York: previous session
        "2024-01-02T22:00:00Z",  # 17:00 New York: new session begins
        "2024-01-02T22:05:00Z",
    ], utc=True)
    d = pd.DataFrame({
        "Open": [1.1000, 1.1100, 1.1110],
        "High": [1.1010, 1.1120, 1.1130],
        "Low": [1.0990, 1.0880, 1.0870],
        "Close": [1.1000, 1.1110, 1.1120],
        "Volume": [1.0, 1.0, 1.0],
    }, index=idx)
    upper, lower = build_pool_levels(d, "prior_ny_session")
    assert np.isnan(upper[0]) and np.isnan(lower[0])
    assert upper[1] == pytest.approx(1.1010)
    assert lower[1] == pytest.approx(1.0990)
    assert upper[2] == pytest.approx(1.1010)


def test_equal_swing_pool_waits_for_confirmed_pivot_cluster():
    d = _with_atr(_bars(120))
    d.loc[d.index[10], "High"] = 1.1010
    d.loc[d.index[20], "High"] = 1.1011
    upper, _lower = build_pool_levels(d, "equal_swing_96")
    assert np.isnan(upper[95])
    assert upper[96] == pytest.approx(1.10105)


def test_round_50pip_pool_uses_strictly_adjacent_grid_levels():
    d = _with_atr(_bars(4))
    d.iloc[0, d.columns.get_loc("Close")] = 1.1031
    upper, lower = build_pool_levels(d, "round_50pip")
    assert np.isnan(upper[0]) and np.isnan(lower[0])
    assert upper[1] == pytest.approx(1.1050)
    assert lower[1] == pytest.approx(1.1000)


def test_discover_distinguishes_pre_oos_shortlisting_from_final_selection(monkeypatch):
    def passing_backtest(_data, _events, _params, **_kwargs):
        return {
            "trades": 100, "entries": 100, "exits": 100,
            "open_position": False, "profit_factor": 1.5,
            "expectancy_R": 0.1, "total_R": 10.0, "max_dd_pct": 5.0,
        }

    monkeypatch.setattr(
        "research.optimization.cost_aware_liquidity_trap_v31.backtest",
        passing_backtest,
    )
    result = discover(_with_atr(_bars()))
    assert result["pre_oos_shortlisting_performed"] is True
    assert result["final_champion_selected"] is False
    assert result["promotion_performed"] is False
    assert result["selection_performed"] is False
    assert result["pre_oos_qualified_count"] == 384
    assert result["pre_oos_shortlist_count"] == 50
    assert result["validation_qualified_count"] == 50
    assert len(result["family_summary"]) == 4
    assert {x["setup_family"] for x in result["family_summary"]} == {
        "sweep_reclaim", "sweep_mss", "failed_breakout", "breakout_continuation"
    }
    assert all(x["candidate_combinations"] == 96 for x in result["family_summary"])
    assert sum(x["pre_oos_qualified_count"] for x in result["family_summary"]) == 384
    assert sum(x["validation_evaluated_count"] for x in result["family_summary"]) == 50
    assert sum(x["validation_qualified_count"] for x in result["family_summary"]) == 50



def test_short_stop_triggers_on_ask_even_when_bid_high_stays_below_stop():
    d=_with_atr(_bars())
    d.iloc[21,d.columns.get_loc("Open")]=1.1000
    d.iloc[21,d.columns.get_loc("High")]=1.10030
    d.iloc[21,d.columns.get_loc("Low")]=1.09980
    d.iloc[21,d.columns.get_loc("Close")]=1.1000
    e={"signal":np.zeros(len(d),dtype=np.int8),"anchor":np.full(len(d),np.nan),
       "level":np.full(len(d),np.nan),"depth_atr":np.full(len(d),np.nan)}
    e["signal"][20],e["anchor"][20]=-1,1.09998
    result=backtest(
        d,e,{"stop_buffer_atr":0.3,"rr":1.5,"max_hold_bars":1},
        spread_pips=0.5,slippage_pips=0.2,start=d.index[0],
        end=d.index[-1]+pd.Timedelta(minutes=5))
    # Bid high 1.10030 is below the 1.10033 stop, but Ask high is 1.10035.
    # The short stop is based on the BID extreme translated to Ask (+spread),
    # and fills at 1.10033 + 0.2 pip adverse slippage.
    assert result["trades"]==1
    assert result["total_R"]==pytest.approx(-1.057,abs=0.001)
    assert result["round_trip_cost_pips"]==pytest.approx(0.9)




@pytest.mark.parametrize(("confirm_offset", "expected"), [(6, 1), (7, 0)])
def test_sweep_mss_confirmation_is_limited_to_six_following_closed_bars(confirm_offset, expected):
    d=_with_atr(_bars())
    upper=np.full(len(d),1.1010); lower=np.full(len(d),1.0990)
    # Arm a lower-side sweep at bar 50.
    d.iloc[50,d.columns.get_loc("Open")]=1.0993
    d.iloc[50,d.columns.get_loc("High")]=1.0997
    d.iloc[50,d.columns.get_loc("Low")]=1.0980
    d.iloc[50,d.columns.get_loc("Close")]=1.0995
    # The reversal structure break is deliberately delayed to the test boundary.
    d.iloc[50+confirm_offset,d.columns.get_loc("Open")]=1.1005
    d.iloc[50+confirm_offset,d.columns.get_loc("High")]=1.1017
    d.iloc[50+confirm_offset,d.columns.get_loc("Low")]=1.1004
    d.iloc[50+confirm_offset,d.columns.get_loc("Close")]=1.1015
    events=build_events(d,upper,lower,"sweep_mss",0.05)
    assert events["signal"][50+confirm_offset] == expected


@pytest.mark.parametrize(("confirm_offset", "expected"), [(6, -1), (7, 0)])
def test_failed_breakout_confirmation_is_limited_to_six_following_closed_bars(confirm_offset, expected):
    d=_with_atr(_bars())
    upper=np.full(len(d),1.1010); lower=np.full(len(d),1.0990)
    # Arm an upside breakout that may later fail.
    d.iloc[50,d.columns.get_loc("Open")]=1.1011
    d.iloc[50,d.columns.get_loc("High")]=1.1022
    d.iloc[50,d.columns.get_loc("Low")]=1.1010
    d.iloc[50,d.columns.get_loc("Close")]=1.1015
    # Keep price outside the original level until the boundary bar.
    for i in range(51, 50+confirm_offset):
        d.iloc[i,d.columns.get_loc("Open")]=1.1011
        d.iloc[i,d.columns.get_loc("High")]=1.1014
        d.iloc[i,d.columns.get_loc("Low")]=1.1010
        d.iloc[i,d.columns.get_loc("Close")]=1.1012
    i=50+confirm_offset
    d.iloc[i,d.columns.get_loc("Open")]=1.1010
    d.iloc[i,d.columns.get_loc("High")]=1.1012
    d.iloc[i,d.columns.get_loc("Low")]=1.1000
    d.iloc[i,d.columns.get_loc("Close")]=1.1005
    events=build_events(d,upper,lower,"failed_breakout",0.05)
    assert events["signal"][i] == expected
