"""Fail-closed helpers for immutable G13 cross-workflow artifact lineage."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class G13ArtifactLineageError(RuntimeError):
    """Raised when a cross-workflow G13 artifact cannot be bound exactly."""


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_artifact_zip(path: str | Path, expected_digest: str) -> str:
    """Verify the exact downloaded GitHub Actions artifact ZIP bytes."""
    expected = str(expected_digest or "")
    if expected.startswith("sha256:"):
        expected = expected.split(":", 1)[1]
    if len(expected) != 64 or any(char not in "0123456789abcdef" for char in expected.lower()):
        raise G13ArtifactLineageError("G13_ARTIFACT_DIGEST_INVALID")
    actual = sha256_file(path)
    if actual != expected.lower():
        raise G13ArtifactLineageError("G13_ARTIFACT_ZIP_DIGEST_MISMATCH")
    return actual


def _load(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise G13ArtifactLineageError(f"G13_ARTIFACT_JSON_INVALID:{Path(path).name}") from exc
    if not isinstance(value, dict):
        raise G13ArtifactLineageError(f"G13_ARTIFACT_JSON_NOT_OBJECT:{Path(path).name}")
    return value


def _candidate_map(rows: list[dict[str, Any]], *, include_hash: bool) -> dict[int, tuple[str | None, dict[str, Any]]]:
    result: dict[int, tuple[str | None, dict[str, Any]]] = {}
    for row in rows:
        cid = int(row["candidate_id"])
        if cid in result:
            raise G13ArtifactLineageError(f"G13_ARTIFACT_DUPLICATE_CANDIDATE_ID:{cid}")
        params = row.get("params")
        if not isinstance(params, dict):
            raise G13ArtifactLineageError(f"G13_ARTIFACT_CANDIDATE_PARAMS_INVALID:{cid}")
        config_hash = row.get("config_hash") if include_hash else None
        result[cid] = (str(config_hash) if config_hash is not None else None, params)
    return result


def verify_validation_handoff(
    validation_path: str | Path,
    handoff_path: str | Path,
    *,
    expected_run_id: int,
) -> dict[str, Any]:
    """Bind the dynamic handoff to the exact Validation JSON and producer run."""
    if expected_run_id <= 0:
        raise G13ArtifactLineageError("G13_VALIDATION_RUN_ID_INVALID")

    validation = _load(validation_path)
    handoff = _load(handoff_path)
    if validation.get("schema") != "forexai.g13.validation_m15.v1":
        raise G13ArtifactLineageError("G13_VALIDATION_SCHEMA_MISMATCH")
    if validation.get("symbol") != "EURUSD" or validation.get("timeframe") != "M15":
        raise G13ArtifactLineageError("G13_VALIDATION_SCOPE_MISMATCH")
    if validation.get("real_data_only") is not True or validation.get("oos_evaluated") is not False:
        raise G13ArtifactLineageError("G13_VALIDATION_POLICY_MISMATCH")
    if validation.get("source_validation_run_id") != expected_run_id:
        raise G13ArtifactLineageError("G13_VALIDATION_REPORT_RUN_ID_MISMATCH")

    if handoff.get("schema_version") != "forexai.g13.candidate_handoff.frozen.v1":
        raise G13ArtifactLineageError("G13_HANDOFF_SCHEMA_MISMATCH")
    if handoff.get("research_symbol") != "EURUSD" or handoff.get("research_timeframe") != "M15":
        raise G13ArtifactLineageError("G13_HANDOFF_SCOPE_MISMATCH")
    if handoff.get("source_validation_run_id") != expected_run_id:
        raise G13ArtifactLineageError("G13_HANDOFF_RUN_ID_MISMATCH")
    if handoff.get("source_validation_sha256") != sha256_file(validation_path):
        raise G13ArtifactLineageError("G13_HANDOFF_VALIDATION_SHA256_MISMATCH")
    if handoff.get("oos_policy") != {"loaded": False, "status": "HELD_OUT"}:
        raise G13ArtifactLineageError("G13_HANDOFF_OOS_POLICY_MISMATCH")
    policy = handoff.get("handoff_policy", {})
    for key in ("validation_must_approve", "robustness_may_not_select", "parameters_are_frozen", "oos_optimization_disabled"):
        if policy.get(key) is not True:
            raise G13ArtifactLineageError(f"G13_HANDOFF_POLICY_MISMATCH:{key}")

    data = validation.get("data_provenance")
    if not isinstance(data, dict) or data.get("status") != "VERIFIED":
        raise G13ArtifactLineageError("G13_VALIDATION_DATA_PROVENANCE_MISSING")
    if data.get("source") is None or "Dukascopy" not in str(data["source"]):
        raise G13ArtifactLineageError("G13_VALIDATION_DATA_SOURCE_MISMATCH")
    if data.get("synthetic_data") is not False:
        raise G13ArtifactLineageError("G13_VALIDATION_SYNTHETIC_DATA_FORBIDDEN")
    for key in ("dataset_sha256", "manifest_sha256", "source_hash", "parent_manifest_sha256", "parent_data_sha256"):
        value = str(data.get(key, ""))
        if len(value) != 64 or any(char not in "0123456789abcdef" for char in value.lower()):
            raise G13ArtifactLineageError(f"G13_VALIDATION_DATA_HASH_INVALID:{key}")
    if handoff.get("data_provenance") != data:
        raise G13ArtifactLineageError("G13_HANDOFF_DATA_PROVENANCE_MISMATCH")

    validation_candidates = _candidate_map(validation.get("candidates", []), include_hash=False)
    handoff_candidates = _candidate_map(handoff.get("candidates", []), include_hash=True)
    if set(validation_candidates) != set(handoff_candidates):
        raise G13ArtifactLineageError("G13_HANDOFF_CANDIDATE_SET_MISMATCH")
    for cid, (validation_hash, validation_params) in validation_candidates.items():
        handoff_hash, handoff_params = handoff_candidates[cid]
        canonical = hashlib.sha256(
            json.dumps(validation_params, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        if validation_params != handoff_params or handoff_hash != canonical:
            raise G13ArtifactLineageError(f"G13_HANDOFF_CANDIDATE_CONFIG_MISMATCH:{cid}")

    return {
        "validation_run_id": expected_run_id,
        "validation_sha256": sha256_file(validation_path),
        "candidate_ids": sorted(validation_candidates),
        "data_provenance": data,
    }
