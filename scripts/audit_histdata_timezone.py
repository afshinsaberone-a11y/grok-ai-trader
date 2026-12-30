#!/usr/bin/env python3
"""Diagnostic-only HistData timestamp audit across winter, summer and DST boundaries."""
from __future__ import annotations

import argparse
import csv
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
MICRO_TOLERANCE = 0.00005


def read_histdata_rows(month: int, archive_dir: Path):
    item = fetch_archive(2026, archive_dir, month=month, retries=4, timeout=60)
    _, payload = _extract_archive_csv(item.archive)
    rows = []
    for row in csv.reader(io.StringIO(payload.decode("utf-8", errors="replace")), delimiter=";"):
        if not row or not row[0] or row[0].startswith("#") or len(row) < 6:
            continue
        try:
            local = datetime.strptime(row[0].strip(), "%Y%m%d %H%M%S")
            values = tuple(float(row[i]) for i in range(1, 5))
        except (ValueError, IndexError):
            continue
        rows.append((local, values))
    if not rows:
        raise RuntimeError(f"No parseable HistData rows in {month:02d}/2026")
    return rows, item.sha256, item.archive


def summarize_archive(rows):
    grouped = defaultdict(list)
    for local, values in rows:
        grouped[local].append(values)
    duplicates = {ts: variants for ts, variants in grouped.items() if len(variants) > 1}
    conflicts = {
        ts: variants for ts, variants in duplicates.items()
        if len(set(variants)) > 1
    }
    return {
        "rows": len(rows),
        "unique_timestamps": len(grouped),
        "duplicate_timestamp_groups": len(duplicates),
        "conflicting_duplicate_timestamp_groups": len(conflicts),
        "conflicting_duplicate_source_rows": sum(len(v) for v in conflicts.values()),
        "conflict_timestamp_samples": [ts.strftime("%Y%m%d %H%M%S") for ts in sorted(conflicts)[:20]],
    }


def read_dukascopy(path: Path, start_utc: datetime, end_utc: datetime):
    frame = pd.read_csv(path)
    required = {"timestamp", *FIELDS}
    missing = required - set(frame.columns)
    if missing:
        raise RuntimeError(f"Dukascopy CSV missing fields: {sorted(missing)}")
    output = {}
    for row in frame.itertuples(index=False):
        ts = datetime.fromtimestamp(int(row.timestamp) / 1000, tz=timezone.utc)
        if start_utc <= ts < end_utc:
            output[ts] = tuple(float(getattr(row, field)) for field in FIELDS)
    if not output:
        raise RuntimeError(f"No Dukascopy UTC rows in {path} for {start_utc}..{end_utc}")
    return output


def evaluate(hist_rows, duka, start_utc, end_utc, mapping):
    zone = FIXED_EST if mapping == "fixed_est" else NEW_YORK
    grouped = defaultdict(list)
    for local, values in hist_rows:
        ts = local.replace(tzinfo=zone).astimezone(timezone.utc)
        if start_utc <= ts < end_utc:
            grouped[ts].append(values)
    common = sorted(set(grouped) & set(duka))
    exact = micro = hard = 0
    for ts in common:
        dv = duka[ts]
        best = min(max(abs(hv[i] - dv[i]) for i in range(4)) for hv in grouped[ts])
        exact += int(best <= 1e-12)
        micro += int(best <= MICRO_TOLERANCE)
        hard += int(best > MICRO_TOLERANCE)
    return {
        "mapping": mapping,
        "hist_rows_in_window": sum(len(v) for v in grouped.values()),
        "hist_unique_timestamps": len(grouped),
        "hist_conflicting_duplicate_timestamps": sum(len(v) > 1 for v in grouped.values()),
        "dukascopy_rows_in_window": len(duka),
        "common_timestamps": len(common),
        "exact_ohlc_matches": exact,
        "within_0_5pip_ohlc_matches": micro,
        "hard_mismatches": hard,
        "common_match_ratio": round(micro / len(common), 6) if common else 0.0,
        "coverage_ratio_vs_dukascopy": round(len(common) / len(duka), 6) if duka else 0.0,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dukascopy-dir", type=Path, default=Path("data/dukascopy"))
    parser.add_argument("--histdata-dir", type=Path, default=Path("data/histdata"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/histdata-timezone-audit.json"))
    args = parser.parse_args()
    args.histdata_dir.mkdir(parents=True, exist_ok=True)

    # Windows straddle the US spring and autumn DST changes, in addition to
    # stable winter/summer controls. Each start is inclusive; each end is exclusive.
    windows = [
        ("winter_january", 1, datetime(2026, 1, 12, tzinfo=timezone.utc), datetime(2026, 1, 15, tzinfo=timezone.utc), "eurusd-jan-2026.csv"),
        ("spring_pre_dst", 3, datetime(2026, 3, 2, tzinfo=timezone.utc), datetime(2026, 3, 5, tzinfo=timezone.utc), "eurusd-mar-2026.csv"),
        ("spring_post_dst", 3, datetime(2026, 3, 9, tzinfo=timezone.utc), datetime(2026, 3, 12, tzinfo=timezone.utc), "eurusd-mar-2026.csv"),
        ("summer_july", 7, datetime(2026, 7, 1, tzinfo=timezone.utc), datetime(2026, 7, 4, tzinfo=timezone.utc), "eurusd-jul-2026.csv"),
        ("autumn_pre_dst_end", 10, datetime(2026, 10, 26, tzinfo=timezone.utc), datetime(2026, 10, 29, tzinfo=timezone.utc), "eurusd-octnov-2026.csv"),
        ("autumn_post_dst_end", 11, datetime(2026, 11, 2, tzinfo=timezone.utc), datetime(2026, 11, 5, tzinfo=timezone.utc), "eurusd-octnov-2026.csv"),
    ]

    archives = {}
    reports = []
    hist_cache = {}
    for name, month, start, end, filename in windows:
        if month not in hist_cache:
            hist_rows, digest, archive = read_histdata_rows(month, args.histdata_dir)
            hist_cache[month] = hist_rows
            archives[f"2026-{month:02d}"] = {
                "sha256": digest,
                "archive": str(archive),
                **summarize_archive(hist_rows),
            }
        hist_rows = hist_cache[month]
        duka = read_dukascopy(args.dukascopy_dir / filename, start, end)

        midpoint = start + (end - start) / 2
        ny_midpoint = midpoint.astimezone(NEW_YORK)
        dst_active = ny_midpoint.dst() != timedelta(0)
        expected = "america_new_york" if dst_active else "fixed_est"
        fixed = evaluate(hist_rows, duka, start, end, "fixed_est")
        ny = evaluate(hist_rows, duka, start, end, "america_new_york")
        fixed["window"] = name
        ny["window"] = name
        reports.extend((fixed, ny))
        reports[-2]["expected_mapping"] = expected
        reports[-1]["expected_mapping"] = expected
        reports[-2]["new_york_utc_offset_hours"] = ny_midpoint.utcoffset().total_seconds() / 3600
        reports[-1]["new_york_utc_offset_hours"] = ny_midpoint.utcoffset().total_seconds() / 3600

    by_key = {(r["window"], r["mapping"]): r for r in reports}
    expected_windows_pass = True
    for name, *_ in windows:
        expected_mapping = by_key[(name, "fixed_est")]["expected_mapping"]
        expected_ratio = by_key[(name, expected_mapping)]["common_match_ratio"]
        if expected_ratio < 0.98:
            expected_windows_pass = False
        if expected_mapping == "america_new_york":
            fixed_ratio = by_key[(name, "fixed_est")]["common_match_ratio"]
            if fixed_ratio >= 0.20:
                expected_windows_pass = False

    has_dst_and_standard_windows = (
        any(by_key[(name, "fixed_est")]["expected_mapping"] == "america_new_york" for name, *_ in windows)
        and any(by_key[(name, "fixed_est")]["expected_mapping"] == "fixed_est" for name, *_ in windows)
    )
    if expected_windows_pass and has_dst_and_standard_windows:
        conclusion = "SEASONAL_AND_DST_BOUNDARY_MAPPING_MATCHES_REAL_CANDLES_BUT_CONTRADICTS_HISTDATA_FIXED_EST_DOCUMENTATION"
    else:
        conclusion = "UNRESOLVED_SOURCE_TIMESTAMP_CONTRACT"

    payload = {
        "audit_type": "diagnostic_only_no_production_timezone_change",
        "source_claim": "HistData documents fixed EST UTC-05:00 without DST adjustments",
        "independent_reference": "Dukascopy-node timestamps are documented as UTC Unix milliseconds",
        "conclusion": conclusion,
        "archive_sha256_and_quality": archives,
        "reports": reports,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    print("HISTDATA_TIMEZONE_AUDIT_RESULT=" + json.dumps(payload, sort_keys=True))
    print("HISTDATA_TIMEZONE_AUDIT_ARTIFACT=" + str(args.output))
    if conclusion == "UNRESOLVED_SOURCE_TIMESTAMP_CONTRACT":
        raise SystemExit("Source timestamp contract unresolved; keep real-data backtests blocked.")


if __name__ == "__main__":
    main()
