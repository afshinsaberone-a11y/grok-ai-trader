#!/usr/bin/env python3
"""Compare every conflicting HistData OHLC variant to real UTC Dukascopy bars.

Diagnostic only. This script never selects a duplicate, changes the ingest
timezone contract, or authorizes market-data use.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from research.real_data.histdata_ingest import fetch_archive, _extract_archive_csv

FIXED_EST = timezone(timedelta(hours=-5), name="EST")
NEW_YORK = ZoneInfo("America/New_York")
FIELDS = ("open", "high", "low", "close")
TOLERANCE = 0.00005  # 0.5 EURUSD pip
FLOAT_EPSILON = 1e-12  # avoid rejecting a boundary match due to binary float representation

TARGETS = {
    7: ["20260705 173100", "20260705 173200", "20260705 173400", "20260705 173500"],
    10: ["20261009 110200", "20261009 110300"],
    11: ["20261113 104100", "20261113 104200"],
}
DUKASCOPY_FILES = {
    7: "eurusd-jul05-2026.csv",
    10: "eurusd-oct09-2026.csv",
    11: "eurusd-nov13-2026.csv",
}


def _histdata_variants(month: int, archive_dir: Path):
    item = fetch_archive(2026, archive_dir, month=month, retries=4, timeout=60)
    _, payload = _extract_archive_csv(item.archive)
    wanted = set(TARGETS[month])
    found = defaultdict(list)
    for line_number, row in enumerate(csv.reader(io.StringIO(payload.decode("utf-8", errors="replace")), delimiter=";"), 1):
        if not row or row[0] not in wanted or len(row) < 6:
            continue
        try:
            values = tuple(float(row[i]) for i in range(1, 5))
        except (ValueError, IndexError):
            continue
        found[row[0]].append({"source_line": line_number, "ohlc": values})
    return found, item.sha256, Path(item.archive)


def _dukascopy_bars(path: Path):
    if not path.is_file():
        raise RuntimeError(f"DUKASCOPY_DUPLICATE_AUDIT_REFERENCE_MISSING:{path}")
    frame = pd.read_csv(path)
    required = {"timestamp", *FIELDS}
    missing = required - set(frame.columns)
    if missing:
        raise RuntimeError(f"DUKASCOPY_DUPLICATE_AUDIT_COLUMNS_MISSING:{sorted(missing)}")
    output = {}
    for row in frame.itertuples(index=False):
        ts = datetime.fromtimestamp(int(row.timestamp) / 1000, tz=timezone.utc)
        output[ts] = tuple(float(getattr(row, field)) for field in FIELDS)
    if not output:
        raise RuntimeError(f"DUKASCOPY_DUPLICATE_AUDIT_EMPTY_REFERENCE:{path}")
    return output, hashlib.sha256(path.read_bytes()).hexdigest()


def _utc_for_mapping(source_timestamp: str, mapping: str) -> datetime:
    local = datetime.strptime(source_timestamp, "%Y%m%d %H%M%S")
    zone = FIXED_EST if mapping == "fixed_est" else NEW_YORK
    return local.replace(tzinfo=zone).astimezone(timezone.utc)




def _within_tolerance(error: float) -> bool:
    return error <= TOLERANCE + FLOAT_EPSILON

def compare_variants(groups, duka_by_month):
    mapping_summaries = {
        "fixed_est": {"variants_with_reference": 0, "no_reference_variants": 0, "exact_variants": 0, "within_0_5pip_variants": 0},
        "america_new_york": {"variants_with_reference": 0, "no_reference_variants": 0, "exact_variants": 0, "within_0_5pip_variants": 0},
    }
    output_groups = []
    for month in sorted(TARGETS):
        duka = duka_by_month[month]
        for source_timestamp in TARGETS[month]:
            variants = groups[month].get(source_timestamp, [])
            group = {
                "month_archive": f"2026-{month:02d}",
                "source_timestamp": source_timestamp,
                "variant_count": len(variants),
                "mappings": {},
            }
            for mapping in ("fixed_est", "america_new_york"):
                target = _utc_for_mapping(source_timestamp, mapping)
                reference = duka.get(target)
                comparisons = []
                for variant in variants:
                    record = {
                        "source_line": int(variant["source_line"]),
                        "ohlc": list(variant["ohlc"]),
                        "mapped_utc": target.isoformat(),
                    }
                    if reference is None:
                        record.update({"match_status": "no_reference_bar", "max_ohlc_error": None})
                        mapping_summaries[mapping]["no_reference_variants"] += 1
                    else:
                        error = max(abs(variant["ohlc"][i] - reference[i]) for i in range(4))
                        exact = error <= 1e-12
                        within = _within_tolerance(error)
                        record.update({
                            "match_status": "exact" if exact else ("within_0_5pip" if within else "mismatch"),
                            "max_ohlc_error": round(float(error), 8),
                            "dukascopy_ohlc": list(reference),
                        })
                        mapping_summaries[mapping]["variants_with_reference"] += 1
                        mapping_summaries[mapping]["exact_variants"] += int(exact)
                        mapping_summaries[mapping]["within_0_5pip_variants"] += int(within)
                    comparisons.append(record)
                group["mappings"][mapping] = comparisons
            output_groups.append(group)

    for summary in mapping_summaries.values():
        summary["match_ratio"] = (
            round(summary["within_0_5pip_variants"] / summary["variants_with_reference"], 6)
            if summary["variants_with_reference"] else 0.0
        )
    return output_groups, mapping_summaries


def main():
    parser = __import__("argparse").ArgumentParser(description=__doc__)
    parser.add_argument("--histdata-dir", type=Path, default=Path("data/histdata"))
    parser.add_argument("--dukascopy-dir", type=Path, default=Path("data/dukascopy"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/histdata-duplicate-variant-audit.json"))
    args = parser.parse_args()
    args.histdata_dir.mkdir(parents=True, exist_ok=True)

    groups = {}
    archive_meta = {}
    for month in sorted(TARGETS):
        variants, digest, archive = _histdata_variants(month, args.histdata_dir)
        groups[month] = variants
        archive_meta[f"2026-{month:02d}"] = {
            "sha256": digest,
            "archive": str(archive),
            "target_groups_found": sum(bool(variants.get(ts)) for ts in TARGETS[month]),
            "target_variant_rows": sum(len(variants.get(ts, [])) for ts in TARGETS[month]),
            "target_groups_missing": [ts for ts in TARGETS[month] if not variants.get(ts)],
        }

    duka = {}
    duka_meta = {}
    for month, filename in DUKASCOPY_FILES.items():
        duka[month], digest = _dukascopy_bars(args.dukascopy_dir / filename)
        duka_meta[f"2026-{month:02d}"] = {
            "file": filename,
            "sha256": digest,
            "utc_rows": len(duka[month]),
            "start_utc": min(duka[month]).isoformat(),
            "end_utc": max(duka[month]).isoformat(),
        }

    output_groups, summaries = compare_variants(groups, duka)
    payload = {
        "audit_type": "diagnostic_only_no_duplicate_selection_no_timezone_change",
        "decision": "DIAGNOSTIC_ONLY_SOURCE_CONTRACT_REMAINS_HOLD",
        "source_contract_approved": False,
        "price_basis": "BID",
        "match_tolerance": "0.5 pip max absolute OHLC difference",
        "mapping_definitions": {
            "fixed_est": "source local timestamp interpreted as UTC-05:00 year-round",
            "america_new_york": "source local timestamp interpreted with America/New_York historical DST rules",
        },
        "archive_integrity": archive_meta,
        "dukascopy_reference_integrity": duka_meta,
        "mapping_summaries": summaries,
        "groups": output_groups,
        "limitations": [
            "The audit compares each conflicting source row independently; it does not choose, delete, or reconcile variants.",
            "A matching variant is corroborating evidence for that timestamp only, not a global timezone approval.",
            "The duplicate episodes are separate from the July 1-4 cross-feed window unless a same-window test proves otherwise.",
            "The HistData source contract remains HOLD pending broader source evidence and deterministic resolution.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    print("HISTDATA_DUPLICATE_VARIANT_AUDIT=" + json.dumps(payload, sort_keys=True))
    print("HISTDATA_DUPLICATE_VARIANT_AUDIT_ARTIFACT=" + str(args.output))
    print("HISTDATA_SOURCE_CONTRACT_APPROVED=false")


if __name__ == "__main__":
    main()
