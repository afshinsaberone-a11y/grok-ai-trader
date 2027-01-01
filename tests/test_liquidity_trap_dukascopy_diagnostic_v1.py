from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.optimization.liquidity_trap_dukascopy_diagnostic_v1 import (
    build_m5_bundle,
    verify_m1_input,
)
from research.real_data.manifest import build_manifest, sha256_file


def _write_m1_fixture(tmp_path: Path, *, source: str = "Dukascopy JETTA v1 BID candles (JSON)", offset_seconds: int = 0):
    data_path = tmp_path / "EURUSD_M1_fixture.csv"
    manifest_path = tmp_path / "EURUSD_M1_fixture.manifest.json"
    timestamps = pd.date_range(
        "2024-01-08T10:00:00Z", periods=15, freq="min"
    ) + pd.Timedelta(seconds=offset_seconds)
    close = np.asarray([1.1000 + i * 0.00001 for i in range(15)])
    raw = pd.DataFrame({
        "timestamp": timestamps,
        "open": close,
        "high": close + 0.00002,
        "low": close - 0.00002,
        "close": close,
        "volume": np.ones(15),
        "spread": np.full(15, np.nan),
    })
    raw.to_csv(data_path, index=False)
    manifest = build_manifest(
        raw,
        dataset_id="fixture",
        symbol="EURUSD",
        timeframe="M1",
        source=source,
        source_hash="a" * 64,
        quality_status="PASS",
        dataset_path=data_path,
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return data_path, manifest_path


def test_verify_m1_binds_exact_dukascopy_bid_bytes_and_quality(tmp_path: Path):
    data_path, manifest_path = _write_m1_fixture(tmp_path)
    raw, provenance = verify_m1_input(data_path, manifest_path)
    assert len(raw) == 15
    assert provenance["status"] == "VERIFIED"
    assert provenance["price_basis"] == "BID"
    assert provenance["synthetic_data"] is False
    assert provenance["data_sha256"] == sha256_file(data_path)


def test_verify_m1_rejects_histdata_source_even_with_valid_hash(tmp_path: Path):
    data_path, manifest_path = _write_m1_fixture(
        tmp_path, source="HistData.com Generic ASCII M1"
    )
    with pytest.raises(RuntimeError, match="DUKASCOPY_BID_SOURCE_REQUIRED"):
        verify_m1_input(data_path, manifest_path)


def test_verify_m1_accepts_ingestors_exact_mixed_dukascopy_bid_label(tmp_path: Path):
    data_path, manifest_path = _write_m1_fixture(
        tmp_path,
        source="Dukascopy real EURUSD M1 (JETTA JSON + legacy BI5 fallback)",
    )
    _raw, provenance = verify_m1_input(data_path, manifest_path)
    assert provenance["price_basis"] == "BID"


def test_verify_m1_rejects_subminute_timestamps(tmp_path: Path):
    data_path, manifest_path = _write_m1_fixture(tmp_path, offset_seconds=30)
    with pytest.raises(RuntimeError, match="M1_NOT_MINUTE_ALIGNED"):
        verify_m1_input(data_path, manifest_path)


def test_m5_bundle_preserves_parent_hash_and_diagnostic_only_policy(tmp_path: Path):
    data_path, manifest_path = _write_m1_fixture(tmp_path)
    raw, provenance = verify_m1_input(data_path, manifest_path)
    m5_path = tmp_path / "EURUSD_M5_fixture.csv"
    m5_manifest_path = tmp_path / "EURUSD_M5_fixture.manifest.json"
    bundle_path = tmp_path / "bundle.json"

    bundle = build_m5_bundle(
        raw,
        provenance,
        m5_data_path=m5_path,
        m5_manifest_path=m5_manifest_path,
        bundle_path=bundle_path,
        source_run_id=12345,
        source_head_sha="b" * 40,
    )

    m5 = pd.read_csv(m5_path)
    m5_ts = pd.to_datetime(m5["timestamp"], utc=True)
    assert len(m5) == 3
    assert m5_ts.dt.minute.mod(5).eq(0).all()
    assert bundle["status"] == "VERIFIED"
    assert bundle["diagnostic_status"] == "DIAGNOSTIC_ONLY"
    assert bundle["parent_m1"]["data_sha256"] == sha256_file(data_path)
    assert bundle["m5"]["data_sha256"] == sha256_file(m5_path)
    assert bundle["m5"]["manifest_sha256"] == sha256_file(m5_manifest_path)
    assert bundle["oos_policy"]["loaded"] is False
    assert bundle["promotion_allowed"] is False
    assert bundle["ea_generation_allowed"] is False
    assert bundle["demo_trading_allowed"] is False
    assert bundle["live_trading_allowed"] is False
    assert json.loads(bundle_path.read_text(encoding="utf-8")) == json.loads(json.dumps(bundle))


def test_m5_bundle_rejects_unbound_parent_hash_after_tampering(tmp_path: Path):
    data_path, manifest_path = _write_m1_fixture(tmp_path)
    data_path.write_text(data_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="M1_DATA_HASH_MISMATCH"):
        verify_m1_input(data_path, manifest_path)


def test_m5_bundle_rejects_invalid_source_sha(tmp_path: Path):
    data_path, manifest_path = _write_m1_fixture(tmp_path)
    raw, provenance = verify_m1_input(data_path, manifest_path)
    with pytest.raises(RuntimeError, match="SOURCE_HEAD_SHA_INVALID"):
        build_m5_bundle(
            raw,
            provenance,
            m5_data_path=tmp_path / "m5.csv",
            m5_manifest_path=tmp_path / "m5.manifest.json",
            bundle_path=tmp_path / "bundle.json",
            source_run_id=123,
            source_head_sha="not-a-sha",
        )
