#!/usr/bin/env python3
"""Diagnostic-only HistData timestamp mapping test using January and July 2026."""
from __future__ import annotations
import argparse, csv, io, json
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

def read_histdata_rows(month, archive_dir):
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

def read_dukascopy(path, start_utc, end_utc):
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
        raise RuntimeError(f"No Dukascopy UTC rows in {path}")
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
    windows = [
        ("winter_2026", 1, datetime(2026, 1, 12, tzinfo=timezone.utc), datetime(2026, 1, 15, tzinfo=timezone.utc), "eurusd-jan-2026.csv"),
        ("summer_2026", 7, datetime(2026, 7, 1, tzinfo=timezone.utc), datetime(2026, 7, 4, tzinfo=timezone.utc), "eurusd-jul-2026.csv"),
    ]
    reports, archives = [], {}
    for name, month, start, end, filename in windows:
        hist, digest, archive = read_histdata_rows(month, args.histdata_dir)
        duka = read_dukascopy(args.dukascopy_dir / filename, start, end)
        archives[name] = {"sha256": digest, "archive": str(archive)}
        for mapping in ("fixed_est", "america_new_york"):
            reports.append({"window": name, "start_utc": start.isoformat(), "end_utc_exclusive": end.isoformat(), **evaluate(hist, duka, start, end, mapping)})
    metrics = {(r["window"], r["mapping"]): r["common_match_ratio"] for r in reports}
    wf, wn = metrics[("winter_2026", "fixed_est")], metrics[("winter_2026", "america_new_york")]
    sf, sn = metrics[("summer_2026", "fixed_est")], metrics[("summer_2026", "america_new_york")]
    if min(wf, wn, sn) >= 0.98 and sf < 0.20:
        conclusion = "DST_MAPPING_MATCHES_REAL_CANDLES_BUT_CONTRADICTS_HISTDATA_FIXED_EST_DOCUMENTATION"
    elif min(wf, sf) >= 0.98:
        conclusion = "FIXED_EST_MAPPING_SUPPORTED_IN_BOTH_SEASONS"
    else:
        conclusion = "UNRESOLVED_SOURCE_TIMESTAMP_CONTRACT"
    payload = {
        "audit_type": "diagnostic_only_no_production_timezone_change",
        "source_claim": "HistData documents fixed EST UTC-05:00 without DST adjustments",
        "independent_reference": "Dukascopy-node timestamps are documented as UTC Unix milliseconds",
        "conclusion": conclusion, "archive_sha256": archives, "reports": reports
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    print("HISTDATA_TIMEZONE_AUDIT_RESULT=" + json.dumps(payload, sort_keys=True))
    print("HISTDATA_TIMEZONE_AUDIT_ARTIFACT=" + str(args.output))
    if conclusion == "UNRESOLVED_SOURCE_TIMESTAMP_CONTRACT":
        raise SystemExit("Source timestamp contract unresolved; keep real-data backtests blocked.")

if __name__ == "__main__":
    main()
