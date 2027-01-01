from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from research.real_data.g13_dukascopy_bundle import (
    G13DukascopyBundleError,
    build_m15_bundle,
)
from research.real_data.manifest import build_manifest, sha256_file


def _parent_bundle(tmp_path: Path, *, source: str = "Dukascopy JETTA v1 BID candles"):
    timestamps = pd.date_range("2024-01-08T00:00:00Z", periods=30, freq="min")
    rows = []
    for index, timestamp in enumerate(timestamps):
        price = 1.1 + index * 0.00001
        rows.append({
            "timestamp": timestamp,
            "open": price,
            "high": price + 0.00002,
            "low": price - 0.00002,
            "close": price + 0.000005,
            "volume": 1.0,
            "spread": float("nan"),
        })
    m1 = pd.DataFrame(rows)
    data_path = tmp_path / "EURUSD_M1_20240108_20240108.csv"
    manifest_path = tmp_path / "EURUSD_M1_20240108_20240108.manifest.json"
    m1.to_csv(data_path, index=False)
    report = build_manifest(
        m1,
        dataset_id="20240108_20240108",
        symbol="EURUSD",
        timeframe="M1",
        source=source,
        source_hash="a" * 64,
        quality_status="PASS",
        output_path=manifest_path,
        dataset_path=data_path,
    )
    return data_path, manifest_path, report


def test_builds_m15_with_parent_manifest_and_data_hash_lineage(tmp_path: Path):
    m1_data, m1_manifest, parent = _parent_bundle(tmp_path)
    m15_data = tmp_path / "EURUSD_M15_20240108_20240108.csv"
    m15_manifest = tmp_path / "EURUSD_M15_20240108_20240108.manifest.json"
    bundle_path = tmp_path / "g13-dukascopy-bundle.json"

    bundle = build_m15_bundle(
        m1_data,
        m1_manifest,
        m15_data_path=m15_data,
        m15_manifest_path=m15_manifest,
        bundle_path=bundle_path,
    )

    manifest = json.loads(m15_manifest.read_text(encoding="utf-8"))
    assert bundle["status"] == "VERIFIED"
    assert bundle["real_data_only"] is True
    assert bundle["synthetic_data"] is False
    assert bundle["oos_policy"] == {"loaded": False, "status": "HELD_OUT"}
    assert bundle["m15"]["rows"] == 2
    assert manifest["data_sha256"] == sha256_file(m15_data)
    assert manifest["parent_manifest_sha256"] == sha256_file(m1_manifest)
    assert manifest["parent_data_sha256"] == parent["data_sha256"]
    assert manifest["quality_status"] == "PASS"
    assert pd.to_datetime(pd.read_csv(m15_data)["timestamp"], utc=True).max() < pd.Timestamp("2026-01-01", tz="UTC")


def test_rejects_non_dukascopy_parent_source(tmp_path: Path):
    m1_data, m1_manifest, _ = _parent_bundle(tmp_path, source="HistData.com Generic ASCII")
    with pytest.raises(G13DukascopyBundleError, match="PARENT_SOURCE_MISMATCH"):
        build_m15_bundle(
            m1_data,
            m1_manifest,
            m15_data_path=tmp_path / "out.csv",
            m15_manifest_path=tmp_path / "out.manifest.json",
            bundle_path=tmp_path / "bundle.json",
        )


def test_rejects_parent_data_hash_mismatch(tmp_path: Path):
    m1_data, m1_manifest, _ = _parent_bundle(tmp_path)
    m1_data.write_text(m1_data.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(G13DukascopyBundleError, match="PARENT_DATA_HASH_MISMATCH"):
        build_m15_bundle(
            m1_data,
            m1_manifest,
            m15_data_path=tmp_path / "out.csv",
            m15_manifest_path=tmp_path / "out.manifest.json",
            bundle_path=tmp_path / "bundle.json",
        )


def test_rejects_any_parent_data_in_2026(tmp_path: Path):
    data_path, manifest_path, _ = _parent_bundle(tmp_path)
    frame = pd.read_csv(data_path)
    frame["timestamp"] = pd.date_range("2026-01-05T00:00:00Z", periods=len(frame), freq="min")
    frame.to_csv(data_path, index=False)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    ts = pd.to_datetime(frame["timestamp"], utc=True)
    manifest.update({
        "rows": len(frame),
        "start": ts.min().isoformat(),
        "end": ts.max().isoformat(),
        "data_sha256": sha256_file(data_path),
    })
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(G13DukascopyBundleError, match="PRE_OOS_BOUNDARY_FAIL"):
        build_m15_bundle(
            data_path,
            manifest_path,
            m15_data_path=tmp_path / "out.csv",
            m15_manifest_path=tmp_path / "out.manifest.json",
            bundle_path=tmp_path / "bundle.json",
        )


def test_diagnostic_workflow_is_manual_real_dukascopy_and_pre_oos_only():
    workflow = Path(".github/workflows/forexai-g13-dukascopy-diagnostic-m15.yml")
    content = workflow.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in content
    assert "research.real_data.dukascopy_ingest" in content
    assert "g13_dukascopy_bundle" in content
    assert "--start 2022-01-01" in content
    assert "--end 2026-01-01" in content
    assert "HistData" not in content
    assert "synthetic" in content.lower()
    assert "2026-01-01" in content
    assert "g13-validation-m15.json" in content
    assert "g13-robustness-m15.json" in content
    assert "Require exact-SHA official G13 chain terminal before market-data download" in content
    assert content.index("Require exact-SHA official G13 chain terminal before market-data download") < content.index("Download and validate real Dukascopy EURUSD M1")
    assert "forexai-g13-oos-watchdog-m15.yml" in content
    assert "forexai-g13-oos-m15-current-v2.yml" in content
    assert "cancel-in-progress: true" in content
    assert "G13_DIAGNOSTIC_PRE_INGEST_GATES_VERIFIED" in content
    assert '[[ "$oos_clear" == "true" ]]' in content
    assert "G13_DIAGNOSTIC_OOS_NOT_TERMINAL_AFTER_WAIT" in content
    assert "official_g13_watchdog_run_id" in content
    assert "official_g13_oos_run_id" in content
