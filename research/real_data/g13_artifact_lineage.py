"""Fail-closed verification of exact GitHub Actions G13 validation artifacts.

This module contains provenance checks only. It does not download market data,
run a strategy, alter G13 gates, or authorize OOS/Promotion/trading.
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from research.real_data.validator import validate_ohlcv


class G13LineageError(RuntimeError):
    """Raised when a G13 Validation run, artifact, or dataset lineage is untrusted."""


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise G13LineageError(code)


def _sha256(value: object, code: str) -> str:
    text = str(value or "").lower()
    _require(
        len(text) == 64 and all(ch in "0123456789abcdef" for ch in text),
        code,
    )
    return text


def _file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc(value: object, code: str) -> datetime:
    try:
        text = str(value).replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        _require(parsed.tzinfo is not None, code)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError) as exc:
        raise G13LineageError(code) from exc


def verify_validation_run(
    run: dict[str, Any],
    *,
    expected_run_id: int,
    expected_workflow_name: str,
    expected_workflow_path: str,
    expected_head_sha: str,
    expected_branch: str = "main",
    expected_event: str = "workflow_dispatch",
) -> dict[str, Any]:
    """Verify the completed successful Validation run is the exact expected run."""
    expected_sha = str(expected_head_sha).lower()
    _require(len(expected_sha) == 40 and all(c in "0123456789abcdef" for c in expected_sha),
             "G13_LINEAGE_EXPECTED_SHA_INVALID")
    _require(int(run.get("id", -1)) == int(expected_run_id), "G13_LINEAGE_RUN_ID_MISMATCH")
    _require(run.get("name") == expected_workflow_name, "G13_LINEAGE_RUN_NAME_MISMATCH")
    _require(run.get("path") == expected_workflow_path, "G13_LINEAGE_RUN_PATH_MISMATCH")
    _require(run.get("head_branch") == expected_branch, "G13_LINEAGE_RUN_BRANCH_MISMATCH")
    _require(str(run.get("head_sha", "")).lower() == expected_sha, "G13_LINEAGE_RUN_SHA_MISMATCH")
    _require(run.get("event") == expected_event, "G13_LINEAGE_RUN_EVENT_MISMATCH")
    _require(run.get("status") == "completed", "G13_LINEAGE_RUN_NOT_COMPLETED")
    _require(run.get("conclusion") == "success", "G13_LINEAGE_RUN_NOT_SUCCESSFUL")
    return {
        "run_id": int(run["id"]),
        "workflow_name": run["name"],
        "workflow_path": run["path"],
        "branch": run["head_branch"],
        "head_sha": expected_sha,
        "event": run["event"],
        "status": run["status"],
        "conclusion": run["conclusion"],
    }


def verify_validation_artifact(
    artifact: dict[str, Any],
    *,
    expected_artifact_id: int,
    expected_artifact_name: str,
    expected_run_id: int,
    expected_branch: str,
    expected_head_sha: str,
    expected_repository_id: int,
) -> dict[str, Any]:
    """Bind a GitHub artifact to one exact Validation run, branch, and commit."""
    _require(int(artifact.get("id", -1)) == int(expected_artifact_id),
             "G13_LINEAGE_ARTIFACT_ID_MISMATCH")
    _require(artifact.get("name") == expected_artifact_name,
             "G13_LINEAGE_ARTIFACT_NAME_MISMATCH")
    _require(artifact.get("expired") is False, "G13_LINEAGE_ARTIFACT_EXPIRED")
    _require(int(artifact.get("size_in_bytes", 0)) > 0, "G13_LINEAGE_ARTIFACT_EMPTY")
    digest = str(artifact.get("digest", ""))
    _require(digest.startswith("sha256:"), "G13_LINEAGE_ARTIFACT_DIGEST_MISSING")
    artifact_sha = _sha256(digest.split(":", 1)[1], "G13_LINEAGE_ARTIFACT_DIGEST_INVALID")

    source_run = artifact.get("workflow_run")
    _require(isinstance(source_run, dict), "G13_LINEAGE_ARTIFACT_RUN_BINDING_MISSING")
    _require(int(source_run.get("id", -1)) == int(expected_run_id),
             "G13_LINEAGE_ARTIFACT_RUN_ID_MISMATCH")
    _require(source_run.get("head_branch") == expected_branch,
             "G13_LINEAGE_ARTIFACT_BRANCH_MISMATCH")
    _require(str(source_run.get("head_sha", "")).lower() == str(expected_head_sha).lower(),
             "G13_LINEAGE_ARTIFACT_SHA_MISMATCH")
    _require(int(source_run.get("repository_id", -1)) == int(expected_repository_id),
             "G13_LINEAGE_ARTIFACT_REPOSITORY_MISMATCH")
    _require(int(source_run.get("head_repository_id", -1)) == int(expected_repository_id),
             "G13_LINEAGE_ARTIFACT_HEAD_REPOSITORY_MISMATCH")
    return {
        "artifact_id": int(artifact["id"]),
        "artifact_name": artifact["name"],
        "artifact_digest_sha256": artifact_sha,
        "size_in_bytes": int(artifact["size_in_bytes"]),
        "run_id": int(source_run["id"]),
        "branch": source_run["head_branch"],
        "head_sha": str(source_run["head_sha"]).lower(),
        "repository_id": int(source_run["repository_id"]),
    }


def verify_validation_artifact_archive(
    archive_path: str | Path,
    *,
    artifact_binding: dict[str, Any],
) -> dict[str, Any]:
    """Verify downloaded ZIP bytes against GitHub's artifact digest metadata."""
    archive = Path(archive_path)
    _require(archive.is_file() and archive.stat().st_size > 0,
             "G13_LINEAGE_ARTIFACT_ARCHIVE_MISSING")
    expected = _sha256(
        artifact_binding.get("artifact_digest_sha256"),
        "G13_LINEAGE_ARTIFACT_ARCHIVE_EXPECTED_DIGEST_INVALID",
    )
    actual = _file_sha256(archive)
    _require(actual == expected, "G13_LINEAGE_ARTIFACT_ARCHIVE_DIGEST_MISMATCH")
    try:
        with zipfile.ZipFile(archive) as zipped:
            _require(zipped.testzip() is None, "G13_LINEAGE_ARTIFACT_ARCHIVE_CORRUPT")
            members = zipped.namelist()
            _require(bool(members), "G13_LINEAGE_ARTIFACT_ARCHIVE_EMPTY")
    except (OSError, zipfile.BadZipFile) as exc:
        raise G13LineageError("G13_LINEAGE_ARTIFACT_ARCHIVE_INVALID_ZIP") from exc
    return {
        "archive_sha256": actual,
        "artifact_id": int(artifact_binding["artifact_id"]),
        "artifact_digest_sha256": expected,
        "member_count": len(members),
        "size_in_bytes": archive.stat().st_size,
    }


def verify_dukascopy_pre_oos_bundle(
    *,
    m1_data_path: str | Path,
    m1_manifest_path: str | Path,
    m15_data_path: str | Path,
    m15_manifest_path: str | Path,
    bundle_path: str | Path,
) -> dict[str, Any]:
    """Recheck M1→M15 byte hashes, parent links, source, and 2026 exclusion."""
    m1_data = Path(m1_data_path)
    m1_manifest_file = Path(m1_manifest_path)
    m15_data = Path(m15_data_path)
    m15_manifest_file = Path(m15_manifest_path)
    bundle_file = Path(bundle_path)
    for path in (m1_data, m1_manifest_file, m15_data, m15_manifest_file, bundle_file):
        _require(path.is_file() and path.stat().st_size > 0, "G13_LINEAGE_BUNDLE_FILE_MISSING")

    m1_manifest = json.loads(m1_manifest_file.read_text(encoding="utf-8"))
    m15_manifest = json.loads(m15_manifest_file.read_text(encoding="utf-8"))
    bundle = json.loads(bundle_file.read_text(encoding="utf-8"))

    _require(m1_manifest.get("symbol") == "EURUSD" and m1_manifest.get("timeframe") == "M1",
             "G13_LINEAGE_M1_MANIFEST_SCOPE_MISMATCH")
    _require(m15_manifest.get("symbol") == "EURUSD" and m15_manifest.get("timeframe") == "M15",
             "G13_LINEAGE_M15_MANIFEST_SCOPE_MISMATCH")
    for label, manifest in (("M1", m1_manifest), ("M15", m15_manifest)):
        _require(manifest.get("quality_status") == "PASS", f"G13_LINEAGE_{label}_QUALITY_NOT_PASS")
        _require(manifest.get("timezone") == "UTC", f"G13_LINEAGE_{label}_TIMEZONE_NOT_UTC")
        _require("Dukascopy" in str(manifest.get("source", "")),
                 f"G13_LINEAGE_{label}_SOURCE_NOT_DUKASCOPY")

    m1_data_sha = _file_sha256(m1_data)
    m1_manifest_sha = _file_sha256(m1_manifest_file)
    m15_data_sha = _file_sha256(m15_data)
    m15_manifest_sha = _file_sha256(m15_manifest_file)
    bundle_sha = _file_sha256(bundle_file)

    # Re-validate the actual archived CSV bytes; a matching hash alone does not
    # establish that the manifest's row count and timestamp range describe them.
    m1_frame = pd.read_csv(m1_data)
    m15_frame = pd.read_csv(m15_data)
    _require(not m1_frame.empty and not m15_frame.empty, "G13_LINEAGE_DATASET_EMPTY")
    m1_timestamps = pd.to_datetime(m1_frame["timestamp"], utc=True, errors="raise")
    m15_timestamps = pd.to_datetime(m15_frame["timestamp"], utc=True, errors="raise")
    for label, timestamps in (("M1", m1_timestamps), ("M15", m15_timestamps)):
        _require(timestamps.is_monotonic_increasing and not timestamps.duplicated().any(),
                 f"G13_LINEAGE_{label}_TIMESTAMPS_INVALID")
    m1_quality = validate_ohlcv(
        m1_frame, symbol="EURUSD", timeframe="M1", require_complete_bars=True
    )
    m15_quality = validate_ohlcv(
        m15_frame, symbol="EURUSD", timeframe="M15", require_complete_bars=True
    )
    _require(m1_quality.status == "PASS", "G13_LINEAGE_M1_QUALITY_RECHECK_FAILED")
    _require(m15_quality.status == "PASS", "G13_LINEAGE_M15_QUALITY_RECHECK_FAILED")

    _require(m1_manifest.get("data_sha256") == m1_data_sha, "G13_LINEAGE_M1_DATA_HASH_MISMATCH")
    _require(m15_manifest.get("data_sha256") == m15_data_sha, "G13_LINEAGE_M15_DATA_HASH_MISMATCH")
    _require(m15_manifest.get("parent_manifest_sha256") == m1_manifest_sha,
             "G13_LINEAGE_PARENT_MANIFEST_HASH_MISMATCH")
    _require(m15_manifest.get("parent_data_sha256") == m1_data_sha,
             "G13_LINEAGE_PARENT_DATA_HASH_MISMATCH")

    _require(bundle.get("schema_version") == "forexai.g13.dukascopy_pre_oos_bundle.m15.v1",
             "G13_LINEAGE_BUNDLE_SCHEMA_MISMATCH")
    _require(bundle.get("status") == "VERIFIED", "G13_LINEAGE_BUNDLE_NOT_VERIFIED")
    _require(bundle.get("symbol") == "EURUSD" and bundle.get("timeframe") == "M15",
             "G13_LINEAGE_BUNDLE_SCOPE_MISMATCH")
    _require(bundle.get("timezone") == "UTC", "G13_LINEAGE_BUNDLE_TIMEZONE_NOT_UTC")
    _require(bundle.get("real_data_only") is True and bundle.get("synthetic_data") is False,
             "G13_LINEAGE_BUNDLE_SYNTHETIC_OR_UNVERIFIED")
    _require(bundle.get("oos_policy") == {"loaded": False, "status": "HELD_OUT"},
             "G13_LINEAGE_BUNDLE_OOS_POLICY_FAIL")

    parent = bundle.get("parent_m1", {})
    child = bundle.get("m15", {})
    _require(parent.get("data_sha256") == m1_data_sha, "G13_LINEAGE_BUNDLE_M1_DATA_HASH_MISMATCH")
    _require(parent.get("manifest_sha256") == m1_manifest_sha,
             "G13_LINEAGE_BUNDLE_M1_MANIFEST_HASH_MISMATCH")
    _require(child.get("data_sha256") == m15_data_sha, "G13_LINEAGE_BUNDLE_M15_DATA_HASH_MISMATCH")
    _require(child.get("manifest_sha256") == m15_manifest_sha,
             "G13_LINEAGE_BUNDLE_M15_MANIFEST_HASH_MISMATCH")
    _require(child.get("parent_manifest_sha256") == m1_manifest_sha,
             "G13_LINEAGE_BUNDLE_PARENT_MANIFEST_MISMATCH")
    _require(child.get("parent_data_sha256") == m1_data_sha,
             "G13_LINEAGE_BUNDLE_PARENT_DATA_MISMATCH")
    _require(int(parent.get("rows", -1)) == int(m1_manifest.get("rows", -2)),
             "G13_LINEAGE_BUNDLE_M1_ROWS_MISMATCH")
    _require(int(child.get("rows", -1)) == int(m15_manifest.get("rows", -2)),
             "G13_LINEAGE_BUNDLE_M15_ROWS_MISMATCH")

    discovery_start = datetime(2022, 1, 1, tzinfo=timezone.utc)
    oos_start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for label, manifest in (("M1", m1_manifest), ("M15", m15_manifest)):
        start = _utc(manifest.get("start"), f"G13_LINEAGE_{label}_START_INVALID")
        end = _utc(manifest.get("end"), f"G13_LINEAGE_{label}_END_INVALID")
        _require(start >= discovery_start and end < oos_start,
                 f"G13_LINEAGE_{label}_OOS_BOUNDARY_FAIL")
        _require(int(manifest.get("rows", 0)) > 0, f"G13_LINEAGE_{label}_ROWS_INVALID")
        timestamps = m1_timestamps if label == "M1" else m15_timestamps
        _require(int(manifest.get("rows", -1)) == len(timestamps),
                 f"G13_LINEAGE_{label}_ROW_COUNT_MISMATCH")
        _require(start == timestamps.min().to_pydatetime().astimezone(timezone.utc)
                 and end == timestamps.max().to_pydatetime().astimezone(timezone.utc),
                 f"G13_LINEAGE_{label}_TIME_RANGE_MISMATCH")

    _require(m15_manifest.get("parent_source") == m1_manifest.get("source")
             or child.get("source_hash") == m1_manifest.get("source_hash"),
             "G13_LINEAGE_PARENT_SOURCE_MISMATCH")

    return {
        "status": "VERIFIED",
        "m1_data_sha256": m1_data_sha,
        "m1_manifest_sha256": m1_manifest_sha,
        "m15_data_sha256": m15_data_sha,
        "m15_manifest_sha256": m15_manifest_sha,
        "bundle_sha256": bundle_sha,
        "source_hash": str(m15_manifest.get("source_hash", "")),
        "m1_rows": int(m1_manifest["rows"]),
        "m15_rows": int(m15_manifest["rows"]),
        "m1_start": m1_manifest["start"],
        "m1_end": m1_manifest["end"],
        "m15_start": m15_manifest["start"],
        "m15_end": m15_manifest["end"],
        "source": m15_manifest["source"],
        "timezone": "UTC",
        "real_data_only": True,
        "synthetic_data": False,
        "oos_loaded": False,
    }


def _canonical_config_hash(params: dict[str, Any]) -> str:
    raw = json.dumps(params, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_validation_lineage_envelope(
    *,
    run_binding: dict[str, Any],
    artifact_binding: dict[str, Any],
    bundle_binding: dict[str, Any],
    validation_report_path: str | Path,
    handoff_path: str | Path,
) -> dict[str, Any]:
    """Bind the frozen handoff to the report, run, artifact and real-data bundle."""
    _require(int(artifact_binding.get("run_id", -1)) == int(run_binding.get("run_id", -2)),
             "G13_LINEAGE_ENVELOPE_ARTIFACT_RUN_MISMATCH")
    _require(artifact_binding.get("branch") == run_binding.get("branch"),
             "G13_LINEAGE_ENVELOPE_ARTIFACT_BRANCH_MISMATCH")
    _require(str(artifact_binding.get("head_sha", "")).lower()
             == str(run_binding.get("head_sha", "")).lower(),
             "G13_LINEAGE_ENVELOPE_ARTIFACT_SHA_MISMATCH")
    report_path = Path(validation_report_path)
    handoff_file = Path(handoff_path)
    _require(report_path.is_file() and handoff_file.is_file(),
             "G13_LINEAGE_VALIDATION_OUTPUT_MISSING")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    handoff = json.loads(handoff_file.read_text(encoding="utf-8"))
    report_sha = _file_sha256(report_path)
    handoff_sha = _file_sha256(handoff_file)
    _require(report.get("data_sha256") == bundle_binding["m15_data_sha256"],
             "G13_LINEAGE_VALIDATION_DATA_HASH_MISMATCH")

    _require(report.get("real_data_only") is True, "G13_LINEAGE_VALIDATION_NOT_REAL_DATA")
    _require(report.get("symbol") == "EURUSD" and report.get("timeframe") == "M15",
             "G13_LINEAGE_VALIDATION_SCOPE_MISMATCH")
    _require(report.get("oos_evaluated") is False and report.get("champion") is None,
             "G13_LINEAGE_VALIDATION_OOS_OR_CHAMPION_PRESENT")
    _require(handoff.get("schema_version") == "forexai.g13.candidate_handoff.v2",
             "G13_LINEAGE_HANDOFF_SCHEMA_MISMATCH")
    _require(handoff.get("source_validation_sha256") == report_sha,
             "G13_LINEAGE_HANDOFF_VALIDATION_HASH_MISMATCH")
    _require(int(handoff.get("source_validation_run_id", -1)) == int(run_binding["run_id"]),
             "G13_LINEAGE_HANDOFF_RUN_ID_MISMATCH")
    _require(str(handoff.get("source_validation_head_sha", "")).lower() == run_binding["head_sha"],
             "G13_LINEAGE_HANDOFF_HEAD_SHA_MISMATCH")
    _require(handoff.get("source_data_sha256") == bundle_binding["m15_data_sha256"],
             "G13_LINEAGE_HANDOFF_DATA_HASH_MISMATCH")
    _require(handoff.get("source_manifest_sha256") == bundle_binding["m15_manifest_sha256"],
             "G13_LINEAGE_HANDOFF_MANIFEST_HASH_MISMATCH")
    _require(handoff.get("source_bundle_sha256") == bundle_binding["bundle_sha256"],
             "G13_LINEAGE_HANDOFF_BUNDLE_HASH_MISMATCH")
    _require(handoff.get("oos_policy") == {"loaded": False, "status": "HELD_OUT"},
             "G13_LINEAGE_HANDOFF_OOS_POLICY_FAIL")
    policy = handoff.get("handoff_policy", {})
    _require(policy.get("parameters_are_frozen") is True
             and policy.get("oos_optimization_disabled") is True
             and policy.get("validation_must_approve") is True
             and policy.get("robustness_may_not_select") is True,
             "G13_LINEAGE_HANDOFF_POLICY_FAIL")
    candidates = handoff.get("candidates")
    _require(isinstance(candidates, list)
             and len(candidates) == int(report.get("validation_qualified_count", -1)),
             "G13_LINEAGE_HANDOFF_CANDIDATE_COUNT_MISMATCH")
    report_candidates = [
        item for item in report.get("candidates", [])
        if item.get("validation_pass") is True
    ]
    _require(len(report_candidates) == len(candidates),
             "G13_LINEAGE_VALIDATION_CANDIDATE_COUNT_MISMATCH")
    report_by_id = {int(item["candidate_id"]): item for item in report_candidates}
    candidate_ids = [int(item.get("candidate_id", -1)) for item in candidates]
    _require(len(set(candidate_ids)) == len(candidate_ids) and all(x > 0 for x in candidate_ids),
             "G13_LINEAGE_HANDOFF_CANDIDATE_IDS_INVALID")
    report_candidate_ids = [int(item["candidate_id"]) for item in report_candidates]
    _require(candidate_ids == report_candidate_ids,
             "G13_LINEAGE_HANDOFF_CANDIDATE_ORDER_MISMATCH")
    for item in candidates:
        candidate_id = int(item["candidate_id"])
        source = report_by_id.get(candidate_id)
        _require(source is not None, "G13_LINEAGE_HANDOFF_CANDIDATE_NOT_IN_VALIDATION")
        params = item.get("params")
        _require(isinstance(params, dict) and params == source.get("params"),
                 "G13_LINEAGE_HANDOFF_PARAMS_MISMATCH")
        config_hash = _sha256(item.get("config_hash"), "G13_LINEAGE_CONFIG_HASH_INVALID")
        _require(config_hash == _canonical_config_hash(params),
                 "G13_LINEAGE_HANDOFF_CONFIG_HASH_MISMATCH")
        _require(item.get("validation_pass") is True,
                 "G13_LINEAGE_HANDOFF_CANDIDATE_NOT_VALIDATED")
        _require(item.get("selection_frozen") is True
                 and item.get("oos_optimization_allowed") is False,
                 "G13_LINEAGE_HANDOFF_CANDIDATE_POLICY_FAIL")

    return {
        "schema_version": "forexai.g13.validation_lineage.v1",
        "status": "VERIFIED",
        "source_validation": run_binding,
        "source_artifact": artifact_binding,
        "bundle": bundle_binding,
        "validation_report_sha256": report_sha,
        "handoff_sha256": handoff_sha,
        "candidate_count": len(candidates),
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "promotion_allowed": False,
        "ea_generation_allowed": False,
        "demo_trading_allowed": False,
        "live_trading_allowed": False,
    }
