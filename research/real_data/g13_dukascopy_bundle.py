"""Build a provenance-bound EURUSD M15 pre-OOS bundle from real Dukascopy M1."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pandas as pd

from research.real_data.manifest import build_manifest, sha256_file
from research.real_data.normalizer import resample_ohlcv
from research.real_data.validator import validate_ohlcv

OOS_START = pd.Timestamp("2026-01-01", tz="UTC")
DISCOVERY_START = pd.Timestamp("2022-01-01", tz="UTC")
REQUIRED_COLUMNS = {"timestamp", "open", "high", "low", "close", "volume", "spread"}


class G13DukascopyBundleError(RuntimeError):
    """Raised when a real, pre-OOS Dukascopy source bundle is not trustworthy."""


def _sha256(value: object, field: str) -> str:
    result = str(value or "").lower()
    if len(result) != 64 or any(ch not in "0123456789abcdef" for ch in result):
        raise G13DukascopyBundleError(f"G13_DUKASCOPY_BUNDLE_INVALID_SHA256:{field}")
    return result


def build_m15_bundle(
    m1_data_path: str | Path,
    m1_manifest_path: str | Path,
    *,
    m15_data_path: str | Path,
    m15_manifest_path: str | Path,
    bundle_path: str | Path,
) -> dict[str, Any]:
    """Verify a real M1 parent, deterministically resample complete M15 bars, and hash lineage."""
    m1_data = Path(m1_data_path)
    m1_manifest_file = Path(m1_manifest_path)
    m15_data = Path(m15_data_path)
    m15_manifest_file = Path(m15_manifest_path)
    bundle_file = Path(bundle_path)

    if not m1_data.is_file() or not m1_manifest_file.is_file():
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_FILE_MISSING")

    parent = json.loads(m1_manifest_file.read_text(encoding="utf-8"))
    if parent.get("symbol") != "EURUSD" or parent.get("timeframe") != "M1":
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_SCOPE_MISMATCH")
    if parent.get("quality_status") != "PASS":
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_QUALITY_NOT_PASS")
    if parent.get("timezone") != "UTC" or "Dukascopy" not in str(parent.get("source", "")):
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_SOURCE_MISMATCH")

    parent_data_sha = _sha256(parent.get("data_sha256"), "parent.data_sha256")
    source_hash = _sha256(parent.get("source_hash"), "parent.source_hash")
    actual_parent_sha = sha256_file(m1_data)
    if parent_data_sha != actual_parent_sha:
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_DATA_HASH_MISMATCH")

    raw = pd.read_csv(m1_data)
    missing = sorted(REQUIRED_COLUMNS - set(raw.columns))
    if missing:
        raise G13DukascopyBundleError(f"G13_DUKASCOPY_BUNDLE_PARENT_COLUMNS_MISSING:{missing}")
    if raw.empty:
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_DATA_EMPTY")

    timestamps = pd.to_datetime(raw["timestamp"], utc=True, errors="raise")
    if timestamps.duplicated().any() or not timestamps.is_monotonic_increasing:
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_TIMESTAMPS_INVALID")
    if timestamps.min() < DISCOVERY_START or timestamps.max() >= OOS_START:
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PRE_OOS_BOUNDARY_FAIL")

    if int(parent.get("rows", -1)) != len(raw):
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_ROW_COUNT_MISMATCH")
    if parent.get("start") != timestamps.min().isoformat() or parent.get("end") != timestamps.max().isoformat():
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_PARENT_TIME_RANGE_MISMATCH")

    m1_quality = validate_ohlcv(raw, symbol="EURUSD", timeframe="M1", require_complete_bars=True)
    if m1_quality.status != "PASS":
        raise G13DukascopyBundleError(f"G13_DUKASCOPY_BUNDLE_PARENT_VALIDATION_FAILED:{m1_quality.to_dict()}")

    m15 = resample_ohlcv(raw, "15min", symbol="EURUSD", source="Dukascopy")
    m15_quality = validate_ohlcv(m15, symbol="EURUSD", timeframe="M15", require_complete_bars=True)
    if m15_quality.status != "PASS":
        raise G13DukascopyBundleError(f"G13_DUKASCOPY_BUNDLE_M15_VALIDATION_FAILED:{m15_quality.to_dict()}")
    if m15.empty:
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_M15_EMPTY")

    m15_timestamps = pd.to_datetime(m15["timestamp"], utc=True, errors="raise")
    if m15_timestamps.min() < DISCOVERY_START or m15_timestamps.max() >= OOS_START:
        raise G13DukascopyBundleError("G13_DUKASCOPY_BUNDLE_M15_PRE_OOS_BOUNDARY_FAIL")

    m15_data.parent.mkdir(parents=True, exist_ok=True)
    m15_manifest_file.parent.mkdir(parents=True, exist_ok=True)
    bundle_file.parent.mkdir(parents=True, exist_ok=True)
    m15.to_csv(m15_data, index=False)

    manifest = build_manifest(
        m15,
        dataset_id=str(parent.get("dataset_id", "g13-pre-oos")),
        symbol="EURUSD",
        timeframe="M15",
        source="Dukascopy JETTA v1 BID M1 -> deterministic complete M15 resample",
        source_hash=source_hash,
        quality_status=m15_quality.status,
        dataset_path=m15_data,
    )
    manifest.update({
        "parent_manifest_sha256": sha256_file(m1_manifest_file),
        "parent_data_sha256": parent_data_sha,
        "parent_dataset_id": parent.get("dataset_id"),
        "parent_source": parent.get("source"),
        "synthetic_data": False,
        "resampling": "UTC 15-minute left-closed/left-labelled; only complete 15xM1 groups retained",
    })
    m15_manifest_file.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    bundle = {
        "schema_version": "forexai.g13.dukascopy_pre_oos_bundle.m15.v1",
        "status": "VERIFIED",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "source": manifest["source"],
        "timezone": "UTC",
        "real_data_only": True,
        "synthetic_data": False,
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "discovery_years": [2022, 2023, 2024],
        "validation_year": 2025,
        "oos_start": OOS_START.isoformat(),
        "parent_m1": {
            "dataset_file": m1_data.name,
            "manifest_file": m1_manifest_file.name,
            "data_sha256": parent_data_sha,
            "manifest_sha256": sha256_file(m1_manifest_file),
            "source_hash": source_hash,
            "rows": len(raw),
            "start": timestamps.min().isoformat(),
            "end": timestamps.max().isoformat(),
            "quality_status": m1_quality.status,
        },
        "m15": {
            "dataset_file": m15_data.name,
            "manifest_file": m15_manifest_file.name,
            "data_sha256": manifest["data_sha256"],
            "manifest_sha256": sha256_file(m15_manifest_file),
            "parent_manifest_sha256": manifest["parent_manifest_sha256"],
            "parent_data_sha256": manifest["parent_data_sha256"],
            "source_hash": source_hash,
            "rows": len(m15),
            "start": m15_timestamps.min().isoformat(),
            "end": m15_timestamps.max().isoformat(),
            "quality_status": m15_quality.status,
        },
        "quality": {
            "m1": m1_quality.to_dict(),
            "m15": m15_quality.to_dict(),
        },
    }
    bundle_file.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--m1-data", required=True, type=Path)
    parser.add_argument("--m1-manifest", required=True, type=Path)
    parser.add_argument("--m15-data", required=True, type=Path)
    parser.add_argument("--m15-manifest", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    args = parser.parse_args(argv)
    result = build_m15_bundle(
        args.m1_data,
        args.m1_manifest,
        m15_data_path=args.m15_data,
        m15_manifest_path=args.m15_manifest,
        bundle_path=args.bundle,
    )
    print(json.dumps({
        "status": result["status"],
        "rows": result["m15"]["rows"],
        "start": result["m15"]["start"],
        "end": result["m15"]["end"],
        "data_sha256": result["m15"]["data_sha256"],
        "manifest_sha256": result["m15"]["manifest_sha256"],
        "parent_manifest_sha256": result["m15"]["parent_manifest_sha256"],
        "parent_data_sha256": result["m15"]["parent_data_sha256"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
