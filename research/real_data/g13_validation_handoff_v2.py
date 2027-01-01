"""Bind the legacy G13 Validation handoff to exact Dukascopy provenance.

The Validation math/candidate order is unchanged. This adapter only upgrades the
handoff envelope after the pre-OOS dataset and its parent hashes are verified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from research.real_data.g13_artifact_lineage import (
    G13LineageError,
    verify_dukascopy_pre_oos_bundle,
)


class G13HandoffV2Error(RuntimeError):
    """Raised when the legacy frozen handoff cannot be safely provenance-bound."""


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise G13HandoffV2Error(code)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_hash(params: dict[str, Any]) -> str:
    payload = json.dumps(
        params, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def build_v2_handoff(
    *,
    validation_report_path: str | Path,
    legacy_handoff_path: str | Path,
    m1_data_path: str | Path,
    m1_manifest_path: str | Path,
    m15_data_path: str | Path,
    m15_manifest_path: str | Path,
    bundle_path: str | Path,
    validation_run_id: int,
    validation_head_sha: str,
    output_path: str | Path,
) -> dict[str, Any]:
    """Upgrade v1 to v2 only after report, candidates and real-data hashes agree."""
    report_file = Path(validation_report_path)
    legacy_file = Path(legacy_handoff_path)
    out_file = Path(output_path)
    for path in (report_file, legacy_file):
        _require(path.is_file() and path.stat().st_size > 0, "G13_HANDOFF_INPUT_MISSING")

    run_id = int(validation_run_id)
    _require(run_id > 0, "G13_HANDOFF_VALIDATION_RUN_ID_INVALID")
    head_sha = str(validation_head_sha).lower()
    _require(
        len(head_sha) == 40 and all(ch in "0123456789abcdef" for ch in head_sha),
        "G13_HANDOFF_VALIDATION_SHA_INVALID",
    )

    report = json.loads(report_file.read_text(encoding="utf-8"))
    legacy = json.loads(legacy_file.read_text(encoding="utf-8"))
    report_sha = _sha256_file(report_file)

    _require(report.get("schema") == "forexai.g13.validation_m15.v1",
             "G13_HANDOFF_VALIDATION_REPORT_SCHEMA_MISMATCH")
    _require(report.get("real_data_only") is True,
             "G13_HANDOFF_VALIDATION_NOT_REAL_DATA")
    _require(report.get("symbol") == "EURUSD" and report.get("timeframe") == "M15",
             "G13_HANDOFF_VALIDATION_SCOPE_MISMATCH")
    _require(report.get("selection_used_2025") is False,
             "G13_HANDOFF_2025_SELECTION_CONTAMINATION")
    _require(report.get("oos_evaluated") is False and report.get("champion") is None,
             "G13_HANDOFF_VALIDATION_OOS_OR_CHAMPION_PRESENT")
    _require(report.get("promotion", {}).get("ea_generation_allowed") is False,
             "G13_HANDOFF_VALIDATION_EA_PERMISSION_FAIL")
    _require(legacy.get("schema_version") == "forexai.g13.candidate_handoff.v1",
             "G13_HANDOFF_LEGACY_SCHEMA_MISMATCH")
    _require(legacy.get("source_validation_sha256") == report_sha,
             "G13_HANDOFF_VALIDATION_REPORT_HASH_MISMATCH")
    _require(int(legacy.get("validation_qualified_count", -1))
             == int(report.get("validation_qualified_count", -2)),
             "G13_HANDOFF_VALIDATION_COUNT_MISMATCH")
    _require(legacy.get("oos_policy") == {"loaded": False, "status": "HELD_OUT"},
             "G13_HANDOFF_LEGACY_OOS_POLICY_FAIL")

    report_candidates = [
        item for item in report.get("candidates", [])
        if item.get("validation_pass") is True
    ]
    frozen_candidates = legacy.get("candidates")
    _require(isinstance(frozen_candidates, list)
             and len(frozen_candidates) == len(report_candidates)
             and len(frozen_candidates) == int(report.get("validation_qualified_count", -1)),
             "G13_HANDOFF_CANDIDATE_COUNT_MISMATCH")
    by_id = {int(item["candidate_id"]): item for item in report_candidates}
    frozen_ids = [int(item.get("candidate_id", -1)) for item in frozen_candidates]
    _require(len(set(frozen_ids)) == len(frozen_ids) and all(x > 0 for x in frozen_ids),
             "G13_HANDOFF_CANDIDATE_IDS_INVALID")
    for item in frozen_candidates:
        cid = int(item["candidate_id"])
        source = by_id.get(cid)
        _require(source is not None, "G13_HANDOFF_CANDIDATE_NOT_IN_REPORT")
        params = item.get("params")
        _require(isinstance(params, dict) and params == source.get("params"),
                 "G13_HANDOFF_CANDIDATE_PARAMS_MISMATCH")
        _require(item.get("validation_pass") is True,
                 "G13_HANDOFF_CANDIDATE_NOT_VALIDATED")
        _require(item.get("config_hash") == _canonical_hash(params),
                 "G13_HANDOFF_CANDIDATE_CONFIG_HASH_MISMATCH")
        _require(item.get("selection_frozen") is True
                 and item.get("oos_optimization_allowed") is False,
                 "G13_HANDOFF_CANDIDATE_POLICY_FAIL")

    report_order = [int(item["candidate_id"]) for item in report_candidates]
    _require(frozen_ids == report_order, "G13_HANDOFF_CANDIDATE_ORDER_MISMATCH")

    try:
        bundle_binding = verify_dukascopy_pre_oos_bundle(
            m1_data_path=m1_data_path,
            m1_manifest_path=m1_manifest_path,
            m15_data_path=m15_data_path,
            m15_manifest_path=m15_manifest_path,
            bundle_path=bundle_path,
        )
    except G13LineageError as exc:
        raise G13HandoffV2Error(f"G13_HANDOFF_DUKASCOPY_BUNDLE_INVALID:{exc}") from exc

    _require(report.get("data_sha256") == bundle_binding["m15_data_sha256"],
             "G13_HANDOFF_VALIDATION_DATA_HASH_MISMATCH")

    policy = legacy.get("handoff_policy", {})
    _require(policy.get("validation_must_approve") is True
             and policy.get("robustness_may_not_select") is True
             and policy.get("parameters_are_frozen") is True
             and policy.get("oos_optimization_disabled") is True,
             "G13_HANDOFF_LEGACY_POLICY_FAIL")

    upgraded = dict(legacy)
    upgraded.update({
        "schema_version": "forexai.g13.candidate_handoff.v2",
        "research_symbol": "EURUSD",
        "research_timeframe": "M15",
        "source_validation_run_id": run_id,
        "source_validation_head_sha": head_sha,
        "source_validation_sha256": report_sha,
        "source_validation_report_file": report_file.name,
        "source_legacy_handoff_sha256": _sha256_file(legacy_file),
        "source_data_sha256": bundle_binding["m15_data_sha256"],
        "source_manifest_sha256": bundle_binding["m15_manifest_sha256"],
        "source_bundle_sha256": bundle_binding["bundle_sha256"],
        "source_bundle_status": "VERIFIED",
        "source": "Dukascopy real EURUSD BID M1 resampled to complete M15",
        "timezone": "UTC",
        "real_data_only": True,
        "synthetic_data": False,
        "discovery_years": [2022, 2023, 2024],
        "validation_year": 2025,
        "oos_year": 2026,
        "oos_policy": {"loaded": False, "status": "HELD_OUT"},
        "candidates": frozen_candidates,
        "handoff_policy": {
            **policy,
            "parameters_are_frozen": True,
            "oos_optimization_disabled": True,
            "validation_must_approve": True,
            "robustness_may_not_select": True,
        },
        "lineage_status": "PENDING_ARTIFACT_BINDING",
        "promotion_allowed": False,
        "ea_generation_allowed": False,
        "demo_trading_allowed": False,
        "live_trading_allowed": False,
    })
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(
        json.dumps(upgraded, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "status": "HANDOFF_V2_READY",
        "validation_run_id": run_id,
        "validation_head_sha": head_sha,
        "validation_report_sha256": report_sha,
        "legacy_handoff_sha256": upgraded["source_legacy_handoff_sha256"],
        "handoff_v2_sha256": _sha256_file(out_file),
        "candidate_count": len(frozen_candidates),
        "source_data_sha256": bundle_binding["m15_data_sha256"],
        "source_manifest_sha256": bundle_binding["m15_manifest_sha256"],
        "source_bundle_sha256": bundle_binding["bundle_sha256"],
        "oos_policy": upgraded["oos_policy"],
        "promotion_allowed": False,
        "ea_generation_allowed": False,
        "demo_trading_allowed": False,
        "live_trading_allowed": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validation-report", required=True, type=Path)
    parser.add_argument("--legacy-handoff", required=True, type=Path)
    parser.add_argument("--m1-data", required=True, type=Path)
    parser.add_argument("--m1-manifest", required=True, type=Path)
    parser.add_argument("--m15-data", required=True, type=Path)
    parser.add_argument("--m15-manifest", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--validation-run-id", required=True, type=int)
    parser.add_argument("--validation-head-sha", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    result = build_v2_handoff(
        validation_report_path=args.validation_report,
        legacy_handoff_path=args.legacy_handoff,
        m1_data_path=args.m1_data,
        m1_manifest_path=args.m1_manifest,
        m15_data_path=args.m15_data,
        m15_manifest_path=args.m15_manifest,
        bundle_path=args.bundle,
        validation_run_id=args.validation_run_id,
        validation_head_sha=args.validation_head_sha,
        output_path=args.output,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
