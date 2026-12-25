import hashlib
import json
from pathlib import Path

from research.optimization import g13_promotion_gate_m15 as gate


def _good() -> dict:
    return {
        "schema_version": "forexai.g13.promotion_evidence_provenance.m15.v1",
        "target_sha": "target-sha",
        "sources": {
            "validation": {
                "run_id": 1001,
                "workflow_name": "ForexAI G13 Validation M15",
                "workflow_id": 355468598,
                "head_branch": "main",
                "conclusion": "success",
                "head_sha": "target-sha",
                "job_id": 103140078741,
                "job_name": "g13-validation",
                "local_zip_sha256": "a" * 64,
                "artifact": {
                    "artifact_id": 2001,
                    "name": "g13-validation-m15",
                    "digest": "sha256:" + "a" * 64,
                    "expired": False,
                },
            },
            "robustness": {
                "run_id": 1002,
                "workflow_name": "ForexAI G13 Robustness M15",
                "workflow_id": 355473409,
                "head_branch": "main",
                "conclusion": "success",
                "head_sha": "target-sha",
                "job_id": 103514547206,
                "job_name": "g13-robustness",
                "local_zip_sha256": "b" * 64,
                "artifact": {
                    "artifact_id": 2002,
                    "name": "g13-robustness-m15",
                    "digest": "sha256:" + "b" * 64,
                    "expired": False,
                },
            },
            "oos": {
                "run_id": 1003,
                "workflow_name": "ForexAI G13 OOS M15 Current V2",
                "workflow_id": 414876850,
                "head_branch": "main",
                "conclusion": "success",
                "head_sha": "target-sha",
                "job_id": 103516577859,
                "job_name": "G13 2026 OOS M15 Current",
                "local_zip_sha256": "c" * 64,
                "artifact": {
                    "artifact_id": 2003,
                    "name": "g13-oos-m15-2026-current",
                    "digest": "sha256:" + "c" * 64,
                    "expired": False,
                },
            },
        },
    }


def _validation_artifact() -> dict:
    return {
        "schema": "forexai.g13.validation_m15.v1",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "discovery_years": [2022, 2023, 2024],
        "selection_years": [2022, 2023, 2024],
        "validation_year": 2025,
        "oos_year": 2026,
        "oos_evaluated": False,
        "selection_used_2025": False,
        "pre_oos_qualified_count": 16,
        "validation_qualified_count": 16,
        "real_data_only": True,
        "promotion": {
            "validation_pass": True,
            "robustness_required": True,
            "oos_required": True,
            "ea_generation_allowed": False,
        },
        "candidates": [],
    }


def test_valid_provenance_is_accepted():
    gate.validate_provenance(_good(), "target-sha")


def test_wrong_run_id_is_rejected():
    p = _good()
    p["sources"]["oos"]["run_id"] = 0
    try:
        gate.validate_provenance(p, "target-sha")
    except AssertionError:
        return
    raise AssertionError("wrong OOS run id was accepted")


def test_zip_digest_mismatch_is_rejected():
    p = _good()
    p["sources"]["robustness"]["local_zip_sha256"] = "0" * 64
    try:
        gate.validate_provenance(p, "target-sha")
    except AssertionError:
        return
    raise AssertionError("artifact byte digest mismatch was accepted")


def test_expired_artifact_is_rejected():
    p = _good()
    p["sources"]["validation"]["artifact"]["expired"] = True
    try:
        gate.validate_provenance(p, "target-sha")
    except AssertionError:
        return
    raise AssertionError("expired artifact was accepted")


def test_validation_artifact_matching_handoff_is_accepted(tmp_path: Path):
    handoff = {
        "source_validation_sha256": "",
        "candidates": [
            {"candidate_id": 1, "config_hash": gate.canonical_hash({"x": 1}), "params": {"x": 1}},
            {"candidate_id": 2, "config_hash": gate.canonical_hash({"x": 2}), "params": {"x": 2}},
        ],
    }
    validation = _validation_artifact()
    validation["candidates"] = [
        {"candidate_id": 1, "params": {"x": 1}},
        {"candidate_id": 2, "params": {"x": 2}},
    ]
    path = tmp_path / "validation.json"
    path.write_text(json.dumps(validation, sort_keys=True), encoding="utf-8")
    handoff["source_validation_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    gate.validate_validation_artifact(validation, handoff)


def test_validation_artifact_candidate_mismatch_is_rejected(tmp_path: Path):
    handoff = {
        "candidates": [
            {"candidate_id": 1, "config_hash": gate.canonical_hash({"x": 1}), "params": {"x": 1}},
        ]
    }
    validation = _validation_artifact()
    validation["candidates"] = [
        {"candidate_id": 1, "params": {"x": 1, "tampered": True}},
    ]
    path = tmp_path / "validation.json"
    path.write_text(json.dumps(validation, sort_keys=True), encoding="utf-8")
    handoff["source_validation_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        gate.validate_validation_artifact(validation, handoff)
    except AssertionError:
        return
    raise AssertionError("validation artifact candidate mismatch was accepted")


def test_wrong_workflow_id_is_rejected():
    p = _good()
    p["sources"]["oos"]["workflow_id"] = 355468598
    try:
        gate.validate_provenance(p, "target-sha")
    except AssertionError:
        return
    raise AssertionError("wrong producer workflow ID was accepted")


def test_wrong_workflow_identity_is_rejected():
    p = _good()
    p["sources"]["oos"]["workflow_name"] = "ForexAI G13 Validation M15"
    try:
        gate.validate_provenance(p, "target-sha")
    except AssertionError:
        return
    raise AssertionError("wrong producer workflow was accepted")

def test_legacy_oos_workflow_identity_is_rejected():
    p = _good()
    p["sources"]["oos"]["workflow_name"] = "ForexAI G13 OOS M15 Current"
    p["sources"]["oos"]["workflow_id"] = 356162316
    try:
        gate.validate_provenance(p, "target-sha")
    except AssertionError:
        return
    raise AssertionError("legacy OOS workflow identity was accepted")

def test_oos_verified_dataset_provenance_is_accepted():
    gate.validate_oos_data_provenance({
        "data_provenance": {
            "status": "VERIFIED",
            "symbol": "EURUSD",
            "timeframe": "M15",
            "source": "Dukascopy JETTA real M1 -> session-aware M15 resample",
            "synthetic_data": False,
            "dataset_sha256": "a" * 64,
            "manifest_sha256": "b" * 64,
            "source_hash": "c" * 64,
            "parent_manifest_sha256": "d" * 64,
            "parent_data_sha256": "e" * 64,
        }
    })


def test_oos_missing_dataset_manifest_provenance_is_rejected():
    oos = {"data_provenance": {"status": "MISSING_MANIFEST"}}
    try:
        gate.validate_oos_data_provenance(oos)
    except AssertionError:
        return
    raise AssertionError("OOS without verified dataset provenance was accepted")


def test_oos_wrong_dataset_hash_is_rejected():
    oos = {
        "data_provenance": {
            "status": "VERIFIED",
            "symbol": "EURUSD",
            "timeframe": "M15",
            "source": "Dukascopy",
            "synthetic_data": False,
            "dataset_sha256": "not-a-sha256",
            "manifest_sha256": "b" * 64,
            "source_hash": "c" * 64,
            "parent_manifest_sha256": "d" * 64,
            "parent_data_sha256": "e" * 64,
        }
    }
    try:
        gate.validate_oos_data_provenance(oos)
    except AssertionError:
        return
    raise AssertionError("OOS with an invalid dataset hash was accepted")
