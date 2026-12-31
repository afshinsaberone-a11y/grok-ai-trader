#!/usr/bin/env python3
"""Multi-year diagnostic comparison of HistData timestamp mappings to UTC Dukascopy data.

This module is diagnostic only. It never changes ingestion policy, chooses source
variants, or approves the HistData source contract.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from research.real_data.histdata_ingest import fetch_archive, _extract_archive_csv

FIXED_EST = timezone(timedelta(hours=-5), name="EST")
NEW_YORK = ZoneInfo("America/New_York")
FIELDS = ("open", "high", "low", "close")
TOLERANCE = 0.00005
FLOAT_EPSILON = 1e-12


def nth_weekday(year: int, month: int, weekday: int, occurrence: int) -> date:
    """Return the Nth weekday in a month; Monday=0 and Sunday=6."""
    if not 1 <= occurrence <= 5:
        raise ValueError("occurrence must be between 1 and 5")
    first = date(year, month, 1)
    first_match = 1 + (weekday - first.weekday()) % 7
    day = first_match + 7 * (occurrence - 1)
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise ValueError(f"{occurrence}th weekday does not exist in {year}-{month:02d}") from exc


def dst_boundaries(year: int) -> tuple[date, date]:
    """US DST starts second Sunday of March and ends first Sunday of November."""
    return nth_weekday(year, 3, 6, 2), nth_weekday(year, 11, 6, 1)


def _utc_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=timezone.utc)


def reference_spans(year: int) -> dict[str, tuple[date, date]]:
    """Compact Dukascopy download spans that cover all eleven comparison windows."""
    dst_start, dst_end = dst_boundaries(year)
    return {
        "winter": (date(year, 1, 12), date(year, 1, 15)),
        "spring": (dst_start - timedelta(days=6), dst_start + timedelta(days=4)),
        # Extend the summer reference to include adjacent June/August/September
        # samples and the full July archive, allowing month-boundary diagnostics.
        "summer_extended": (date(year, 6, 1), date(year, 10, 1)),
        "autumn": (dst_end - timedelta(days=6), dst_end + timedelta(days=4)),
    }


def comparison_windows(year: int) -> list[dict[str, object]]:
    dst_start, dst_end = dst_boundaries(year)
    specs = [
        ("winter_january", date(year, 1, 12), date(year, 1, 15), "winter"),
        ("spring_pre_dst", dst_start - timedelta(days=6), dst_start - timedelta(days=3), "spring"),
        ("spring_post_dst", dst_start + timedelta(days=1), dst_start + timedelta(days=4), "spring"),
        ("summer_early_july", date(year, 7, 1), date(year, 7, 4), "summer_extended"),
        ("summer_mid_july", date(year, 7, 12), date(year, 7, 15), "summer_extended"),
        # Tue-Fri windows avoid weekend-only comparison artefacts and bracket
        # the July anomaly with adjacent-month controls in every audited year.
        ("june_mid", nth_weekday(year, 6, 1, 2), nth_weekday(year, 6, 1, 2) + timedelta(days=3), "summer_extended"),
        ("july_late", nth_weekday(year, 7, 1, 4), nth_weekday(year, 7, 1, 4) + timedelta(days=3), "summer_extended"),
        ("august_mid", nth_weekday(year, 8, 1, 2), nth_weekday(year, 8, 1, 2) + timedelta(days=3), "summer_extended"),
        ("september_mid", nth_weekday(year, 9, 1, 2), nth_weekday(year, 9, 1, 2) + timedelta(days=3), "summer_extended"),
        ("autumn_pre_dst_end", dst_end - timedelta(days=6), dst_end - timedelta(days=3), "autumn"),
        ("autumn_post_dst_end", dst_end + timedelta(days=1), dst_end + timedelta(days=4), "autumn"),
    ]
    return [
        {
            "year": year,
            "window": name,
            "start_utc": _utc_midnight(start),
            "end_utc": _utc_midnight(end),
            "reference_span": reference_span,
        }
        for name, start, end, reference_span in specs
    ]


def read_histdata_year(year: int, archive_dir: Path):
    item = fetch_archive(year, archive_dir, retries=4, timeout=60)
    _, payload = _extract_archive_csv(item.archive)
    rows: list[tuple[datetime, tuple[float, float, float, float]]] = []
    for line_number, row in enumerate(csv.reader(io.StringIO(payload.decode("utf-8", errors="replace")), delimiter=";"), 1):
        if not row or not row[0] or row[0].startswith("#") or len(row) < 6:
            continue
        try:
            local = datetime.strptime(row[0].strip(), "%Y%m%d %H%M%S")
            values = tuple(float(row[i]) for i in range(1, 5))
        except (ValueError, IndexError):
            continue
        rows.append((local, values))
    if not rows:
        raise RuntimeError(f"HISTDATA_MULTIYEAR_EMPTY_ARCHIVE:{year}")
    grouped = defaultdict(list)
    for local, values in rows:
        grouped[local].append(values)
    conflicting = {ts: values for ts, values in grouped.items() if len(set(values)) > 1}
    archive_meta = {
        "archive": str(item.archive),
        "sha256": item.sha256,
        "rows": len(rows),
        "unique_timestamps": len(grouped),
        "duplicate_timestamp_groups": sum(len(values) > 1 for values in grouped.values()),
        "conflicting_duplicate_timestamp_groups": len(conflicting),
        "conflicting_duplicate_source_rows": sum(len(values) for values in conflicting.values()),
    }
    return rows, archive_meta


def read_dukascopy(path: Path):
    if not path.is_file():
        raise RuntimeError(f"DUKASCOPY_MULTIYEAR_REFERENCE_MISSING:{path}")
    frame = pd.read_csv(path)
    required = {"timestamp", *FIELDS}
    missing = required - set(frame.columns)
    if missing:
        raise RuntimeError(f"DUKASCOPY_MULTIYEAR_COLUMNS_MISSING:{sorted(missing)}")
    output = {}
    for row in frame.itertuples(index=False):
        ts = datetime.fromtimestamp(int(row.timestamp) / 1000, tz=timezone.utc)
        output[ts] = tuple(float(getattr(row, field)) for field in FIELDS)
    if not output:
        raise RuntimeError(f"DUKASCOPY_MULTIYEAR_EMPTY_REFERENCE:{path}")
    return output, hashlib.sha256(path.read_bytes()).hexdigest()


def evaluate(hist_rows, duka, window, mapping: str) -> dict[str, object]:
    start = window["start_utc"]
    end = window["end_utc"]
    zone = FIXED_EST if mapping == "fixed_est" else NEW_YORK
    grouped = defaultdict(list)
    for local, values in hist_rows:
        mapped = local.replace(tzinfo=zone).astimezone(timezone.utc)
        if start <= mapped < end:
            grouped[mapped].append(values)
    duka_window = {ts: values for ts, values in duka.items() if start <= ts < end}
    overlapping = set(grouped) & set(duka_window)
    duplicate_overlap = sorted(ts for ts in overlapping if len(grouped[ts]) != 1)
    common = sorted(ts for ts in overlapping if len(grouped[ts]) == 1)
    exact = within = hard = 0
    for ts in common:
        hist_ohlc = grouped[ts][0]
        duka_ohlc = duka_window[ts]
        error = max(abs(hist_ohlc[i] - duka_ohlc[i]) for i in range(4))
        exact += int(error <= 1e-12)
        within += int(error <= TOLERANCE + FLOAT_EPSILON)
        hard += int(error > TOLERANCE + FLOAT_EPSILON)
    return {
        "year": int(window["year"]),
        "window": str(window["window"]),
        "mapping": mapping,
        "hist_rows_in_window": sum(len(values) for values in grouped.values()),
        "hist_unique_timestamps": len(grouped),
        "hist_conflicting_duplicate_timestamps": sum(len(values) > 1 for values in grouped.values()),
        "dukascopy_rows_in_window": len(duka_window),
        "overlapping_conflicting_duplicate_timestamp_groups_excluded": len(duplicate_overlap),
        "overlapping_conflicting_duplicate_timestamp_samples": [ts.isoformat() for ts in duplicate_overlap[:10]],
        "common_timestamps": len(common),
        "exact_ohlc_matches": exact,
        "within_0_5pip_ohlc_matches": within,
        "hard_mismatches": hard,
        "common_match_ratio": round(within / len(common), 6) if common else 0.0,
        "coverage_ratio_vs_dukascopy": round(len(common) / len(duka_window), 6) if duka_window else 0.0,
    }


def aggregate(reports: list[dict[str, object]]) -> dict[str, object]:
    summary = {}
    for mapping in ("fixed_est", "america_new_york"):
        rows = [r for r in reports if r["mapping"] == mapping]
        common = sum(int(r["common_timestamps"]) for r in rows)
        within = sum(int(r["within_0_5pip_ohlc_matches"]) for r in rows)
        exact = sum(int(r["exact_ohlc_matches"]) for r in rows)
        summary[mapping] = {
            "windows": len(rows),
            "common_timestamps": common,
            "within_0_5pip_ohlc_matches": within,
            "exact_ohlc_matches": exact,
            "weighted_match_ratio": round(within / common, 6) if common else 0.0,
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--years", default="2022,2023,2024,2025")
    parser.add_argument("--histdata-dir", type=Path, default=Path("data/histdata-multiyear"))
    parser.add_argument("--dukascopy-dir", type=Path, default=Path("data/dukascopy-multiyear"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/histdata-multiyear-timezone-audit.json"))
    args = parser.parse_args()
    years = [int(value.strip()) for value in args.years.split(",") if value.strip()]
    if not years or any(year < 2010 or year > 2025 for year in years) or len(set(years)) != len(years):
        raise ValueError(f"Invalid multiyear audit years: {years}")

    args.histdata_dir.mkdir(parents=True, exist_ok=True)
    args.dukascopy_dir.mkdir(parents=True, exist_ok=True)
    reports = []
    archive_meta = {}
    reference_meta = {}

    for year in years:
        hist_rows, archive = read_histdata_year(year, args.histdata_dir)
        archive_meta[str(year)] = archive
        spans = reference_spans(year)
        references = {}
        for season, (from_date, to_date) in spans.items():
            filename = f"eurusd-{year}-{season}.csv"
            duka, digest = read_dukascopy(args.dukascopy_dir / filename)
            references[season] = duka
            reference_meta[f"{year}-{season}"] = {
                "file": filename,
                "sha256": digest,
                "rows": len(duka),
                "start_utc": min(duka).isoformat(),
                "end_utc": max(duka).isoformat(),
                "requested_from": from_date.isoformat(),
                "requested_to_exclusive": to_date.isoformat(),
            }
        for window in comparison_windows(year):
            duka = references[str(window["reference_span"])]
            for mapping in ("fixed_est", "america_new_york"):
                reports.append(evaluate(hist_rows, duka, window, mapping))

    payload = {
        "audit_type": "multi_year_diagnostic_only_no_production_timezone_change",
        "years": years,
        "seasons_per_year": [
            "winter_january", "spring_pre_dst", "spring_post_dst",
            "june_mid", "summer_early_july", "summer_mid_july", "july_late",
            "august_mid", "september_mid", "autumn_pre_dst_end", "autumn_post_dst_end",
        ],
        "independent_reference": "Dukascopy EURUSD M1 UTC Unix-millisecond bars",
        "mapping_definitions": {
            "fixed_est": "HistData source timestamp interpreted as UTC-05:00 year-round",
            "america_new_york": "HistData source timestamp interpreted with America/New_York DST rules",
        },
        "source_contract_approved": False,
        "decision": "DIAGNOSTIC_ONLY_SOURCE_CONTRACT_REMAINS_HOLD",
        "archive_integrity": archive_meta,
        "reference_integrity": reference_meta,
        "mapping_summaries": aggregate(reports),
        "reports": reports,
        "limitations": [
            "This is a sample-based cross-feed comparison, not authoritative source documentation.",
            "Only timestamps with one unambiguous HistData row are compared; all duplicate groups are excluded, not selected.",
            "A mapping that fits these samples does not establish a global source contract or cover every historical archive revision.",
            "The workflow never changes the production ingest timezone or sets source approval to VERIFIED.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    print("HISTDATA_MULTIYEAR_TIMEZONE_AUDIT=" + json.dumps(payload, sort_keys=True))
    print("HISTDATA_MULTIYEAR_TIMEZONE_AUDIT_ARTIFACT=" + str(args.output))
    print("HISTDATA_SOURCE_CONTRACT_APPROVED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
