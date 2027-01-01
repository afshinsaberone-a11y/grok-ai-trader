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


def test_histdata_hold_takes_precedence_over_uncovered_timeframe(tmp_path: Path):
    path = _write_status(
        tmp_path / "status.json",
        {
            "status": "HOLD",
            "approved_for_research": False,
            "symbols": ["EURUSD"],
            "source_timeframes": ["M1"],
            "derived_timeframes": ["M5"],
            "reason": "unresolved seasonal timestamp behavior",
        },
    )
    with pytest.raises(RuntimeError, match="REAL_DATA_SOURCE_CONTRACT_HOLD"):
        require_approved_source_contract(
            path, source="HistData.com", symbol="EURUSD", timeframe="M15"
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



@pytest.mark.parametrize(
    "workflow_name",
    [
        "forexai-g13-validation-m15.yml",
        "forexai-g13-robustness-m15.yml",
    ],
)
def test_g13_histdata_workflows_gate_source_contract_before_download(workflow_name: str):
    workflow = Path(".github/workflows") / workflow_name
    content = workflow.read_text(encoding="utf-8")
    gate = "Enforce HistData source contract approval before G13 data ingestion"
    download = "Download REAL EURUSD M15"
    assert gate in content
    assert content.index(gate) < content.index(download)
    assert "--status-file research/real_data/HISTDATA_TIMEZONE_CONTRACT_STATUS.json" in content
    assert "--source HistData.com --symbol EURUSD --timeframe M15" in content


def test_v25_source_gate_is_stdlib_only_and_distinguishes_hold_from_operational_failure():
    workflow = Path(".github/workflows/cost-aware-adaptive-regime-switch-discovery-v25.yml")
    content = workflow.read_text(encoding="utf-8")
    assert "python research/real_data/source_contract.py" in content
    assert "python -m research.real_data.source_contract" not in content
    assert 'grep -q "REAL_DATA_SOURCE_CONTRACT_HOLD:" "$output_file"' in content
    assert 'exit "$rc"' in content
    assert "No market data was downloaded and no candidate backtest was run." in content


def test_v31_engine_blocks_before_dataset_read_when_source_contract_is_held(tmp_path: Path):
    from research.optimization.cost_aware_liquidity_trap_v31 import main as v31_main

    status = _write_status(
        tmp_path / "status.json",
        {
            "status": "HOLD",
            "approved_for_research": False,
            "symbols": ["EURUSD"],
            "source_timeframes": ["M1"],
            "derived_timeframes": ["M5"],
            "reason": "unresolved seasonal timestamp contract",
        },
    )
    with pytest.raises(RuntimeError, match="REAL_DATA_SOURCE_CONTRACT_HOLD"):
        v31_main(
            [
                "--data", str(tmp_path / "does-not-exist.csv"),
                "--data-manifest", str(tmp_path / "does-not-exist.manifest.json"),
                "--output", str(tmp_path / "should-not-exist.json"),
                "--source-contract-status", str(status),
            ]
        )
