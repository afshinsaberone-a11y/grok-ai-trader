from __future__ import annotations

import json
from pathlib import Path

import pytest

from research.real_data.source_contract import require_approved_source_contract


def _write_status(path: Path, contract: dict) -> Path:
    path.write_text(
        json.dumps({"schema_version": 1, "contracts": {"HistData.com": contract}}),
        encoding="utf-8",
    )
    return path


def test_histdata_contract_hold_blocks_research(tmp_path: Path):
    path = _write_status(
        tmp_path / "status.json",
        {
            "status": "HOLD",
            "approved_for_research": False,
            "symbols": ["EURUSD"],
            "source_timeframes": ["M1"],
            "derived_timeframes": ["M5"],
            "reason": "seasonal timestamp conflict",
        },
    )
    with pytest.raises(RuntimeError, match="REAL_DATA_SOURCE_CONTRACT_HOLD"):
        require_approved_source_contract(
            path, source="HistData.com", symbol="EURUSD", timeframe="M5"
        )


def test_histdata_contract_requires_verification_evidence(tmp_path: Path):
    path = _write_status(
        tmp_path / "status.json",
        {
            "status": "VERIFIED",
            "approved_for_research": True,
            "symbols": ["EURUSD"],
            "source_timeframes": ["M1"],
            "derived_timeframes": ["M5"],
            "effective_timestamp_timezone": "America/New_York",
            "verified_at_utc": "2026-12-30T00:00:00Z",
            "verification_evidence": [],
        },
    )
    with pytest.raises(RuntimeError, match="REAL_DATA_SOURCE_CONTRACT_VERIFICATION_EVIDENCE_MISSING"):
        require_approved_source_contract(
            path, source="HistData.com", symbol="EURUSD", timeframe="M5"
        )


def test_histdata_contract_passes_only_with_explicit_approval(tmp_path: Path):
    path = _write_status(
        tmp_path / "status.json",
        {
            "status": "VERIFIED",
            "approved_for_research": True,
            "symbols": ["EURUSD"],
            "source_timeframes": ["M1"],
            "derived_timeframes": ["M5"],
            "effective_timestamp_timezone": "America/New_York",
            "verified_at_utc": "2026-12-30T00:00:00Z",
            "verification_evidence": [{"ref": "vendor-confirmation-or-reviewed-evidence"}],
        },
    )
    result = require_approved_source_contract(
        path, source="HistData.com", symbol="EURUSD", timeframe="M5"
    )
    assert result["effective_timestamp_timezone"] == "America/New_York"


def test_histdata_contract_rejects_uncovered_scope(tmp_path: Path):
    path = _write_status(
        tmp_path / "status.json",
        {
            "status": "VERIFIED",
            "approved_for_research": True,
            "symbols": ["EURUSD"],
            "source_timeframes": ["M1"],
            "derived_timeframes": ["M5"],
            "effective_timestamp_timezone": "America/New_York",
            "verified_at_utc": "2026-12-30T00:00:00Z",
            "verification_evidence": [{"ref": "reviewed"}],
        },
    )
    with pytest.raises(RuntimeError, match="REAL_DATA_SOURCE_CONTRACT_SYMBOL_NOT_COVERED"):
        require_approved_source_contract(
            path, source="HistData.com", symbol="XAUUSD", timeframe="M5"
        )
