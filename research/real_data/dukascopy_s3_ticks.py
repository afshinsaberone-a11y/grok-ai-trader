"""Requester-Pays S3 ingestion for Dukascopy EURUSD raw BID/ASK ticks.

Kept separate from dukascopy_ingest.py: legacy candle BI5 records are 24 bytes;
the S3 daily tick archive uses 20-byte big-endian records. Missing objects are
recorded, never synthesized, and downstream session checks remain fail-closed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import math
import os
import struct
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from .manifest import build_manifest, sha256_file
from .normalizer import canonicalize_ohlcv
from .validator import validate_ohlcv

BUCKET = "cfg-public-proper-wallaby"
REGION = "eu-west-1"
SYMBOL = "EURUSD"
POINT_VALUE = 100_000
RECORD = struct.Struct(">IIIff")
DAY_MS = 86_400_000


class DukascopyS3Error(RuntimeError):
    """Raised when real Dukascopy S3 data cannot be obtained or validated."""


@dataclass(frozen=True)
class DownloadedTickDay:
    day: date
    path: Path
    key: str
    sha256: str
    bytes: int


def s3_key_for(day: date) -> str:
    """Dukascopy's S3 month component is zero-based."""
    return f"{SYMBOL}/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}_ticks.bi5"


def decode_tick_bi5(payload: bytes, day: date) -> pd.DataFrame:
    """Decode 20-byte big-endian BID/ASK records into UTC ticks."""
    if not payload:
        raise DukascopyS3Error(f"Empty Dukascopy S3 tick object for {day.isoformat()}")
    try:
        raw = lzma.decompress(payload)
    except lzma.LZMAError as exc:
        raise DukascopyS3Error(f"Invalid LZMA BI5 stream for {day.isoformat()}") from exc
    if not raw:
        raise DukascopyS3Error(f"Decompressed tick object is empty for {day.isoformat()}")
    if len(raw) % RECORD.size:
        raise DukascopyS3Error(
            f"Invalid BI5 tick payload length {len(raw)}; expected a multiple of 20"
        )

    start = pd.Timestamp(datetime.combine(day, datetime.min.time()), tz="UTC")
    times: list[pd.Timestamp] = []
    asks: list[float] = []
    bids: list[float] = []
    ask_volumes: list[float] = []
    bid_volumes: list[float] = []
    previous_ms = -1

    for offset in range(0, len(raw), RECORD.size):
        millis, ask_i, bid_i, ask_volume, bid_volume = RECORD.unpack_from(raw, offset)
        if millis >= DAY_MS:
            raise DukascopyS3Error(f"Tick timestamp outside UTC day: {millis} ms")
        if millis < previous_ms:
            raise DukascopyS3Error("Non-monotonic tick timestamps")
        previous_ms = millis

        ask, bid = ask_i / POINT_VALUE, bid_i / POINT_VALUE
        if not (math.isfinite(ask) and math.isfinite(bid) and ask > 0 and bid > 0):
            raise DukascopyS3Error("Invalid BID/ASK price")
        if ask < bid:
            raise DukascopyS3Error("Crossed BID/ASK quote")
        if not (
            math.isfinite(ask_volume) and math.isfinite(bid_volume)
            and ask_volume >= 0 and bid_volume >= 0
        ):
            raise DukascopyS3Error("Invalid quote volume")

        times.append(start + pd.Timedelta(milliseconds=millis))
        asks.append(ask)
        bids.append(bid)
        ask_volumes.append(float(ask_volume))
        bid_volumes.append(float(bid_volume))

    return pd.DataFrame({
        "timestamp": times,
        "ask": asks,
        "bid": bids,
        "ask_volume": ask_volumes,
        "bid_volume": bid_volumes,
    })


def aggregate_ticks_to_m1(ticks: pd.DataFrame) -> pd.DataFrame:
    """Build BID M1 OHLC, tick-count volume, and mean quoted spread."""
    required = {"timestamp", "ask", "bid", "ask_volume", "bid_volume"}
    missing = required.difference(ticks.columns)
    if missing:
        raise DukascopyS3Error(f"Tick frame is missing columns: {sorted(missing)}")
    if ticks.empty:
        raise DukascopyS3Error("Cannot aggregate an empty tick frame")

    work = ticks.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], utc=True, errors="raise")
    if work["timestamp"].isna().any() or not work["timestamp"].is_monotonic_increasing:
        raise DukascopyS3Error("Tick timestamps must be valid and monotonic")
    work["minute"] = work["timestamp"].dt.floor("min")
    work["quoted_spread"] = (
        pd.to_numeric(work["ask"], errors="raise")
        - pd.to_numeric(work["bid"], errors="raise")
    )
    grouped = work.groupby("minute", sort=True)
    m1 = pd.DataFrame({
        "open": grouped["bid"].first(),
        "high": grouped["bid"].max(),
        "low": grouped["bid"].min(),
        "close": grouped["bid"].last(),
        # S3 quote sizes are not executed trade volume. This is tick count.
        "volume": grouped["bid"].size().astype(float),
        "spread": grouped["quoted_spread"].mean(),
    }).reset_index(names="timestamp")
    return canonicalize_ohlcv(m1, symbol=SYMBOL, source="Dukascopy S3 BID/ASK ticks")


def _is_missing_object(exc: Exception) -> bool:
    response = getattr(exc, "response", {})
    error = response.get("Error", {}) if isinstance(response, dict) else {}
    metadata = response.get("ResponseMetadata", {}) if isinstance(response, dict) else {}
    code = str(error.get("Code", ""))
    return code in {"NoSuchKey", "NotFound", "404"} or metadata.get("HTTPStatusCode") == 404


class DukascopyS3TickIngestor:
    def __init__(self, output_dir: str | Path, *, s3_client: Any, requester_pays: bool = True):
        self.output_dir = Path(output_dir)
        self.raw_dir = self.output_dir / "raw" / SYMBOL / "s3_ticks"
        self.normalized_dir = self.output_dir / "normalized"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.normalized_dir.mkdir(parents=True, exist_ok=True)
        self.s3 = s3_client
        self.requester_pays = requester_pays

    def download_day(self, day: date, *, force: bool = False) -> DownloadedTickDay | None:
        key = s3_key_for(day)
        path = self.raw_dir / f"{day.isoformat()}_ticks.bi5"
        if path.is_file() and path.stat().st_size > 0 and not force:
            size = path.stat().st_size
            return DownloadedTickDay(day, path, key, sha256_file(path), size)

        request: dict[str, Any] = {"Bucket": BUCKET, "Key": key}
        if self.requester_pays:
            request["RequestPayer"] = "requester"
        try:
            response = self.s3.get_object(**request)
        except Exception as exc:
            if _is_missing_object(exc):
                return None
            raise DukascopyS3Error(
                f"S3 GetObject failed for {key}: {type(exc).__name__}: {exc}"
            ) from exc

        body = response.get("Body")
        if body is None:
            raise DukascopyS3Error(f"S3 returned no Body for {key}")
        try:
            payload = body.read()
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
        if not payload:
            raise DukascopyS3Error(f"S3 returned a zero-byte object for {key}")

        # Validate before caching so corrupt downloads are never persisted as raw evidence.
        decode_tick_bi5(payload, day)
        temporary = path.with_suffix(path.suffix + ".part")
        temporary.write_bytes(payload)
        temporary.replace(path)
        return DownloadedTickDay(day, path, key, hashlib.sha256(payload).hexdigest(), len(payload))

    def download_range(
        self, start: date, end: date, *, force: bool = False
    ) -> tuple[list[DownloadedTickDay], list[date]]:
        """Download [start, end); missing keys are recorded, not imputed."""
        if end <= start:
            raise ValueError("end must be after start")
        files: list[DownloadedTickDay] = []
        missing: list[date] = []
        current = start
        while current < end:
            # Saturday is closed. Query Sunday because EURUSD reopens Sunday evening.
            if current.weekday() != 5:
                item = self.download_day(current, force=force)
                if item is None:
                    missing.append(current)
                else:
                    files.append(item)
            current += timedelta(days=1)
        return files, missing

    def build_m1(self, files: list[DownloadedTickDay]) -> pd.DataFrame:
        if not files:
            raise DukascopyS3Error("No real Dukascopy S3 tick files were downloaded")
        frames = [
            decode_tick_bi5(item.path.read_bytes(), item.day)
            for item in sorted(files, key=lambda x: x.day)
        ]
        ticks = pd.concat(frames, ignore_index=True).sort_values("timestamp", kind="mergesort")
        if ticks["timestamp"].duplicated().any():
            raise DukascopyS3Error("Duplicate tick timestamps across daily S3 objects")
        m1 = aggregate_ticks_to_m1(ticks)
        quality = validate_ohlcv(m1, symbol=SYMBOL, timeframe="M1", require_complete_bars=True)
        if quality.status != "PASS":
            raise DukascopyS3Error(
                f"REAL_DATA_REQUIRED: S3-derived M1 quality gate failed: {quality.to_dict()}"
            )
        return m1

    def write_dataset(
        self,
        m1: pd.DataFrame,
        *,
        start: date,
        end: date,
        files: list[DownloadedTickDay],
        missing_days: list[date],
    ) -> dict[str, object]:
        dataset_id = f"{start:%Y%m%d}_{(end - timedelta(days=1)):%Y%m%d}"
        dataset_path = self.normalized_dir / f"EURUSD_M1_{dataset_id}.csv"
        manifest_path = self.normalized_dir / f"EURUSD_M1_{dataset_id}.manifest.json"
        m1.to_csv(dataset_path, index=False)

        ordered = sorted(files, key=lambda item: item.day)
        source_hash = hashlib.sha256(
            "|".join(f"{item.day.isoformat()}:{item.sha256}" for item in ordered).encode("ascii")
        ).hexdigest()
        quality = validate_ohlcv(m1, symbol=SYMBOL, timeframe="M1", require_complete_bars=True)
        manifest = build_manifest(
            m1,
            dataset_id=dataset_id,
            symbol=SYMBOL,
            timeframe="M1",
            source="Dukascopy S3 Requester Pays raw BID/ASK ticks -> BID M1",
            source_hash=source_hash,
            quality_status=quality.status,
            dataset_path=dataset_path,
        )
        manifest.update({
            "provider_bucket": BUCKET,
            "provider_region": REGION,
            "request_payer": "requester",
            "tick_file_count": len(ordered),
            "tick_files": [
                {"date": x.day.isoformat(), "key": x.key, "sha256": x.sha256, "bytes": x.bytes}
                for x in ordered
            ],
            "missing_s3_days": [x.isoformat() for x in sorted(missing_days)],
            "point_value": POINT_VALUE,
            "ohlc_side": "BID",
            "volume_semantics": "tick_count_per_minute_not_executed_trade_volume",
            "spread_semantics": "mean_ask_minus_bid_price_units_per_minute",
            "synthetic_data": False,
        })
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
        return {
            "dataset": str(dataset_path),
            "manifest": str(manifest_path),
            "quality": quality.to_dict(),
            "rows": len(m1),
            "source_hash": source_hash,
        }


def make_s3_client() -> Any:
    access_key = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    if not access_key or not secret_key:
        raise DukascopyS3Error("AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY Actions secrets are required")
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise DukascopyS3Error("boto3 is required; install project requirements.txt") from exc
    token = os.environ.get("AWS_SESSION_TOKEN", "").strip() or None
    return boto3.client(
        "s3",
        region_name=REGION,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        aws_session_token=token,
        config=Config(
            region_name=REGION,
            connect_timeout=10,
            read_timeout=90,
            max_pool_connections=8,
            retries={"max_attempts": 5, "mode": "adaptive"},
        ),
    )


def _parse_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest real EURUSD ticks from Dukascopy Requester Pays S3")
    parser.add_argument("--output", default="data/real")
    parser.add_argument("--start")
    parser.add_argument("--end", help="Exclusive end date")
    parser.add_argument("--smoke-date", help="Download and decode one daily S3 tick object only")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    try:
        ingestor = DukascopyS3TickIngestor(args.output, s3_client=make_s3_client())
        if args.smoke_date:
            day = _parse_date(args.smoke_date)
            item = ingestor.download_day(day, force=args.force)
            if item is None:
                raise DukascopyS3Error(f"No S3 tick object exists for smoke date {day.isoformat()}")
            ticks = decode_tick_bi5(item.path.read_bytes(), day)
            m1 = aggregate_ticks_to_m1(ticks)
            print("DUKASCOPY_S3_SMOKE_PASS", json.dumps({
                "date": day.isoformat(), "key": item.key, "bytes": item.bytes,
                "sha256": item.sha256, "ticks": len(ticks), "m1_rows": len(m1),
                "first_tick": ticks["timestamp"].min().isoformat(),
                "last_tick": ticks["timestamp"].max().isoformat(),
            }, sort_keys=True))
            return 0
        if not args.start or not args.end:
            parser.error("provide both --start and --end, or use --smoke-date")
        start, end = _parse_date(args.start), _parse_date(args.end)
        files, missing = ingestor.download_range(start, end, force=args.force)
        print("DUKASCOPY_S3_DOWNLOAD_SUMMARY", json.dumps({
            "downloaded_files": len(files), "missing_days": [x.isoformat() for x in missing],
            "date_start_inclusive": start.isoformat(), "date_end_exclusive": end.isoformat(),
        }, sort_keys=True))
        m1 = ingestor.build_m1(files)
        print("DUKASCOPY_S3_M1_DATASET", json.dumps(
            ingestor.write_dataset(m1, start=start, end=end, files=files, missing_days=missing),
            sort_keys=True,
        ))
        return 0
    except (DukascopyS3Error, ValueError, OSError) as exc:
        print(f"REAL_DATA_REQUIRED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
