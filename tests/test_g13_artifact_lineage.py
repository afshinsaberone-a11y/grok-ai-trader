from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from research.real_data.g13_artifact_lineage import (
    G13ArtifactLineageError,
    verify_artifact_zip,
    verify_validation_handoff,
)


def _fixture(tmp_path: Path):
    params = {"pivot": 3, "side": "short"}
    config = hashlib.sha256(json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    data = {
        "status": "VERIFIED",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "source": "Dukascopy JETTA v1 BID M1 -> M15",
        "synthetic_data": False,
        "dataset_sha256": "a" * 64,
        "manifest_sha256": "b" * 64,
        "source_hash": "c" * 64,
        "parent_manifest_sha256": "d" * 64,
        "parent_data_sha256": "e" * 64,
    }
    validation = {
        "schema": "forexai.g13.validation_m15.v1",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "real_data_only": True,
        "oos_evaluated": False,
        "source_validation_run_id": 123,
        "data_provenance": data,
        "candidates": [{"candidate_id": 5, "params": params, "validation_pass": True}],
    }
    validation_path = tmp_path / "g13-validation-m15.json"
    validation_path.write_text(json.dumps(validation, sort_keys=True), encoding="utf-8")
    handoff = {
        "schema_version": "forexai.g13.candidate_handoff.frozen.v1",
        "research_symbol": "EURUSD",
        "research_timeframe": "M15",
        "source_validation_run_id": 123,
        "source_validation_sha256": hashlib.sha256(validation_path.read_bytes()).hexdigest(),
        "data_provenance": data,
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "handoff_policy": {
            "validation_must_approve": True,
            "robustness_may_not_select": True,
            "parameters_are_frozen": True,
            "oos_optimization_disabled": True,
        },
        "candidates": [{"candidate_id": 5, "params": params, "config_hash": config}],
    }
    handoff_path = tmp_path / "g13-candidate-handoff-m15.json"
    handoff_path.write_text(json.dumps(handoff, sort_keys=True), encoding="utf-8")
    return validation_path, handoff_path


def test_validation_handoff_is_bound_to_exact_report_and_run(tmp_path: Path):
    validation, handoff = _fixture(tmp_path)
    result = verify_validation_handoff(validation, handoff, expected_run_id=123)
    assert result["validation_run_id"] == 123
    assert result["candidate_ids"] == [5]
    assert result["data_provenance"]["status"] == "VERIFIED"


@pytest.mark.parametrize("expected_run_id", [122, 0, -1])
def test_validation_handoff_rejects_wrong_run_id(tmp_path: Path, expected_run_id: int):
    validation, handoff = _fixture(tmp_path)
    with pytest.raises(G13ArtifactLineageError):
        verify_validation_handoff(validation, handoff, expected_run_id=expected_run_id)


def test_validation_handoff_rejects_tampered_report_bytes(tmp_path: Path):
    validation, handoff = _fixture(tmp_path)
    validation.write_text(validation.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(G13ArtifactLineageError, match="VALIDATION_SHA256_MISMATCH"):
        verify_validation_handoff(validation, handoff, expected_run_id=123)


def test_validation_handoff_rejects_candidate_config_mismatch(tmp_path: Path):
    validation, handoff = _fixture(tmp_path)
    value = json.loads(handoff.read_text(encoding="utf-8"))
    value["candidates"][0]["params"]["rr"] = 9
    handoff.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(G13ArtifactLineageError, match="CANDIDATE_CONFIG_MISMATCH"):
        verify_validation_handoff(validation, handoff, expected_run_id=123)


def test_artifact_zip_digest_must_match_actual_bytes(tmp_path: Path):
    archive = tmp_path / "artifact.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("proof.txt", "immutable")
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert verify_artifact_zip(archive, "sha256:" + actual) == actual
    with pytest.raises(G13ArtifactLineageError, match="ZIP_DIGEST_MISMATCH"):
        verify_artifact_zip(archive, "sha256:" + "0" * 64)
