from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from research.real_data.g13_validation_handoff_v2 import (
    G13HandoffV2Error,
    build_v2_handoff,
)
from research.real_data.g13_dukascopy_bundle import build_m15_bundle
from research.real_data.manifest import build_manifest, sha256_file


def _source_bundle(tmp_path: Path):
    ts = pd.date_range("2024-01-08T00:00:00Z", periods=30, freq="min")
    m1 = pd.DataFrame({
        "timestamp": ts,
        "open": [1.1000 + i * 0.00001 for i in range(30)],
        "high": [1.10003 + i * 0.00001 for i in range(30)],
        "low": [1.09997 + i * 0.00001 for i in range(30)],
        "close": [1.10001 + i * 0.00001 for i in range(30)],
        "volume": [1.0] * 30,
        "spread": [float("nan")] * 30,
    })
    m1_data = tmp_path / "EURUSD_M1.csv"
    m1_manifest = tmp_path / "EURUSD_M1.manifest.json"
    m1.to_csv(m1_data, index=False)
    m1_meta = build_manifest(
        m1, dataset_id="20240108", symbol="EURUSD", timeframe="M1",
        source="Dukascopy JETTA v1 BID M1", source_hash="c" * 64,
        quality_status="PASS", dataset_path=m1_data,
    )
    m1_manifest.write_text(json.dumps(m1_meta, sort_keys=True), encoding="utf-8")
    m15_data = tmp_path / "EURUSD_M15.csv"
    m15_manifest = tmp_path / "EURUSD_M15.manifest.json"
    bundle = tmp_path / "bundle.json"
    build_m15_bundle(
        m1_data, m1_manifest,
        m15_data_path=m15_data, m15_manifest_path=m15_manifest,
        bundle_path=bundle,
    )
    return m1_data, m1_manifest, m15_data, m15_manifest, bundle


def _validation_files(tmp_path: Path, paths):
    candidate_params = {
        "atr_mult": 1.0, "min_delta": 0.0003, "pivot": 3,
        "rr": 1.5, "rsi_high": 70, "rsi_low": 30, "side": "short",
    }
    canonical = json.dumps(candidate_params, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    config_hash = hashlib.sha256(canonical).hexdigest()
    report = {
        "schema": "forexai.g13.validation_m15.v1",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "real_data_only": True,
        "data_sha256": sha256_file(paths[2]),
        "selection_used_2025": False,
        "oos_evaluated": False,
        "champion": None,
        "validation_qualified_count": 1,
        "promotion": {"ea_generation_allowed": False},
        "candidates": [{
            "candidate_id": 7,
            "params": candidate_params,
            "validation_pass": True,
        }],
    }
    report_path = tmp_path / "g13-validation-m15.json"
    report_path.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
    handoff = {
        "schema_version": "forexai.g13.candidate_handoff.v1",
        "source_validation_artifact": str(report_path),
        "source_validation_sha256": sha256_file(report_path),
        "research_timeframe": "M15",
        "validation_qualified_count": 1,
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "candidates": [{
            "candidate_id": 7,
            "params": candidate_params,
            "config_hash": config_hash,
            "validation_pass": True,
            "pre_oos_verified": True,
            "selection_frozen": True,
            "oos_optimization_allowed": False,
        }],
        "handoff_policy": {
            "validation_must_approve": True,
            "robustness_may_not_select": True,
            "parameters_are_frozen": True,
            "oos_optimization_disabled": True,
        },
    }
    legacy_path = tmp_path / "legacy-handoff.json"
    legacy_path.write_text(json.dumps(handoff, sort_keys=True), encoding="utf-8")
    return report_path, legacy_path


def test_upgrades_v1_handoff_to_exact_v2_lineage(tmp_path: Path):
    paths = _source_bundle(tmp_path)
    report_path, legacy_path = _validation_files(tmp_path, paths)
    output = tmp_path / "handoff-v2.json"
    result = build_v2_handoff(
        validation_report_path=report_path,
        legacy_handoff_path=legacy_path,
        m1_data_path=paths[0], m1_manifest_path=paths[1],
        m15_data_path=paths[2], m15_manifest_path=paths[3],
        bundle_path=paths[4], validation_run_id=71001,
        validation_head_sha="a" * 40, output_path=output,
    )
    upgraded = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "HANDOFF_V2_READY"
    assert upgraded["schema_version"] == "forexai.g13.candidate_handoff.v2"
    assert upgraded["source_validation_run_id"] == 71001
    assert upgraded["source_validation_head_sha"] == "a" * 40
    assert upgraded["source_data_sha256"] == result["source_data_sha256"]
    assert upgraded["oos_policy"] == {"loaded": False, "status": "HELD_OUT"}
    assert upgraded["promotion_allowed"] is False
    assert upgraded["ea_generation_allowed"] is False
    assert upgraded["demo_trading_allowed"] is False
    assert upgraded["live_trading_allowed"] is False

    from research.real_data.g13_artifact_lineage import (
        build_validation_lineage_envelope,
        verify_dukascopy_pre_oos_bundle,
        verify_validation_artifact,
        verify_validation_run,
    )
    run = {
        "id": 71001,
        "name": "ForexAI G13 Validation M15",
        "path": ".github/workflows/forexai-g13-validation-m15.yml",
        "head_branch": "main",
        "head_sha": "a" * 40,
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
    }
    artifact = {
        "id": 81001,
        "name": "g13-validation-m15",
        "expired": False,
        "size_in_bytes": 1024,
        "digest": "sha256:" + "b" * 64,
        "workflow_run": {
            "id": 71001,
            "head_branch": "main",
            "head_sha": "a" * 40,
            "repository_id": 1328495292,
            "head_repository_id": 1328495292,
        },
    }
    run_binding = verify_validation_run(
        run, expected_run_id=71001,
        expected_workflow_name="ForexAI G13 Validation M15",
        expected_workflow_path=".github/workflows/forexai-g13-validation-m15.yml",
        expected_head_sha="a" * 40,
    )
    artifact_binding = verify_validation_artifact(
        artifact, expected_artifact_id=81001,
        expected_artifact_name="g13-validation-m15",
        expected_run_id=71001, expected_branch="main",
        expected_head_sha="a" * 40, expected_repository_id=1328495292,
    )
    bundle_binding = verify_dukascopy_pre_oos_bundle(
        m1_data_path=paths[0], m1_manifest_path=paths[1],
        m15_data_path=paths[2], m15_manifest_path=paths[3],
        bundle_path=paths[4],
    )
    envelope = build_validation_lineage_envelope(
        run_binding=run_binding,
        artifact_binding=artifact_binding,
        bundle_binding=bundle_binding,
        validation_report_path=report_path,
        handoff_path=output,
    )
    assert envelope["status"] == "VERIFIED"
    assert envelope["source_artifact"]["artifact_id"] == 81001
    assert envelope["source_validation"]["run_id"] == 71001
    assert envelope["candidate_count"] == 1
    assert envelope["promotion_allowed"] is False


def test_rejects_reordered_frozen_candidates(tmp_path: Path):
    paths = _source_bundle(tmp_path)
    report_path, legacy_path = _validation_files(tmp_path, paths)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
    params = dict(report["candidates"][0]["params"])
    params["pivot"] = 5
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    second_hash = hashlib.sha256(canonical).hexdigest()
    report["candidates"].append({
        "candidate_id": 8, "params": params, "validation_pass": True,
    })
    report["validation_qualified_count"] = 2
    report_path.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
    second = {
        **legacy["candidates"][0],
        "candidate_id": 8,
        "params": params,
        "config_hash": second_hash,
    }
    legacy["validation_qualified_count"] = 2
    legacy["source_validation_sha256"] = sha256_file(report_path)
    legacy["candidates"] = [second, legacy["candidates"][0]]
    legacy_path.write_text(json.dumps(legacy, sort_keys=True), encoding="utf-8")
    with pytest.raises(G13HandoffV2Error, match="CANDIDATE_ORDER_MISMATCH"):
        build_v2_handoff(
            validation_report_path=report_path,
            legacy_handoff_path=legacy_path,
            m1_data_path=paths[0], m1_manifest_path=paths[1],
            m15_data_path=paths[2], m15_manifest_path=paths[3],
            bundle_path=paths[4], validation_run_id=71001,
            validation_head_sha="a" * 40, output_path=tmp_path / "bad.json",
        )


def test_rejects_stale_validation_report_hash(tmp_path: Path):
    paths = _source_bundle(tmp_path)
    report_path, legacy_path = _validation_files(tmp_path, paths)
    handoff = json.loads(legacy_path.read_text(encoding="utf-8"))
    handoff["source_validation_sha256"] = "d" * 64
    legacy_path.write_text(json.dumps(handoff), encoding="utf-8")
    with pytest.raises(G13HandoffV2Error, match="VALIDATION_REPORT_HASH_MISMATCH"):
        build_v2_handoff(
            validation_report_path=report_path,
            legacy_handoff_path=legacy_path,
            m1_data_path=paths[0], m1_manifest_path=paths[1],
            m15_data_path=paths[2], m15_manifest_path=paths[3],
            bundle_path=paths[4], validation_run_id=71001,
            validation_head_sha="a" * 40, output_path=tmp_path / "bad.json",
        )


def test_rejects_validation_report_from_different_dataset(tmp_path: Path):
    paths = _source_bundle(tmp_path)
    report_path, legacy_path = _validation_files(tmp_path, paths)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["data_sha256"] = "f" * 64
    report_path.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
    legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
    legacy["source_validation_sha256"] = sha256_file(report_path)
    legacy_path.write_text(json.dumps(legacy, sort_keys=True), encoding="utf-8")

    with pytest.raises(G13HandoffV2Error, match="VALIDATION_DATA_HASH_MISMATCH"):
        build_v2_handoff(
            validation_report_path=report_path,
            legacy_handoff_path=legacy_path,
            m1_data_path=paths[0], m1_manifest_path=paths[1],
            m15_data_path=paths[2], m15_manifest_path=paths[3],
            bundle_path=paths[4], validation_run_id=71001,
            validation_head_sha="a" * 40, output_path=tmp_path / "bad.json",
        )


def test_rejects_stale_validation_run_identity(tmp_path: Path):
    paths = _source_bundle(tmp_path)
    report_path, legacy_path = _validation_files(tmp_path, paths)
    with pytest.raises(G13HandoffV2Error, match="VALIDATION_RUN_ID_INVALID"):
        build_v2_handoff(
            validation_report_path=report_path,
            legacy_handoff_path=legacy_path,
            m1_data_path=paths[0], m1_manifest_path=paths[1],
            m15_data_path=paths[2], m15_manifest_path=paths[3],
            bundle_path=paths[4], validation_run_id=0,
            validation_head_sha="a" * 40, output_path=tmp_path / "bad.json",
        )


def test_rejects_unvalidated_candidate_added_to_handoff(tmp_path: Path):
    paths = _source_bundle(tmp_path)
    report_path, legacy_path = _validation_files(tmp_path, paths)
    handoff = json.loads(legacy_path.read_text(encoding="utf-8"))
    handoff["candidates"][0]["candidate_id"] = 9
    legacy_path.write_text(json.dumps(handoff), encoding="utf-8")
    with pytest.raises(G13HandoffV2Error, match="CANDIDATE_NOT_IN_REPORT"):
        build_v2_handoff(
            validation_report_path=report_path,
            legacy_handoff_path=legacy_path,
            m1_data_path=paths[0], m1_manifest_path=paths[1],
            m15_data_path=paths[2], m15_manifest_path=paths[3],
            bundle_path=paths[4], validation_run_id=71001,
            validation_head_sha="a" * 40, output_path=tmp_path / "bad.json",
        )
