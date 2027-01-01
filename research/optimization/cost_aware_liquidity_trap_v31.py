"""ForexAI v31: multi-family liquidity sweep / failed-breakout research.
Research-only EURUSD M5. Levels are price-action proxies, not observed dealer stops.
2022-2024 discovery, 2025 validation, 2026+ held out. Real HistData manifest/hash required.
"""
from __future__ import annotations
import argparse, hashlib, json
from pathlib import Path
from typing import Any
import numpy as np
import pandas as pd

PIP_SIZE = 0.0001
RISK_FRACTION = 0.005
PRE_OOS_YEARS = (2022, 2023, 2024)
MIN_TRADES_EACH_YEAR = 100
MIN_PF_EACH_YEAR = 1.05
MIN_EXPECTANCY_R = 0.0
PRE_OOS_MAX_DD_PCT = 35.0
VALIDATION_MIN_PF = 1.10
VALIDATION_MIN_TRADES = 100
VALIDATION_MAX_DD_PCT = 35.0
STRESS_MIN_PF = 1.0
STRESS_MAX_DD_PCT = 40.0
MAX_FINALISTS = 50
TOP_DIAGNOSTICS = 20
OOS_START = pd.Timestamp("2026-01-01", tz="UTC")
POOL_FAMILIES = ("rolling_24", "rolling_48", "prior_ny_session", "asia_utc_00_07", "equal_swing_96", "round_50pip")
SETUP_FAMILIES = ("sweep_reclaim", "sweep_mss", "failed_breakout", "breakout_continuation")


def catalog() -> list[dict[str, Any]]:
    return [
        {"pool": pool, "setup": setup, "penetration_atr": pen,
         "stop_buffer_atr": buf, "rr": rr, "max_hold_bars": hold}
        for pool in POOL_FAMILIES for setup in SETUP_FAMILIES
        for pen in (0.05, 0.15) for buf in (0.10, 0.25)
        for rr in (1.5, 2.0) for hold in (24, 48)
    ]


def prepare(raw: pd.DataFrame) -> pd.DataFrame:
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = sorted(required.difference(raw.columns))
    if missing:
        raise ValueError(f"LIQUIDITY_TRAP_DATA_COLUMNS_MISSING:{missing}")
    d = raw.copy()
    d["timestamp"] = pd.to_datetime(d["timestamp"], utc=True, errors="raise")
    if d["timestamp"].duplicated().any():
        raise ValueError("LIQUIDITY_TRAP_DUPLICATE_TIMESTAMPS")
    if not d["timestamp"].is_monotonic_increasing:
        raise ValueError("LIQUIDITY_TRAP_TIMESTAMPS_NOT_SORTED")
    if d.empty or d["timestamp"].max() >= OOS_START:
        raise ValueError("LIQUIDITY_TRAP_2026_OOS_DATA_MUST_REMAIN_HELD_OUT")
    for col in ("open", "high", "low", "close", "volume"):
        d[col] = pd.to_numeric(d[col], errors="raise")
        if not np.isfinite(d[col].to_numpy(float)).all():
            raise ValueError(f"LIQUIDITY_TRAP_NONFINITE_COLUMN:{col}")
    if (d["high"] < d[["open", "low", "close"]].max(axis=1)).any():
        raise ValueError("LIQUIDITY_TRAP_INVALID_HIGH")
    if (d["low"] > d[["open", "high", "close"]].min(axis=1)).any():
        raise ValueError("LIQUIDITY_TRAP_INVALID_LOW")
    d = d.rename(columns={"timestamp":"Timestamp","open":"Open","high":"High","low":"Low","close":"Close","volume":"Volume"}).set_index("Timestamp")
    pc = d["Close"].shift(1)
    tr = pd.concat([d["High"]-d["Low"], (d["High"]-pc).abs(), (d["Low"]-pc).abs()], axis=1).max(axis=1)
    d["ATR"] = tr.rolling(14, min_periods=14).mean()
    return d


def verify_dataset_manifest(data_path: Path, manifest_path: Path) -> dict[str, Any]:
    if not data_path.is_file() or not manifest_path.is_file():
        raise RuntimeError("LIQUIDITY_TRAP_REAL_DATA_AND_MANIFEST_REQUIRED")
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    if m.get("symbol") != "EURUSD" or m.get("timeframe") != "M5":
        raise RuntimeError("LIQUIDITY_TRAP_MANIFEST_SCOPE_MISMATCH")
    if m.get("quality_status") != "PASS":
        raise RuntimeError("LIQUIDITY_TRAP_MANIFEST_NOT_PASS")
    if not str(m.get("source", "")).startswith("HistData.com"):
        raise RuntimeError("LIQUIDITY_TRAP_SOURCE_NOT_APPROVED_HISTDATA")
    digest = hashlib.sha256(data_path.read_bytes()).hexdigest()
    if m.get("data_sha256") != digest:
        raise RuntimeError("LIQUIDITY_TRAP_DATA_HASH_MISMATCH")
    ts = pd.to_datetime(pd.read_csv(data_path, usecols=["timestamp"])["timestamp"], utc=True, errors="raise")
    if len(ts) != int(m.get("rows", -1)):
        raise RuntimeError("LIQUIDITY_TRAP_MANIFEST_ROW_COUNT_MISMATCH")
    if ts.min().isoformat() != m.get("start") or ts.max().isoformat() != m.get("end"):
        raise RuntimeError("LIQUIDITY_TRAP_MANIFEST_TIME_RANGE_MISMATCH")
    if ts.max() >= OOS_START:
        raise RuntimeError("LIQUIDITY_TRAP_2026_OOS_MUST_NOT_BE_LOADED")
    source_hash = str(m.get("source_hash", ""))
    if len(source_hash) != 64 or any(c not in "0123456789abcdef" for c in source_hash.lower()):
        raise RuntimeError("LIQUIDITY_TRAP_SOURCE_HASH_INVALID")
    return {"status":"VERIFIED","symbol":"EURUSD","timeframe":"M5","source":m["source"],
            "rows":int(len(ts)),"start":ts.min().isoformat(),"end":ts.max().isoformat(),
            "data_sha256":digest,"manifest_sha256":hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "source_hash":source_hash.lower(),"price_basis":"BID","spread_available_in_bars":False,
            "synthetic_data":False,"oos_2026_loaded":False}


def _equal_cluster_level(pivots: np.ndarray, tolerance: float) -> float:
    """Find a cluster around the latest confirmed pivot in O(lookback).

    The most recent pivot is the active reference. At least one earlier pivot
    must sit within the fixed price tolerance; this avoids an all-pairs matrix
    for every bar in a multi-year M5 dataset.
    """
    v = pivots[np.isfinite(pivots)]
    if v.size < 2:
        return np.nan
    reference = float(v[-1])
    cluster = v[np.abs(v - reference) <= tolerance]
    return float(np.median(cluster)) if cluster.size >= 2 else np.nan


def _equal_swing_levels(high: np.ndarray, low: np.ndarray, lookback: int = 96) -> tuple[np.ndarray,np.ndarray]:
    n=len(high); ph=np.full(n,np.nan); pl=np.full(n,np.nan)
    for j in range(2,n-2):
        if high[j] > np.max(high[j-2:j]) and high[j] >= np.max(high[j+1:j+3]): ph[j]=high[j]
        if low[j] < np.min(low[j-2:j]) and low[j] <= np.min(low[j+1:j+3]): pl[j]=low[j]
    # Two right bars must close before a pivot becomes usable.
    ah=np.full(n,np.nan); al=np.full(n,np.nan)
    if n>3: ah[3:],al[3:]=ph[:-3],pl[:-3]
    upper=np.full(n,np.nan); lower=np.full(n,np.nan)
    for i in range(lookback,n):
        left=max(0,i-lookback)
        upper[i]=_equal_cluster_level(ah[left:i],2.0*PIP_SIZE)
        lower[i]=_equal_cluster_level(al[left:i],2.0*PIP_SIZE)
    return upper,lower


def build_pool_levels(d: pd.DataFrame, pool: str) -> tuple[np.ndarray,np.ndarray]:
    high,low,idx=d["High"],d["Low"],d.index
    if pool.startswith("rolling_"):
        w=int(pool.split("_")[1])
        return (high.shift(1).rolling(w,min_periods=w).max().to_numpy(float),
                low.shift(1).rolling(w,min_periods=w).min().to_numpy(float))
    if pool=="prior_ny_session":
        ny=idx.tz_convert("America/New_York")
        day=pd.Series((ny+pd.Timedelta(hours=7)).date,index=idx)
        table=pd.DataFrame({"day":day.to_numpy(),"high":high.to_numpy(),"low":low.to_numpy()})
        daily=table.groupby("day",sort=True).agg(high=("high","max"),low=("low","min")).shift(1)
        return day.map(daily["high"]).to_numpy(float),day.map(daily["low"]).to_numpy(float)
    if pool=="asia_utc_00_07":
        day=pd.Series(idx.floor("D"),index=idx); asia=np.asarray(idx.hour<7)
        table=pd.DataFrame({"day":day.to_numpy(),"high":np.where(asia,high.to_numpy(),np.nan),
                            "low":np.where(asia,low.to_numpy(),np.nan)})
        daily=table.groupby("day",sort=True).agg(high=("high","max"),low=("low","min"))
        upper=day.map(daily["high"]).to_numpy(float); lower=day.map(daily["low"]).to_numpy(float)
        eligible=np.asarray(idx.hour>=7); upper[~eligible]=np.nan; lower[~eligible]=np.nan
        return upper,lower
    if pool=="equal_swing_96":
        return _equal_swing_levels(high.to_numpy(float),low.to_numpy(float),96)
    if pool=="round_50pip":
        prev=d["Close"].shift(1).to_numpy(float)
        upper=(np.floor(prev/0.0050)+1.0)*0.0050
        lower=(np.ceil(prev/0.0050)-1.0)*0.0050
        upper[~np.isfinite(prev)]=np.nan; lower[~np.isfinite(prev)]=np.nan
        return upper,lower
    raise ValueError(f"LIQUIDITY_TRAP_POOL_UNSUPPORTED:{pool}")


def build_events(d: pd.DataFrame, upper: np.ndarray, lower: np.ndarray, setup: str, penetration_atr: float) -> dict[str,np.ndarray]:
    n=len(d); o,h,l,c=(d[x].to_numpy(float) for x in ("Open","High","Low","Close"))
    atr=d["ATR"].to_numpy(float); rng=np.maximum(h-l,1e-12)
    uw=(h-np.maximum(o,c))/rng; lw=(np.minimum(o,c)-l)/rng
    micro_h=pd.Series(h).shift(1).rolling(3,min_periods=3).max().to_numpy(float)
    micro_l=pd.Series(l).shift(1).rolling(3,min_periods=3).min().to_numpy(float)
    signal=np.zeros(n,dtype=np.int8); anchor=np.full(n,np.nan); level=np.full(n,np.nan); depth=np.full(n,np.nan)
    pside,plevel,pextreme=0,np.nan,np.nan; pstart=-1; pdepth=0.0
    for i in range(1,n-1):
        a=atr[i]
        if not np.isfinite(a) or a<=0:
            if pside and i-pstart>6: pside=0
            continue
        up_ok,dn_ok=np.isfinite(upper[i]),np.isfinite(lower[i])
        ud=h[i]-upper[i] if up_ok else np.nan
        dd=lower[i]-l[i] if dn_ok else np.nan
        us=bool(up_ok and ud>=penetration_atr*a and c[i]<upper[i]-0.02*a and uw[i]>=0.35)
        ds=bool(dn_ok and dd>=penetration_atr*a and c[i]>lower[i]+0.02*a and lw[i]>=0.35)
        if setup=="sweep_reclaim":
            if us and not ds: signal[i],anchor[i],level[i],depth[i]=-1,h[i],upper[i],ud/a
            elif ds and not us: signal[i],anchor[i],level[i],depth[i]=1,l[i],lower[i],dd/a
            continue
        if setup=="sweep_mss":
            if pside:
                # The event bar is pstart; only the next six closed bars may confirm it.
                if i-pstart>6:
                    pside=0
                else:
                    if pside>0:
                        pextreme=min(pextreme,l[i]); confirmed=np.isfinite(micro_h[i]) and c[i]>micro_h[i]
                    else:
                        pextreme=max(pextreme,h[i]); confirmed=np.isfinite(micro_l[i]) and c[i]<micro_l[i]
                    if confirmed:
                        signal[i],anchor[i],level[i],depth[i]=pside,pextreme,plevel,pdepth; pside=0
            if not pside:
                if ds and not us: pside,plevel,pextreme=1,lower[i],l[i]; pstart,pdepth=i,dd/a
                elif us and not ds: pside,plevel,pextreme=-1,upper[i],h[i]; pstart,pdepth=i,ud/a
            continue
        if setup=="failed_breakout":
            if pside:
                # A breakout can fail only during the next six closed bars.
                if i-pstart>6:
                    pside=0
                else:
                    if pside<0:
                        pextreme=max(pextreme,h[i]); failed=c[i]<plevel-0.02*a
                    else:
                        pextreme=min(pextreme,l[i]); failed=c[i]>plevel+0.02*a
                    if failed:
                        signal[i],anchor[i],level[i],depth[i]=pside,pextreme,plevel,pdepth; pside=0
            if not pside:
                ub=up_ok and c[i]>upper[i]+penetration_atr*a
                db=dn_ok and c[i]<lower[i]-penetration_atr*a
                if ub and not db: pside,plevel,pextreme=-1,upper[i],h[i]; pstart,pdepth=i,(c[i]-upper[i])/a
                elif db and not ub: pside,plevel,pextreme=1,lower[i],l[i]; pstart,pdepth=i,(lower[i]-c[i])/a
            continue
        if setup=="breakout_continuation":
            body=abs(c[i]-o[i])/rng[i]; loc=(c[i]-l[i])/rng[i]
            impulse=rng[i]>=0.90*a and body>=0.55
            ub=up_ok and c[i]>upper[i]+penetration_atr*a and impulse and c[i]>o[i] and loc>=0.70
            db=dn_ok and c[i]<lower[i]-penetration_atr*a and impulse and c[i]<o[i] and loc<=0.30
            if ub and not db: signal[i],anchor[i],level[i],depth[i]=1,upper[i],upper[i],(c[i]-upper[i])/a
            elif db and not ub: signal[i],anchor[i],level[i],depth[i]=-1,lower[i],lower[i],(lower[i]-c[i])/a
            continue
        raise ValueError(f"LIQUIDITY_TRAP_SETUP_UNSUPPORTED:{setup}")
    return {"signal":signal,"anchor":anchor,"level":level,"depth_atr":depth}


def metrics(rs: list[float], holds: list[int], spread: float, slippage: float) -> dict[str,Any]:
    n=len(rs); gp=float(sum(x for x in rs if x>0)); gl=float(abs(sum(x for x in rs if x<=0)))
    pf=gp/gl if gl else ("inf" if gp>0 else 0.0)
    equity=peak=10000.0; maxdd=0.0
    for r in rs:
        equity*=1.0+RISK_FRACTION*r; peak=max(peak,equity); maxdd=max(maxdd,(peak-equity)/peak)
    return {"trades":n,"entries":n,"exits":n,"entries_equal_exits":True,"open_position":False,
            "win_rate_pct":round(100.0*sum(x>0 for x in rs)/n,2) if n else 0.0,
            "total_R":round(float(sum(rs)),3),"expectancy_R":round(float(sum(rs))/n,5) if n else 0.0,
            "profit_factor":round(float(pf),4) if pf!="inf" else "inf",
            "max_dd_pct":round(100.0*maxdd,3),"final_equity":round(equity,2),
            "avg_hold_bars":round(float(np.mean(holds)),2) if holds else 0.0,
            "assumed_bid_ask_spread_pips":float(spread),"slippage_pips_per_fill":float(slippage),
            "round_trip_cost_pips":round(spread+2.0*slippage,4),
            "execution_model":"bid_ohlc_assumed_spread_once_adverse_slippage_each_fill_short_triggers_on_ask_stop_first"}


def backtest(d: pd.DataFrame, events: dict[str,np.ndarray], params: dict[str,Any], *,
             spread_pips: float, slippage_pips: float, start: pd.Timestamp, end: pd.Timestamp) -> dict[str,Any]:
    """Backtest HistData BID OHLC with one full spread and adverse slippage per fill.

    Long entries execute on Ask (Bid open + spread); short entries execute on Bid.
    Long exits execute on Bid; short exits execute on Ask (Bid quote + spread).
    Short stop/target triggers are checked against the synthetic Ask OHLC. Because
    HistData M1 bars contain Bid only, spread is a fixed explicit assumption.
    """
    if min(spread_pips,slippage_pips)<0: raise ValueError("LIQUIDITY_TRAP_COSTS_CANNOT_BE_NEGATIVE")
    idx=d.index; si=int(idx.searchsorted(start)); ei=int(idx.searchsorted(end))
    if ei<=si: return metrics([],[],spread_pips,slippage_pips)
    sig,anchors=events["signal"],events["anchor"]; atr=d["ATR"].to_numpy(float)
    o,h,l,c=(d[x].to_numpy(float) for x in ("Open","High","Low","Close"))
    event_idx=np.flatnonzero(sig[si:ei])+si
    spread=spread_pips*PIP_SIZE
    slippage=slippage_pips*PIP_SIZE
    rs=[]; holds=[]; last_exit=si-1
    for i in event_idx:
        if i<last_exit or i+1>=ei: continue
        side,a,anc=int(sig[i]),float(atr[i]),float(anchors[i])
        if side not in (-1,1) or not np.isfinite(a) or a<=0 or not np.isfinite(anc): continue
        entry_i=i+1
        bid_entry=float(o[entry_i])
        entry=(bid_entry+spread+slippage) if side>0 else (bid_entry-slippage)
        stop=anc-side*float(params["stop_buffer_atr"])*a+(spread if side<0 else 0.0)
        if (side>0 and stop>=entry) or (side<0 and stop<=entry): continue
        risk=abs(entry-stop)
        if risk<0.25*a or risk>2.75*a: continue
        target=entry+side*float(params["rr"])*risk
        last_i=min(entry_i+int(params["max_hold_bars"])-1,ei-1); ex=None; exit_i=last_i
        for k in range(entry_i,last_i+1):
            # Stops are evaluated before targets when both are touched in one bar.
            # Gap-through stops fill at the worse opening quote; slippage is adverse.
            if side>0:
                # Long position: entry is Ask, exit triggers/fills on Bid.
                if o[k]<=stop: ex,exit_i=float(o[k])-slippage,k; break
                if l[k]<=stop: ex,exit_i=stop-slippage,k; break
                if o[k]>=target or h[k]>=target: ex,exit_i=target-slippage,k; break
            else:
                # Short position: entry is Bid, exit triggers/fills on Ask.
                ask_open=float(o[k])+spread
                ask_high=float(h[k])+spread
                ask_low=float(l[k])+spread
                if ask_open>=stop: ex,exit_i=ask_open+slippage,k; break
                if ask_high>=stop: ex,exit_i=stop+slippage,k; break
                if ask_open<=target or ask_low<=target: ex,exit_i=target+slippage,k; break
        if ex is None:
            # Time exit is a market exit: Bid for longs, Ask for shorts.
            ex=(float(c[last_i])-slippage) if side>0 else (float(c[last_i])+spread+slippage)
            exit_i=last_i
        r=side*(ex-entry)/risk
        if not np.isfinite(r): continue
        rs.append(float(r)); holds.append(max(1,exit_i-entry_i+1)); last_exit=exit_i
    return metrics(rs,holds,spread_pips,slippage_pips)


def _pf(m: dict[str,Any]) -> float:
    return 3.0 if m.get("profit_factor")=="inf" else float(m.get("profit_factor",0.0))


def _positive(m: dict[str,Any]) -> bool:
    return float(m.get("expectancy_R",0.0))>MIN_EXPECTANCY_R and float(m.get("total_R",0.0))>0.0


def pre_oos_reasons(base: list[dict[str,Any]], stress: list[dict[str,Any]]) -> list[str]:
    reasons=[]; b={int(x["year"]):x["metrics"] for x in base}; s={int(x["year"]):x["metrics"] for x in stress}
    if set(b)!=set(PRE_OOS_YEARS) or set(s)!=set(PRE_OOS_YEARS): return ["pre_oos_year_coverage_incomplete"]
    for year in PRE_OOS_YEARS:
        for label,m,mintr,minpf,maxdd in (
            ("base",b[year],MIN_TRADES_EACH_YEAR,MIN_PF_EACH_YEAR,PRE_OOS_MAX_DD_PCT),
            ("stress",s[year],MIN_TRADES_EACH_YEAR,STRESS_MIN_PF,STRESS_MAX_DD_PCT)):
            if int(m["trades"])<mintr: reasons.append(f"{label}_trades<{mintr}:{year}")
            if _pf(m)<minpf: reasons.append(f"{label}_pf<{minpf}:{year}")
            if not _positive(m): reasons.append(f"{label}_expectancy_or_total_R_nonpositive:{year}")
            if float(m["max_dd_pct"])>maxdd: reasons.append(f"{label}_dd>{maxdd}:{year}")
    return reasons


def score_discovery(base: list[dict[str,Any]]) -> float:
    ms=[x["metrics"] for x in base]
    if len(ms)!=3: return -999.0
    pfs=[_pf(m) for m in ms]; ex=[float(m["expectancy_R"]) for m in ms]
    total=sum(float(m["total_R"]) for m in ms); dd=max(float(m["max_dd_pct"]) for m in ms)
    return round(float(1.5*min(pfs)+0.75*np.mean(pfs)+2*np.tanh(total/100.0)+np.tanh(float(np.mean(ex))*10.0)-1.5*dd/100.0),6)


def _validation_reasons(base: dict[str,Any], stress: dict[str,Any]) -> list[str]:
    reasons=[]
    for label,m,minpf,mintr,maxdd in (
        ("base",base,VALIDATION_MIN_PF,VALIDATION_MIN_TRADES,VALIDATION_MAX_DD_PCT),
        ("stress",stress,STRESS_MIN_PF,VALIDATION_MIN_TRADES,STRESS_MAX_DD_PCT)):
        if int(m["trades"])<mintr: reasons.append(f"validation_{label}_trades<{mintr}")
        if _pf(m)<minpf: reasons.append(f"validation_{label}_pf<{minpf}")
        if not _positive(m): reasons.append(f"validation_{label}_expectancy_or_total_R_nonpositive")
        if float(m["max_dd_pct"])>maxdd: reasons.append(f"validation_{label}_dd>{maxdd}")
    return reasons


def discover(d: pd.DataFrame, *, spread_pips: float=0.5, slippage_pips: float=0.2,
             stress_spread_pips: float=0.8, stress_slippage_pips: float=0.4) -> dict[str,Any]:
    if min(spread_pips,slippage_pips,stress_spread_pips,stress_slippage_pips)<0:
        raise ValueError("LIQUIDITY_TRAP_COSTS_CANNOT_BE_NEGATIVE")
    bounds={y:(pd.Timestamp(f"{y}-01-01",tz="UTC"),pd.Timestamp(f"{y+1}-01-01",tz="UTC")) for y in (*PRE_OOS_YEARS,2025)}
    pools={p:build_pool_levels(d,p) for p in POOL_FAMILIES}; cache={}; results=[]
    for cid,p in enumerate(catalog(),1):
        key=(p["pool"],p["setup"],float(p["penetration_atr"]))
        if key not in cache: cache[key]=build_events(d,*pools[p["pool"]],p["setup"],p["penetration_atr"])
        e=cache[key]; base=[]; stress=[]
        for year in PRE_OOS_YEARS:
            start,end=bounds[year]
            base.append({"year":year,"metrics":backtest(d,e,p,spread_pips=spread_pips,slippage_pips=slippage_pips,start=start,end=end)})
            stress.append({"year":year,"metrics":backtest(d,e,p,spread_pips=stress_spread_pips,slippage_pips=stress_slippage_pips,start=start,end=end)})
        reasons=pre_oos_reasons(base,stress)
        results.append({"candidate":cid,"params":p,"discovery_score":score_discovery(base),
                        "pre_oos":base,"pre_oos_stress":stress,"pre_oos_pass":not reasons,"rejection_reasons":reasons})
    results.sort(key=lambda x:(-x["discovery_score"],x["candidate"]))
    qualified=[x for x in results if x["pre_oos_pass"]]
    finalists=qualified[:MAX_FINALISTS]; validated=[]
    start,end=bounds[2025]
    for item in finalists:
        p=item["params"]; e=cache[(p["pool"],p["setup"],float(p["penetration_atr"]))]
        base=backtest(d,e,p,spread_pips=spread_pips,slippage_pips=slippage_pips,start=start,end=end)
        stress=backtest(d,e,p,spread_pips=stress_spread_pips,slippage_pips=stress_slippage_pips,start=start,end=end)
        reasons=_validation_reasons(base,stress)
        validated.append({**item,"validation_2025":base,"validation_2025_stress":stress,
                          "validation_pass":not reasons,"validation_rejection_reasons":reasons})
    validation_by_candidate={int(x["candidate"]):x for x in validated}
    family_summary=[]
    for family in SETUP_FAMILIES:
        family_items=[x for x in results if x["params"]["setup"]==family]
        family_qualified=[x for x in family_items if x["pre_oos_pass"]]
        family_shortlisted=[x for x in finalists if x["params"]["setup"]==family]
        family_validated=[validation_by_candidate[int(x["candidate"])] for x in family_shortlisted]
        family_summary.append({
            "setup_family":family,
            "candidate_combinations":len(family_items),
            "pre_oos_qualified_count":len(family_qualified),
            "pre_oos_shortlist_count":len(family_shortlisted),
            "validation_evaluated_count":len(family_validated),
            "validation_qualified_count":sum(bool(x["validation_pass"]) for x in family_validated),
        })
    return {"candidate_total":len(results),"pre_oos_qualified_count":len(qualified),
            "pre_oos_shortlist_count":len(finalists),
            "validation_qualified_count":sum(x["validation_pass"] for x in validated),"champion":None,
            "top_20_diagnostics":results[:TOP_DIAGNOSTICS],"validated_candidates":validated,
            "family_summary":family_summary,
            "pool_families":list(POOL_FAMILIES),"setup_families":list(SETUP_FAMILIES),
            "discovery_years":list(PRE_OOS_YEARS),"validation_year":2025,"oos_years_loaded":[],
            "pre_oos_shortlisting_performed":True,"final_champion_selected":False,
            "promotion_performed":False,"selection_performed":False,
            "execution_model":"closed_signal_next_bar_open_adverse_cost_same_bar_sl_first",
            "real_data_only":True,"liquidity_is_proxy_not_observed_orderbook":True}


def main(argv: list[str] | None=None) -> int:
    ap=argparse.ArgumentParser(description="Cost-aware liquidity sweep and failed-breakout research")
    ap.add_argument("--data",required=True); ap.add_argument("--data-manifest",required=True); ap.add_argument("--output",required=True)
    ap.add_argument("--spread-pips",type=float,default=0.5); ap.add_argument("--slippage-pips",type=float,default=0.2)
    ap.add_argument("--stress-spread-pips",type=float,default=0.8); ap.add_argument("--stress-slippage-pips",type=float,default=0.4)
    ap.add_argument("--source-contract-status",default="research/real_data/HISTDATA_TIMEZONE_CONTRACT_STATUS.json")
    a=ap.parse_args(argv)
    from research.real_data.source_contract import require_approved_source_contract
    require_approved_source_contract(
        a.source_contract_status,
        source="HistData.com",
        symbol="EURUSD",
        timeframe="M5",
    )
    data=Path(a.data); manifest=Path(a.data_manifest)
    provenance=verify_dataset_manifest(data,manifest)
    from research.real_data.validator import validate_ohlcv
    raw=pd.read_csv(data); quality=validate_ohlcv(raw,symbol="EURUSD",timeframe="M5",require_complete_bars=True)
    if quality.status!="PASS": raise RuntimeError(f"LIQUIDITY_TRAP_STRICT_SESSION_VALIDATION_FAILED:{quality.to_dict()}")
    d=prepare(raw)
    if len(d)<1000: raise RuntimeError("LIQUIDITY_TRAP_INSUFFICIENT_REAL_DATA")
    provenance["strict_session_quality"]=quality.to_dict()
    result=discover(d,spread_pips=a.spread_pips,slippage_pips=a.slippage_pips,
                    stress_spread_pips=a.stress_spread_pips,stress_slippage_pips=a.stress_slippage_pips)
    report={"schema_version":"forexai.cost_aware_liquidity_trap.v31","data_provenance":provenance,"result":result,
            "cost_profile":{"base":{"assumed_bid_ask_spread_pips":a.spread_pips,"slippage_pips_per_fill":a.slippage_pips},
                            "stress":{"assumed_bid_ask_spread_pips":a.stress_spread_pips,"slippage_pips_per_fill":a.stress_slippage_pips}},
            "gate_policy":{"min_trades_each_discovery_year":MIN_TRADES_EACH_YEAR,"min_pf_each_discovery_year":MIN_PF_EACH_YEAR,
                           "min_expectancy_r_each_discovery_year":MIN_EXPECTANCY_R,"max_dd_pct_each_discovery_year":PRE_OOS_MAX_DD_PCT,
                           "stress_min_pf":STRESS_MIN_PF,"stress_max_dd_pct":STRESS_MAX_DD_PCT,
                           "validation_min_pf":VALIDATION_MIN_PF,"validation_min_trades":VALIDATION_MIN_TRADES,
                           "validation_max_dd_pct":VALIDATION_MAX_DD_PCT,"fail_closed":True},
            "oos_policy":{"start":"2026-01-01","loaded":False,"status":"HELD_OUT"},
            "synthetic_fallback":False,"risk_fraction_per_trade":RISK_FRACTION}
    out=Path(a.output); out.parent.mkdir(parents=True,exist_ok=True); out.write_text(json.dumps(report,indent=2,sort_keys=True),encoding="utf-8")
    print(json.dumps({"candidate_total":result["candidate_total"],"pre_oos_qualified_count":result["pre_oos_qualified_count"],
                      "pre_oos_shortlist_count":result["pre_oos_shortlist_count"],
                      "validation_qualified_count":result["validation_qualified_count"],"champion":None,"oos_loaded":False,"output":str(out)},indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
