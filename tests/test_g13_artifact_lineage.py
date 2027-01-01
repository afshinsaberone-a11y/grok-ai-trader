from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from research.real_data.g13_artifact_lineage import (
    G13LineageError,
    build_validation_lineage_envelope,
    verify_validation_artifact,
    verify_validation_artifact_archive,
    verify_validation_run,
    verify_dukascopy_pre_oos_bundle,
)
from research.real_data.manifest import build_manifest, sha256_file


RUN = {
    "id": 71001,
    "name": "ForexAI G13 Validation M15",
    "path": ".github/workflows/forexai-g13-validation-m15.yml",
    "head_branch": "main",
    "head_sha": "a" * 40,
    "event": "workflow_dispatch",
    "status": "completed",
    "conclusion": "success",
}

ARTIFACT = {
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


def _candidate():
    params = {
        "atr_mult": 1.0, "min_delta": 0.0003, "pivot": 3,
        "rr": 1.5, "rsi_high": 70, "rsi_low": 30, "side": "short",
    }
    raw = json.dumps(params, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "candidate_id": 7, "params": params, "config_hash": hashlib.sha256(raw).hexdigest(),
        "validation_pass": True, "selection_frozen": True,
        "oos_optimization_allowed": False,
    }


def _bundle(tmp_path: Path):
    timestamps = pd.date_range("2024-01-08T00:00:00Z", periods=30, freq="min")
    frame = pd.DataFrame({
        "timestamp": timestamps,
        "open": [1.1 + i * 0.00001 for i in range(30)],
        "high": [1.10002 + i * 0.00001 for i in range(30)],
        "low": [1.09998 + i * 0.00001 for i in range(30)],
        "close": [1.100005 + i * 0.00001 for i in range(30)],
        "volume": [1.0] * 30,
        "spread": [float("nan")] * 30,
    })
    m1_data = tmp_path / "m1.csv"
    m1_manifest_path = tmp_path / "m1.manifest.json"
    frame.to_csv(m1_data, index=False)
    m1_manifest = build_manifest(
        frame, dataset_id="20240108", symbol="EURUSD", timeframe="M1",
        source="Dukascopy JETTA v1 BID M1", source_hash="c" * 64,
        quality_status="PASS", dataset_path=m1_data,
    )
    m1_manifest_path.write_text(json.dumps(m1_manifest), encoding="utf-8")

    m15_data = tmp_path / "m15.csv"
    m15_manifest_path = tmp_path / "m15.manifest.json"
    m15 = frame.iloc[::15].copy().reset_index(drop=True)
    m15.to_csv(m15_data, index=False)
    m1_manifest_sha = sha256_file(m1_manifest_path)
    m15_manifest = build_manifest(
        m15, dataset_id="20240108", symbol="EURUSD", timeframe="M15",
        source="Dukascopy JETTA v1 BID M1 -> deterministic complete M15 resample",
        source_hash="c" * 64, quality_status="PASS", dataset_path=m15_data,
    )
    m15_manifest.update({
        "parent_manifest_sha256": m1_manifest_sha,
        "parent_data_sha256": sha256_file(m1_data),
    })
    m15_manifest_path.write_text(json.dumps(m15_manifest), encoding="utf-8")

    bundle_path = tmp_path / "bundle.json"
    bundle = {
        "schema_version": "forexai.g13.dukascopy_pre_oos_bundle.m15.v1",
        "status": "VERIFIED",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "source": m15_manifest["source"],
        "timezone": "UTC",
        "real_data_only": True,
        "synthetic_data": False,
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "parent_m1": {
            "data_sha256": sha256_file(m1_data),
            "manifest_sha256": sha256_file(m1_manifest_path),
            "rows": len(frame),
        },
        "m15": {
            "data_sha256": sha256_file(m15_data),
            "manifest_sha256": sha256_file(m15_manifest_path),
            "parent_manifest_sha256": sha256_file(m1_manifest_path),
            "parent_data_sha256": sha256_file(m1_data),
            "source_hash": "c" * 64,
            "rows": len(m15),
        },
    }
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    return m1_data, m1_manifest_path, m15_data, m15_manifest_path, bundle_path


def test_validation_run_requires_exact_successful_identity():
    verified = verify_validation_run(
        RUN, expected_run_id=71001,
        expected_workflow_name="ForexAI G13 Validation M15",
        expected_workflow_path=".github/workflows/forexai-g13-validation-m15.yml",
        expected_head_sha="a" * 40,
    )
    assert verified["run_id"] == 71001
    assert verified["head_sha"] == "a" * 40


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("head_sha", "d" * 40, "RUN_SHA_MISMATCH"),
        ("head_branch", "research/test", "RUN_BRANCH_MISMATCH"),
        ("event", "push", "RUN_EVENT_MISMATCH"),
        ("conclusion", "failure", "RUN_NOT_SUCCESSFUL"),
        ("status", "in_progress", "RUN_NOT_COMPLETED"),
        ("id", 71002, "RUN_ID_MISMATCH"),
    ],
)
def test_validation_run_rejects_changed_identity(field: str, value: object, error: str):
    run = dict(RUN)
    run[field] = value
    with pytest.raises(G13LineageError, match=error):
        verify_validation_run(
            run, expected_run_id=71001,
            expected_workflow_name="ForexAI G13 Validation M15",
            expected_workflow_path=".github/workflows/forexai-g13-validation-m15.yml",
            expected_head_sha="a" * 40,
        )


def test_validation_artifact_binds_exact_run_repository_and_sha():
    binding = verify_validation_artifact(
        ARTIFACT, expected_artifact_id=81001,
        expected_artifact_name="g13-validation-m15",
        expected_run_id=71001, expected_branch="main",
        expected_head_sha="a" * 40, expected_repository_id=1328495292,
    )
    assert binding["artifact_id"] == 81001
    assert binding["run_id"] == 71001


@pytest.mark.parametrize(
    ("patch", "error"),
    [
        ({"id": 81002}, "ARTIFACT_ID_MISMATCH"),
        ({"name": "other"}, "ARTIFACT_NAME_MISMATCH"),
        ({"expired": True}, "ARTIFACT_EXPIRED"),
        ({"digest": ""}, "ARTIFACT_DIGEST_MISSING"),
        ({"workflow_run": {**ARTIFACT["workflow_run"], "id": 71002}}, "ARTIFACT_RUN_ID_MISMATCH"),
        ({"workflow_run": {**ARTIFACT["workflow_run"], "head_sha": "d" * 40}}, "ARTIFACT_SHA_MISMATCH"),
        ({"workflow_run": {**ARTIFACT["workflow_run"], "head_branch": "research/test"}}, "ARTIFACT_BRANCH_MISMATCH"),
        ({"workflow_run": {**ARTIFACT["workflow_run"], "repository_id": 17}}, "ARTIFACT_REPOSITORY_MISMATCH"),
    ],
)
def test_validation_artifact_rejects_wrong_run_or_metadata(patch: dict, error: str):
    artifact = dict(ARTIFACT)
    artifact.update(patch)
    with pytest.raises(G13LineageError, match=error):
        verify_validation_artifact(
            artifact, expected_artifact_id=81001,
            expected_artifact_name="g13-validation-m15",
            expected_run_id=71001, expected_branch="main",
            expected_head_sha="a" * 40, expected_repository_id=1328495292,
        )


def test_validation_artifact_archive_bytes_match_github_digest(tmp_path: Path):
    member = tmp_path / "validation.json"
    member.write_text('{"status":"VERIFIED"}', encoding="utf-8")
    archive = tmp_path / "validation-artifact.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.write(member, arcname="artifacts/g13-validation-m15.json")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    binding = {"artifact_id": 81001, "artifact_digest_sha256": digest}
    result = verify_validation_artifact_archive(archive, artifact_binding=binding)
    assert result["archive_sha256"] == digest
    assert result["member_count"] == 1


def test_validation_artifact_archive_rejects_digest_mismatch(tmp_path: Path):
    archive = tmp_path / "validation-artifact.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("report.json", "{}")
    binding = {"artifact_id": 81001, "artifact_digest_sha256": "f" * 64}
    with pytest.raises(G13LineageError, match="ARTIFACT_ARCHIVE_DIGEST_MISMATCH"):
        verify_validation_artifact_archive(archive, artifact_binding=binding)


def test_dukascopy_bundle_rechecks_parent_child_hashes_and_holdout(tmp_path: Path):
    paths = _bundle(tmp_path)
    result = verify_dukascopy_pre_oos_bundle(
        m1_data_path=paths[0], m1_manifest_path=paths[1],
        m15_data_path=paths[2], m15_manifest_path=paths[3],
        bundle_path=paths[4],
    )
    assert result["status"] == "VERIFIED"
    assert result["real_data_only"] is True
    assert result["synthetic_data"] is False
    assert result["oos_loaded"] is False


def test_dukascopy_bundle_rejects_modified_m15_data(tmp_path: Path):
    paths = _bundle(tmp_path)
    paths[2].write_text(paths[2].read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(G13LineageError, match="M15_DATA_HASH_MISMATCH"):
        verify_dukascopy_pre_oos_bundle(
            m1_data_path=paths[0], m1_manifest_path=paths[1],
            m15_data_path=paths[2], m15_manifest_path=paths[3],
            bundle_path=paths[4],
        )


def test_dukascopy_bundle_rejects_parent_manifest_substitution(tmp_path: Path):
    paths = _bundle(tmp_path)
    parent = json.loads(paths[1].read_text(encoding="utf-8"))
    parent["source_hash"] = "d" * 64
    paths[1].write_text(json.dumps(parent), encoding="utf-8")
    with pytest.raises(G13LineageError, match="PARENT_MANIFEST_HASH_MISMATCH"):
        verify_dukascopy_pre_oos_bundle(
            m1_data_path=paths[0], m1_manifest_path=paths[1],
            m15_data_path=paths[2], m15_manifest_path=paths[3],
            bundle_path=paths[4],
        )


def test_validation_handoff_must_bind_run_and_validation_report(tmp_path: Path):
    paths = _bundle(tmp_path)
    bundle_binding = verify_dukascopy_pre_oos_bundle(
        m1_data_path=paths[0], m1_manifest_path=paths[1],
        m15_data_path=paths[2], m15_manifest_path=paths[3],
        bundle_path=paths[4],
    )
    report_path = tmp_path / "validation.json"
    handoff_path = tmp_path / "handoff.json"
    report = {
        "real_data_only": True, "data_sha256": sha256_file(paths[2]),
        "symbol": "EURUSD", "timeframe": "M15",
        "oos_evaluated": False, "champion": None, "validation_qualified_count": 1,
        "candidates": [{**_candidate(), "validation_pass": True}],
    }
    report_path.write_text(json.dumps(report), encoding="utf-8")
    report_sha = sha256_file(report_path)
    handoff = {
        "schema_version": "forexai.g13.candidate_handoff.v2",
        "source_validation_sha256": report_sha,
        "source_validation_run_id": 71001,
        "source_validation_head_sha": "a" * 40,
        "source_data_sha256": bundle_binding["m15_data_sha256"],
        "source_manifest_sha256": bundle_binding["m15_manifest_sha256"],
        "source_bundle_sha256": bundle_binding["bundle_sha256"],
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "handoff_policy": {
            "parameters_are_frozen": True, "oos_optimization_disabled": True,
            "validation_must_approve": True, "robustness_may_not_select": True,
        },
        "candidates": [_candidate()],
    }
    handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
    run_binding = verify_validation_run(
        RUN, expected_run_id=71001,
        expected_workflow_name="ForexAI G13 Validation M15",
        expected_workflow_path=".github/workflows/forexai-g13-validation-m15.yml",
        expected_head_sha="a" * 40,
    )
    artifact_binding = verify_validation_artifact(
        ARTIFACT, expected_artifact_id=81001,
        expected_artifact_name="g13-validation-m15",
        expected_run_id=71001, expected_branch="main",
        expected_head_sha="a" * 40, expected_repository_id=1328495292,
    )
    envelope = build_validation_lineage_envelope(
        run_binding=run_binding, artifact_binding=artifact_binding,
        bundle_binding=bundle_binding,
        validation_report_path=report_path, handoff_path=handoff_path,
    )
    assert envelope["status"] == "VERIFIED"
    assert envelope["source_artifact"]["artifact_id"] == 81001
    assert envelope["source_validation"]["run_id"] == 71001
    assert envelope["promotion_allowed"] is False


def test_lineage_envelope_rejects_artifact_from_another_run(tmp_path: Path):
    paths = _bundle(tmp_path)
    bundle_binding = verify_dukascopy_pre_oos_bundle(
        m1_data_path=paths[0], m1_manifest_path=paths[1],
        m15_data_path=paths[2], m15_manifest_path=paths[3],
        bundle_path=paths[4],
    )
    report_path = tmp_path / "validation.json"
    handoff_path = tmp_path / "handoff.json"
    candidate_params = {
        "atr_mult": 1.0, "min_delta": 0.0003, "pivot": 3,
        "rr": 1.5, "rsi_high": 70, "rsi_low": 30, "side": "short",
    }
    config = hashlib.sha256(
        json.dumps(candidate_params, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    report = {
        "real_data_only": True, "data_sha256": sha256_file(paths[2]),
        "symbol": "EURUSD", "timeframe": "M15",
        "oos_evaluated": False, "champion": None, "validation_qualified_count": 1,
        "candidates": [{"candidate_id": 7, "params": candidate_params, "validation_pass": True}],
    }
    report_path.write_text(json.dumps(report), encoding="utf-8")
    handoff = {
        "schema_version": "forexai.g13.candidate_handoff.v2",
        "source_validation_sha256": sha256_file(report_path),
        "source_validation_run_id": 71001,
        "source_validation_head_sha": "a" * 40,
        "source_data_sha256": bundle_binding["m15_data_sha256"],
        "source_manifest_sha256": bundle_binding["m15_manifest_sha256"],
        "source_bundle_sha256": bundle_binding["bundle_sha256"],
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "handoff_policy": {
            "parameters_are_frozen": True, "oos_optimization_disabled": True,
            "validation_must_approve": True, "robustness_may_not_select": True,
        },
        "candidates": [{"candidate_id": 7, "params": candidate_params, "config_hash": config}],
    }
    handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
    run_binding = {
        "run_id": 71001, "head_sha": "a" * 40, "branch": "main",
    }
    artifact_binding = {
        "artifact_id": 81002, "run_id": 71002,
        "head_sha": "a" * 40, "branch": "main",
    }
    with pytest.raises(G13LineageError, match="ENVELOPE_ARTIFACT_RUN_MISMATCH"):
        build_validation_lineage_envelope(
            run_binding=run_binding, artifact_binding=artifact_binding,
            bundle_binding=bundle_binding,
            validation_report_path=report_path, handoff_path=handoff_path,
        )


def test_handoff_from_another_validation_run_is_rejected(tmp_path: Path):
    paths = _bundle(tmp_path)
    bundle_binding = verify_dukascopy_pre_oos_bundle(
        m1_data_path=paths[0], m1_manifest_path=paths[1],
        m15_data_path=paths[2], m15_manifest_path=paths[3],
        bundle_path=paths[4],
    )
    report_path = tmp_path / "validation.json"
    handoff_path = tmp_path / "handoff.json"
    report_path.write_text(json.dumps({
        "real_data_only": True, "data_sha256": sha256_file(paths[2]),
        "symbol": "EURUSD", "timeframe": "M15",
        "oos_evaluated": False, "champion": None, "validation_qualified_count": 1,
        "candidates": [{**_candidate(), "validation_pass": True}],
    }), encoding="utf-8")
    handoff = {
        "schema_version": "forexai.g13.candidate_handoff.v2",
        "source_validation_sha256": sha256_file(report_path),
        "source_validation_run_id": 34559825574,
        "source_validation_head_sha": "a" * 40,
        "source_data_sha256": bundle_binding["m15_data_sha256"],
        "source_manifest_sha256": bundle_binding["m15_manifest_sha256"],
        "source_bundle_sha256": bundle_binding["bundle_sha256"],
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "handoff_policy": {
            "parameters_are_frozen": True, "oos_optimization_disabled": True,
            "validation_must_approve": True, "robustness_may_not_select": True,
        },
        "candidates": [{"candidate_id": 7}],
    }
    handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
    run_binding = verify_validation_run(
        RUN, expected_run_id=71001,
        expected_workflow_name="ForexAI G13 Validation M15",
        expected_workflow_path=".github/workflows/forexai-g13-validation-m15.yml",
        expected_head_sha="a" * 40,
    )
    artifact_binding = verify_validation_artifact(
        ARTIFACT, expected_artifact_id=81001,
        expected_artifact_name="g13-validation-m15",
        expected_run_id=71001, expected_branch="main",
        expected_head_sha="a" * 40, expected_repository_id=1328495292,
    )
    with pytest.raises(G13LineageError, match="HANDOFF_RUN_ID_MISMATCH"):
        build_validation_lineage_envelope(
            run_binding=run_binding, artifact_binding=artifact_binding,
            bundle_binding=bundle_binding,
            validation_report_path=report_path, handoff_path=handoff_path,
        )
