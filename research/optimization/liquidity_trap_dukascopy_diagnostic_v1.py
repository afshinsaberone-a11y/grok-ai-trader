"""Run the v31 liquidity-trap families on a real Dukascopy-derived M5 dataset.

This path is DIAGNOSTIC_ONLY. It does not use or approve HistData, does not load
2026 OOS bars, and cannot authorize promotion, EA generation or trading.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pandas as pd

from research.optimization.cost_aware_liquidity_trap_v31 import (
    MIN_TRADES_EACH_YEAR,
    MIN_PF_EACH_YEAR,
    PRE_OOS_MAX_DD_PCT,
    PRE_OOS_YEARS,
    RISK_FRACTION,
    SETUP_FAMILIES,
    STRESS_MAX_DD_PCT,
    STRESS_MIN_PF,
    VALIDATION_MAX_DD_PCT,
    VALIDATION_MIN_PF,
    VALIDATION_MIN_TRADES,
    discover,
    prepare,
)
from research.real_data.manifest import build_manifest, sha256_file
from research.real_data.normalizer import resample_ohlcv
from research.real_data.validator import validate_ohlcv

OOS_START = pd.Timestamp("2026-01-01T00:00:00Z")
MIN_COVERAGE_START = pd.Timestamp("2022-01-15T00:00:00Z")
MIN_COVERAGE_END = pd.Timestamp("2025-12-15T00:00:00Z")


def _require_sha256(value: Any, label: str) -> str:
    text = str(value or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise RuntimeError(f"LIQUIDITY_TRAP_DUKASCOPY_INVALID_{label.upper()}_SHA256")
    return text


def verify_m1_input(data_path: Path, manifest_path: Path) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Verify exact M1 bytes, Dukascopy BID source, UTC cadence and full M1 quality."""
    if not data_path.is_file() or not manifest_path.is_file():
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_AND_MANIFEST_REQUIRED")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("symbol") != "EURUSD" or manifest.get("timeframe") != "M1":
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_SCOPE_MISMATCH")
    if manifest.get("timezone") != "UTC" or manifest.get("quality_status") != "PASS":
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_MANIFEST_NOT_UTC_PASS")
    source = str(manifest.get("source", ""))
    # The ingestor emits this exact mixed-source label when both real JETTA BID
    # and legacy BI5 BID archives were used; its component source labels are
    # explicitly BID-only even though the aggregate label omits the token.
    mixed_bid_source = (
        "Dukascopy real EURUSD M1 (JETTA JSON + legacy BI5 fallback)"
    )
    if not source.startswith("Dukascopy") or (
        "BID" not in source.upper() and source != mixed_bid_source
    ):
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_BID_SOURCE_REQUIRED")

    data_sha = sha256_file(data_path)
    if manifest.get("data_sha256") != data_sha:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_DATA_HASH_MISMATCH")
    source_sha = _require_sha256(manifest.get("source_hash"), "source")
    raw = pd.read_csv(data_path)
    if len(raw) != int(manifest.get("rows", -1)):
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_ROW_COUNT_MISMATCH")
    if "timestamp" not in raw:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_TIMESTAMP_MISSING")

    timestamps = pd.to_datetime(raw["timestamp"], utc=True, errors="raise")
    if timestamps.empty or timestamps.duplicated().any():
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_EMPTY_OR_DUPLICATED")
    if not timestamps.is_monotonic_increasing:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_NOT_SORTED")
    if not timestamps.eq(timestamps.dt.floor("min")).all():
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_NOT_MINUTE_ALIGNED")
    if timestamps.min().isoformat() != manifest.get("start"):
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_START_MISMATCH")
    if timestamps.max().isoformat() != manifest.get("end"):
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_END_MISMATCH")
    if timestamps.min() < pd.Timestamp("2022-01-01T00:00:00Z") or timestamps.max() >= OOS_START:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_OUTSIDE_PRE_OOS_WINDOW")

    quality = validate_ohlcv(
        raw, symbol="EURUSD", timeframe="M1", require_complete_bars=True
    )
    if quality.status != "PASS":
        raise RuntimeError(
            f"LIQUIDITY_TRAP_DUKASCOPY_M1_QUALITY_FAILED:{quality.to_dict()}"
        )
    provenance = {
        "status": "VERIFIED",
        "source": source,
        "price_basis": "BID",
        "symbol": "EURUSD",
        "timeframe": "M1",
        "timezone": "UTC",
        "rows": int(len(raw)),
        "start": timestamps.min().isoformat(),
        "end": timestamps.max().isoformat(),
        "data_sha256": data_sha,
        "manifest_sha256": sha256_file(manifest_path),
        "source_hash": source_sha,
        "quality": quality.to_dict(),
        "synthetic_data": False,
    }
    return raw, provenance


def verify_research_coverage(m1: pd.DataFrame) -> None:
    timestamps = pd.to_datetime(m1["timestamp"], utc=True, errors="raise")
    if timestamps.min() >= MIN_COVERAGE_START:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_COVERAGE_START_TOO_LATE")
    if timestamps.max() < MIN_COVERAGE_END:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M1_COVERAGE_END_TOO_EARLY")
    if timestamps.max() >= OOS_START:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_2026_OOS_DATA_MUST_REMAIN_HELD_OUT")


def build_m5_bundle(
    m1: pd.DataFrame,
    m1_provenance: dict[str, Any],
    *,
    m5_data_path: Path,
    m5_manifest_path: Path,
    bundle_path: Path,
    source_run_id: int,
    source_head_sha: str,
) -> dict[str, Any]:
    """Build M5 only from complete real M1 groups and bind parent/child byte hashes."""
    if not re.fullmatch(r"[0-9a-f]{40}", source_head_sha):
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_SOURCE_HEAD_SHA_INVALID")
    if int(source_run_id) <= 0:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_SOURCE_RUN_ID_INVALID")

    m5 = resample_ohlcv(
        m1, "5min", symbol="EURUSD",
        source="Dukascopy real EURUSD BID M1 deterministically resampled to M5",
    )
    m5_timestamps = pd.to_datetime(m5["timestamp"], utc=True, errors="raise")
    if m5.empty or not (m5_timestamps.dt.minute.mod(5).eq(0).all()):
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M5_NOT_FIVE_MINUTE_ALIGNED")
    if not m5_timestamps.eq(m5_timestamps.dt.floor("min")).all():
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M5_SUBMINUTE_TIMESTAMP")
    if m5_timestamps.max() >= OOS_START:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M5_2026_OOS_DATA_MUST_REMAIN_HELD_OUT")

    quality = validate_ohlcv(
        m5, symbol="EURUSD", timeframe="M5", require_complete_bars=True
    )
    if quality.status != "PASS":
        raise RuntimeError(
            f"LIQUIDITY_TRAP_DUKASCOPY_M5_QUALITY_FAILED:{quality.to_dict()}"
        )

    m5_data_path.parent.mkdir(parents=True, exist_ok=True)
    m5_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    m5.to_csv(m5_data_path, index=False)
    m5_manifest = build_manifest(
        m5,
        dataset_id="dukascopy_eurusd_m5_20220101_20251231",
        symbol="EURUSD",
        timeframe="M5",
        source="Dukascopy real EURUSD BID M1 deterministically resampled to M5",
        source_hash=str(m1_provenance["source_hash"]),
        quality_status=quality.status,
        output_path=m5_manifest_path,
        dataset_path=m5_data_path,
    )
    payload = {
        "schema_version": "forexai.liquidity_trap.dukascopy_m5_bundle.v1",
        "status": "VERIFIED",
        "diagnostic_status": "DIAGNOSTIC_ONLY",
        "source_run_id": int(source_run_id),
        "source_head_sha": source_head_sha,
        "real_data_only": True,
        "synthetic_data": False,
        "source": "Dukascopy real EURUSD BID M1",
        "resampling": {
            "method": "UTC left-closed/left-labelled OHLCV resampling",
            "input_timeframe": "M1",
            "output_timeframe": "M5",
            "only_complete_five_bar_groups": True,
        },
        "parent_m1": {
            **m1_provenance,
        },
        "m5": {
            "symbol": "EURUSD",
            "timeframe": "M5",
            "timezone": "UTC",
            "rows": int(len(m5)),
            "start": m5_timestamps.min().isoformat(),
            "end": m5_timestamps.max().isoformat(),
            "data_sha256": sha256_file(m5_data_path),
            "manifest_sha256": sha256_file(m5_manifest_path),
            "source_hash": str(m5_manifest["source_hash"]),
            "quality": quality.to_dict(),
        },
        "oos_policy": {
            "start": "2026-01-01T00:00:00Z",
            "loaded": False,
            "status": "HELD_OUT",
        },
        "promotion_allowed": False,
        "ea_generation_allowed": False,
        "demo_trading_allowed": False,
        "live_trading_allowed": False,
    }
    bundle_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return payload


def run_diagnostic(
    *,
    m1_data_path: Path,
    m1_manifest_path: Path,
    m5_data_path: Path,
    m5_manifest_path: Path,
    bundle_path: Path,
    output_path: Path,
    source_run_id: int,
    source_head_sha: str,
) -> dict[str, Any]:
    m1, m1_provenance = verify_m1_input(m1_data_path, m1_manifest_path)
    verify_research_coverage(m1)
    bundle = build_m5_bundle(
        m1,
        m1_provenance,
        m5_data_path=m5_data_path,
        m5_manifest_path=m5_manifest_path,
        bundle_path=bundle_path,
        source_run_id=source_run_id,
        source_head_sha=source_head_sha,
    )
    m5 = pd.read_csv(m5_data_path)
    m5_quality = validate_ohlcv(
        m5, symbol="EURUSD", timeframe="M5", require_complete_bars=True
    )
    if m5_quality.status != "PASS":
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M5_REVALIDATION_FAILED")

    research_data = prepare(m5)
    if len(research_data) < 1000:
        raise RuntimeError("LIQUIDITY_TRAP_DUKASCOPY_M5_INSUFFICIENT_ROWS")
    result = discover(research_data)
    report = {
        "schema_version": "forexai.liquidity_trap.dukascopy_diagnostic.v1",
        "status": "DIAGNOSTIC_ONLY",
        "source_run_id": int(source_run_id),
        "source_head_sha": source_head_sha,
        "data_provenance": {
            "source": "Dukascopy real EURUSD BID M1, resampled to M5",
            "source_bundle_sha256": sha256_file(bundle_path),
            "parent_m1_data_sha256": m1_provenance["data_sha256"],
            "parent_m1_manifest_sha256": m1_provenance["manifest_sha256"],
            "m5_data_sha256": bundle["m5"]["data_sha256"],
            "m5_manifest_sha256": bundle["m5"]["manifest_sha256"],
            "timezone": "UTC",
            "real_data_only": True,
            "synthetic_data": False,
            "m1_quality": m1_provenance["quality"],
            "m5_quality": m5_quality.to_dict(),
        },
        "strategy_families": result["family_summary"],
        "result": result,
        "cost_profile": {
            "base": {"spread_pips": 0.5, "slippage_pips_per_fill": 0.2, "round_trip_pips": 0.9},
            "stress": {"spread_pips": 0.8, "slippage_pips_per_fill": 0.4, "round_trip_pips": 1.6},
        },
        "gate_policy": {
            "discovery_years": list(PRE_OOS_YEARS),
            "validation_year": 2025,
            "minimum_trades_each_discovery_year": MIN_TRADES_EACH_YEAR,
            "minimum_profit_factor_each_discovery_year": MIN_PF_EACH_YEAR,
            "maximum_drawdown_pct_each_discovery_year": PRE_OOS_MAX_DD_PCT,
            "stress_minimum_profit_factor": STRESS_MIN_PF,
            "stress_maximum_drawdown_pct": STRESS_MAX_DD_PCT,
            "validation_minimum_profit_factor": VALIDATION_MIN_PF,
            "validation_minimum_trades": VALIDATION_MIN_TRADES,
            "validation_maximum_drawdown_pct": VALIDATION_MAX_DD_PCT,
        },
        "oos_policy": {"start": "2026-01-01", "loaded": False, "status": "HELD_OUT"},
        "selection_performed": False,
        "champion": None,
        "promotion_performed": False,
        "ea_generation_allowed": False,
        "demo_trading_allowed": False,
        "live_trading_allowed": False,
        "risk_fraction_per_trade": RISK_FRACTION,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run v31 liquidity-trap families on real Dukascopy M1-derived M5 data; diagnostic only"
    )
    parser.add_argument("--m1-data", required=True)
    parser.add_argument("--m1-manifest", required=True)
    parser.add_argument("--m5-data", required=True)
    parser.add_argument("--m5-manifest", required=True)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--source-run-id", type=int, required=True)
    parser.add_argument("--source-head-sha", required=True)
    args = parser.parse_args(argv)
    report = run_diagnostic(
        m1_data_path=Path(args.m1_data),
        m1_manifest_path=Path(args.m1_manifest),
        m5_data_path=Path(args.m5_data),
        m5_manifest_path=Path(args.m5_manifest),
        bundle_path=Path(args.bundle),
        output_path=Path(args.output),
        source_run_id=args.source_run_id,
        source_head_sha=args.source_head_sha,
    )
    print(json.dumps({
        "status": report["status"],
        "candidate_total": report["result"]["candidate_total"],
        "family_summary": report["strategy_families"],
        "pre_oos_qualified_count": report["result"]["pre_oos_qualified_count"],
        "pre_oos_shortlist_count": report["result"]["pre_oos_shortlist_count"],
        "validation_qualified_count": report["result"]["validation_qualified_count"],
        "champion": None,
        "oos_loaded": False,
        "output": str(args.output),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
