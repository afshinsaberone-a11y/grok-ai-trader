"""Fail-closed approval gate for external market-data source contracts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def require_approved_source_contract(
    status_path: str | Path,
    *,
    source: str,
    symbol: str,
    timeframe: str,
) -> dict[str, Any]:
    path = Path(status_path)
    if not path.is_file():
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_STATUS_MISSING:{path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_STATUS_INVALID:{path}:{exc}") from exc

    if document.get("schema_version") != 1:
        raise RuntimeError("REAL_DATA_SOURCE_CONTRACT_SCHEMA_UNSUPPORTED")

    contract = document.get("contracts", {}).get(source)
    if not isinstance(contract, dict):
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_NOT_REGISTERED:{source}")

    # A source-level HOLD takes precedence over per-symbol/timeframe scope checks.
    # This ensures every consumer fails closed consistently, including derived
    # timeframes that are not yet listed as approved in the contract registry.
    if contract.get("status") != "VERIFIED" or contract.get("approved_for_research") is not True:
        reason = str(contract.get("reason", "source contract has not been verified"))
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_HOLD:{source}:{reason}")

    if symbol not in contract.get("symbols", []):
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_SYMBOL_NOT_COVERED:{source}:{symbol}")
    supported_timeframes = set(contract.get("source_timeframes", [])) | set(contract.get("derived_timeframes", []))
    if timeframe not in supported_timeframes:
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_TIMEFRAME_NOT_COVERED:{source}:{timeframe}")

    if not contract.get("effective_timestamp_timezone"):
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_TIMEZONE_UNSPECIFIED:{source}")
    if not contract.get("verified_at_utc") or not contract.get("verification_evidence"):
        raise RuntimeError(f"REAL_DATA_SOURCE_CONTRACT_VERIFICATION_EVIDENCE_MISSING:{source}")

    return contract


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-file", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--timeframe", required=True)
    args = parser.parse_args()
    contract = require_approved_source_contract(
        args.status_file,
        source=args.source,
        symbol=args.symbol,
        timeframe=args.timeframe,
    )
    print(
        "REAL_DATA_SOURCE_CONTRACT_VERIFIED",
        args.source,
        args.symbol,
        args.timeframe,
        contract["effective_timestamp_timezone"],
    )


if __name__ == "__main__":
    main()
