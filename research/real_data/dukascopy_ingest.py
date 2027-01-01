"""Real EURUSD M1 ingestion from Dukascopy's current JSON data API.

The legacy datafeed.dukascopy.com BI5 endpoint has been unreliable in CI.
The current Dukascopy data API used by dukascopy-node is JETTA v1, with
one compact JSON candle response per day. No synthetic fallback is permitted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import lzma
import struct
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pandas as pd

from .manifest import build_manifest, sha256_file
from .normalizer import canonicalize_ohlcv, resample_ohlcv
from .validator import validate_ohlcv

LOGGER = logging.getLogger(__name__)
DATA_API_ROOT = "https://jetta.dukascopy.com/v1"
LEGACY_DATAFEED_ROOT = "https://datafeed.dukascopy.com/datafeed"
TRANSIENT_HTTP_CODES = {408, 429, 500, 502, 503, 504}


class DukascopyIngestError(RuntimeError):
    """Raised when real Dukascopy data cannot be obtained or validated."""


@dataclass(frozen=True)
class DownloadedDay:
    day: date
    path: Path
    url: str
    sha256: str
    bytes: int
    source: str


class DukascopyM1Ingestor:
    def __init__(
        self,
        output_dir: str | Path,
        *,
        timeout: int = 30,
        retries: int = 4,
        workers: int = 4,
        batch_size: int = 10,
        batch_pause: float = 1.0,
    ) -> None:
        self.output_dir = Path(output_dir)
        self.raw_dir = self.output_dir / "raw" / "EURUSD" / "m1"
        self.normalized_dir = self.output_dir / "normalized"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.normalized_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.retries = retries
        self.workers = workers
        self.batch_size = batch_size
        self.batch_pause = batch_pause

    @staticmethod
    def url_for(day: date) -> str:
        # Current JETTA API uses one-based month paths and compact candle JSON.
        return (
            f"{DATA_API_ROOT}/candles/minute/EUR-USD/BID/"
            f"{day.year:04d}/{day.month:02d}/{day.day:02d}"
        )

    @staticmethod
    def _is_saturday(day: date) -> bool:
        """Saturday is closed; Sunday is included because FX reopens Sunday evening UTC."""
        return day.weekday() == 5

    @staticmethod
    def legacy_url_for(day: date) -> str:
        # Dukascopy's legacy historical feed uses a zero-based month path.
        return (
            f"{LEGACY_DATAFEED_ROOT}/EURUSD/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}/"
            "BID_candles_min_1.bi5"
        )

    def _download(self, url: str, destination: Path, *, day: date, force: bool = False) -> bool:
        if destination.exists() and destination.stat().st_size > 0 and not force:
            LOGGER.info("Using cached JETTA JSON: %s", destination)
            return True

        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            tmp = destination.with_suffix(destination.suffix + ".part")
            try:
                request = Request(
                    url,
                    headers={
                        "User-Agent": "ForexAI/0.1 real-data-ingestion",
                        "Accept": "application/json",
                        # JETTA v1 began rejecting requests that lacked the live
                        # chart origin/referrer; mirror the provider's chart context.
                        "Origin": "https://chart.dukascopy.com",
                        "Referer": "https://chart.dukascopy.com",
                    },
                )
                with urlopen(request, timeout=self.timeout) as response:
                    payload = response.read()
                if not payload:
                    raise DukascopyIngestError(f"Empty Dukascopy response: {url}")
                json.loads(payload.decode("utf-8"))
                tmp.write_bytes(payload)
                tmp.replace(destination)
                return True
            except HTTPError as exc:
                last_error = exc
                if exc.code == 404:
                    if self._is_saturday(day):
                        LOGGER.info("No JETTA source on Saturday %s", day.isoformat())
                        if tmp.exists():
                            tmp.unlink()
                        return False
                    if tmp.exists():
                        tmp.unlink()
                    raise DukascopyIngestError(
                        f"REAL_DATA_REQUIRED: weekday JETTA source returned 404 for {day.isoformat()}: {url}"
                    ) from exc
                if exc.code not in TRANSIENT_HTTP_CODES:
                    if tmp.exists():
                        tmp.unlink()
                    raise DukascopyIngestError(
                        f"Non-retryable Dukascopy HTTP {exc.code}: {url}"
                    ) from exc
            except json.JSONDecodeError as exc:
                if tmp.exists():
                    tmp.unlink()
                raise DukascopyIngestError(
                    f"REAL_DATA_REQUIRED: invalid JETTA JSON payload for {day.isoformat()}: {url}"
                ) from exc
            except UnicodeDecodeError as exc:
                if tmp.exists():
                    tmp.unlink()
                raise DukascopyIngestError(
                    f"REAL_DATA_REQUIRED: non-text JETTA payload for {day.isoformat()}: {url}"
                ) from exc
            except DukascopyIngestError as exc:
                if tmp.exists():
                    tmp.unlink()
                # A zero-byte HTTP 200 is a transient upstream failure on a
                # trading weekday, not proof that the day has no candles.
                # Retry it with the same bounded backoff as transport errors;
                # after exhaustion download_range() may try the real BI5 feed.
                last_error = exc
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc

            if tmp.exists():
                tmp.unlink()
            if attempt < self.retries:
                delay = min(8.0, 1.5 * (2 ** (attempt - 1))) + random.uniform(0.0, 0.5)
                LOGGER.warning(
                    "Transient JETTA failure for %s (attempt %d/%d); retrying in %.2fs: %s",
                    day.isoformat(), attempt, self.retries, delay, last_error,
                )
                time.sleep(delay)

        if self._is_saturday(day):
            LOGGER.warning(
                "JETTA unavailable after retries for Saturday %s; recording as non-trading day",
                day.isoformat(),
            )
            return False
        raise DukascopyIngestError(
            f"REAL_DATA_REQUIRED: failed to download weekday JETTA data after "
            f"{self.retries} attempts: {url}: {last_error}"
        )

    def _download_legacy(self, destination: Path, *, day: date, force: bool = False) -> bool:
        url = self.legacy_url_for(day)
        if destination.exists() and destination.stat().st_size > 0 and not force:
            LOGGER.info("Using cached Dukascopy BI5: %s", destination)
            return True

        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            tmp = destination.with_suffix(destination.suffix + ".part")
            try:
                request = Request(
                    url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                        "Accept": "*/*",
                        "Accept-Language": "en-US,en;q=0.9",
                        "Accept-Encoding": "identity",
                    },
                )
                with urlopen(request, timeout=self.timeout) as response:
                    payload = response.read()
                if not payload:
                    raise DukascopyIngestError(f"Empty Dukascopy BI5 response: {url}")
                lzma.decompress(payload)
                tmp.write_bytes(payload)
                tmp.replace(destination)
                return True
            except HTTPError as exc:
                last_error = exc
                if exc.code == 404:
                    if tmp.exists():
                        tmp.unlink()
                    if self._is_saturday(day):
                        return False
                    raise DukascopyIngestError(
                        f"REAL_DATA_REQUIRED: Dukascopy BI5 returned 404 for weekday "
                        f"{day.isoformat()}: {url}"
                    ) from exc
                if exc.code not in TRANSIENT_HTTP_CODES:
                    if tmp.exists():
                        tmp.unlink()
                    raise DukascopyIngestError(
                        f"Non-retryable Dukascopy BI5 HTTP {exc.code}: {url}"
                    ) from exc
            except (URLError, TimeoutError, OSError, lzma.LZMAError, DukascopyIngestError) as exc:
                last_error = exc

            if tmp.exists():
                tmp.unlink()
            if attempt < self.retries:
                delay = min(8.0, 1.5 * (2 ** (attempt - 1)))
                LOGGER.warning(
                    "Transient Dukascopy BI5 failure for %s (attempt %d/%d); retrying in %.2fs: %s",
                    day.isoformat(), attempt, self.retries, delay, last_error,
                )
                time.sleep(delay)

        raise DukascopyIngestError(
            f"REAL_DATA_REQUIRED: failed to download Dukascopy BI5 data after "
            f"{self.retries} attempts: {url}: {last_error}"
        )

    def download_range(self, start: date, end: date, *, force: bool = False) -> list[DownloadedDay]:
        if end <= start:
            raise ValueError("end must be after start")

        downloaded: list[DownloadedDay] = []
        failures: dict[date, str] = {}
        days = []
        current = start
        while current < end:
            # Saturday is fully closed. Sunday is included because the FX market
            # reopens Sunday evening; a missing Sunday response must fail closed.
            if not self._is_saturday(current):
                days.append(current)
            current += timedelta(days=1)

        started_at = time.monotonic()
        total_days = len(days)
        total_batches = (total_days + self.batch_size - 1) // self.batch_size
        LOGGER.info(
            "Starting Dukascopy M1 ingest: start=%s end_exclusive=%s requested_days=%d "
            "batch_size=%d workers=%d",
            start.isoformat(), end.isoformat(), total_days, self.batch_size, self.workers,
        )

        def fetch(day: date) -> DownloadedDay | None:
            destination = self.raw_dir / f"{day:%Y-%m-%d}.json"
            url = self.url_for(day)
            try:
                if not self._download(url, destination, day=day, force=force):
                    return None
                return DownloadedDay(
                    day, destination, url, sha256_file(destination), destination.stat().st_size,
                    "Dukascopy JETTA v1 BID candles (JSON)",
                )
            except DukascopyIngestError as primary_error:
                legacy_destination = self.raw_dir / f"{day:%Y-%m-%d}.bi5"
                legacy_url = self.legacy_url_for(day)
                LOGGER.warning(
                    "JETTA unavailable for %s; attempting real Dukascopy BI5 fallback: %s",
                    day.isoformat(), primary_error,
                )
                if not self._download_legacy(legacy_destination, day=day, force=force):
                    return None
                return DownloadedDay(
                    day, legacy_destination, legacy_url, sha256_file(legacy_destination),
                    legacy_destination.stat().st_size,
                    "Dukascopy datafeed BID candles (BI5)",
                )

        # CI uses bounded batches plus resume-cache behavior so long historical pulls
        # remain restartable without turning expected Saturday gaps into network retries.
        # Download in small batches with bounded concurrency and a short pause.
        # This mirrors common Dukascopy client behavior and reduces the chance of
        # sustained transport resets while preserving resumability via raw cache.
        for batch_start in range(0, len(days), self.batch_size):
            batch = days[batch_start:batch_start + self.batch_size]
            with ThreadPoolExecutor(max_workers=self.workers) as executor:
                futures = {executor.submit(fetch, day): day for day in batch}
                for future in as_completed(futures):
                    day = futures[future]
                    try:
                        downloaded_day = future.result()
                    except DukascopyIngestError as exc:
                        # Keep processing later days. Successful raw files are saved
                        # to the run cache even when another trading day is down.
                        # The final fail-closed check below prevents incomplete data
                        # from reaching normalization or OOS evaluation.
                        failures[day] = str(exc)
                        LOGGER.error(
                            "Dukascopy day %s unavailable after retries; continuing so other "
                            "real source days can be cached: %s",
                            day.isoformat(), exc,
                        )
                        continue
                    if downloaded_day is not None:
                        downloaded.append(downloaded_day)
            completed_days = min(batch_start + len(batch), total_days)
            LOGGER.info(
                "Dukascopy ingest progress: batch=%d/%d processed_days=%d/%d "
                "ready_days=%d failed_days=%d elapsed_seconds=%.1f",
                batch_start // self.batch_size + 1,
                total_batches,
                completed_days,
                total_days,
                len(downloaded),
                len(failures),
                time.monotonic() - started_at,
            )
            if batch_start + self.batch_size < len(days) and self.batch_pause > 0:
                time.sleep(self.batch_pause)

        downloaded.sort(key=lambda item: item.day)
        if failures:
            LOGGER.error(
                "Dukascopy ingest incomplete: requested_days=%d ready_days=%d "
                "failed_days=%d elapsed_seconds=%.1f",
                total_days, len(downloaded), len(failures), time.monotonic() - started_at,
            )
            details = "; ".join(
                f"{day.isoformat()}: {message}"
                for day, message in sorted(failures.items())[:5]
            )
            raise DukascopyIngestError(
                f"REAL_DATA_REQUIRED: failed to download {len(failures)} weekday(s); "
                f"no incomplete dataset will be built. First failures: {details}"
            )
        if not downloaded:
            raise DukascopyIngestError("REAL_DATA_REQUIRED: no real Dukascopy files were downloaded")
        source_counts: dict[str, int] = {}
        for item in downloaded:
            source_counts[item.source] = source_counts.get(item.source, 0) + 1
        LOGGER.info(
            "Dukascopy ingest complete: requested_days=%d ready_days=%d "
            "source_days=%s elapsed_seconds=%.1f",
            total_days,
            len(downloaded),
            json.dumps(source_counts, sort_keys=True),
            time.monotonic() - started_at,
        )
        return downloaded

    @staticmethod
    def decode_m1(path: str | Path, day: date) -> pd.DataFrame:
        # Backward-compatible reader for legacy Dukascopy BI5 fixtures/files.
        raw = Path(path).read_bytes()
        if raw.startswith(b"\xfd7zXZ") or Path(path).suffix.lower() == ".bi5":
            try:
                payload = lzma.decompress(raw)
            except lzma.LZMAError as exc:
                raise DukascopyIngestError(f"Invalid BI5 LZMA payload for {day}") from exc
            record_size = 24
            if len(payload) % record_size != 0:
                raise DukascopyIngestError(f"Invalid BI5 payload length for {day}: {len(payload)}")
            rows = []
            day_start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
            for offset in range(0, len(payload), record_size):
                seconds, open_i, close_i, low_i, high_i, volume = struct.unpack(">IIIIIf", payload[offset:offset + record_size])
                rows.append((
                    day_start + timedelta(seconds=int(seconds)),
                    open_i / 100000.0,
                    high_i / 100000.0,
                    low_i / 100000.0,
                    close_i / 100000.0,
                    float(volume),
                    0.0,
                ))
            return pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume", "spread"])

        data = json.loads(Path(path).read_text(encoding="utf-8"))
        required = {"timestamp", "multiplier", "times", "shift", "open", "high", "low", "close", "opens", "highs", "lows", "closes", "volumes"}
        missing = required.difference(data)
        if missing:
            raise DukascopyIngestError(f"Invalid JETTA candle payload for {day}: missing {sorted(missing)}")

        times = data["times"]
        opens = data["opens"]
        highs = data["highs"]
        lows = data["lows"]
        closes = data["closes"]
        volumes = data["volumes"]
        n = len(times)
        if not all(len(column) == n for column in (opens, highs, lows, closes, volumes)):
            raise DukascopyIngestError(f"Invalid JETTA candle payload for {day}: column length mismatch")
        if n == 0:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "spread"])

        multiplier = float(data["multiplier"])
        shift = int(data["shift"])
        timestamp = int(data["timestamp"])
        open_units = round(float(data["open"]) / multiplier)
        high_units = round(float(data["high"]) / multiplier)
        low_units = round(float(data["low"]) / multiplier)
        close_units = round(float(data["close"]) / multiplier)
        rows: list[tuple[datetime, float, float, float, float, float, float]] = []

        for i in range(n):
            delta = int(times[i])
            timestamp += delta * shift
            open_units += int(opens[i])
            high_units += int(highs[i])
            low_units += int(lows[i])
            close_units += int(closes[i])
            rows.append(
                (
                    datetime.fromtimestamp(timestamp / 1000.0, tz=timezone.utc),
                    open_units * multiplier,
                    high_units * multiplier,
                    low_units * multiplier,
                    close_units * multiplier,
                    float(volumes[i]),
                    float("nan"),
                )
            )

        return pd.DataFrame(
            rows,
            columns=["timestamp", "open", "high", "low", "close", "volume", "spread"],
        )

    def build_m1(self, files: list[DownloadedDay]) -> pd.DataFrame:
        if not files:
            raise DukascopyIngestError("REAL_DATA_REQUIRED: no real M1 files available")

        frames = []
        for item in files:
            frame = self.decode_m1(item.path, item.day)
            if frame.empty:
                if self._is_saturday(item.day):
                    continue
                raise DukascopyIngestError(
                    f"REAL_DATA_REQUIRED: empty real M1 response on weekday {item.day.isoformat()}"
                )
            frames.append(frame)

        if not frames:
            raise DukascopyIngestError("REAL_DATA_REQUIRED: no non-empty real M1 data available")

        raw = pd.concat(frames, ignore_index=True)
        report = validate_ohlcv(
            raw, symbol="EURUSD", timeframe="M1", require_complete_bars=True
        )
        if report.status != "PASS":
            raise DukascopyIngestError(
                f"REAL_DATA_REQUIRED: source validation failed: {report.to_dict()}"
            )
        return canonicalize_ohlcv(raw, symbol="EURUSD", source="Dukascopy")

    def write_dataset(
        self,
        m1: pd.DataFrame,
        *,
        dataset_id: str,
        files: list[DownloadedDay],
    ) -> dict[str, object]:
        output = self.normalized_dir / f"EURUSD_M1_{dataset_id}.csv"
        m1.to_csv(output, index=False)
        source_hash = hashlib.sha256(
            "".join(f.sha256 for f in files).encode("ascii")
        ).hexdigest()
        report = validate_ohlcv(
            m1, symbol="EURUSD", timeframe="M1", require_complete_bars=True
        )
        if report.status != "PASS":
            raise DukascopyIngestError(
                f"REAL_DATA_REQUIRED: normalized dataset failed validation: {report.to_dict()}"
            )
        sources = sorted({item.source for item in files})
        source = sources[0] if len(sources) == 1 else "Dukascopy real EURUSD M1 (JETTA JSON + legacy BI5 fallback)"
        manifest = build_manifest(
            m1,
            dataset_id=dataset_id,
            symbol="EURUSD",
            timeframe="M1",
            source=source,
            source_hash=source_hash,
            quality_status=report.status,
            output_path=self.normalized_dir / f"EURUSD_M1_{dataset_id}.manifest.json",
            dataset_path=output,
        )
        return {"dataset": output, "manifest": manifest, "quality": report.to_dict()}


def ingest_m1(
    start: date,
    end: date,
    output_dir: str | Path,
    *,
    force: bool = False,
    timeout: int = 20,
    retries: int = 4,
    workers: int = 4,
    batch_size: int = 10,
    batch_pause: float = 1.0,
) -> dict[str, object]:
    ingestor = DukascopyM1Ingestor(
        output_dir,
        timeout=timeout,
        retries=retries,
        workers=workers,
        batch_size=batch_size,
        batch_pause=batch_pause,
    )
    files = ingestor.download_range(start, end, force=force)
    dataset_id = f"{start:%Y%m%d}_{(end - timedelta(days=1)):%Y%m%d}"
    m1 = ingestor.build_m1(files)
    return ingestor.write_dataset(m1, dataset_id=dataset_id, files=files)


def _parse_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download and validate real Dukascopy EURUSD data")
    parser.add_argument("--symbol", default="EURUSD", choices=["EURUSD"])
    parser.add_argument("--timeframe", default="M1", choices=["M1", "M5", "M15"])
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", default="data/real")
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--manifest", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--resume", action="store_true", help="Reuse existing raw files; default behavior")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--batch-pause", type=float, default=1.0)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        result = ingest_m1(
            _parse_date(args.start),
            _parse_date(args.end),
            args.output,
            force=args.force,
            timeout=args.timeout,
            retries=args.retries,
            workers=args.workers,
            batch_size=args.batch_size,
            batch_pause=args.batch_pause,
        )
        if args.timeframe != "M1":
            m1 = pd.read_csv(result["dataset"], parse_dates=["timestamp"])
            target = resample_ohlcv(m1, "5min" if args.timeframe == "M5" else "15min", symbol="EURUSD", source="Dukascopy")
            out = (
                Path(args.output)
                / "normalized"
                / f"EURUSD_{args.timeframe}_{_parse_date(args.start):%Y%m%d}_"
                f"{(_parse_date(args.end) - timedelta(days=1)):%Y%m%d}.csv"
            )
            target.to_csv(out, index=False)
            report = validate_ohlcv(
                target, symbol="EURUSD", timeframe=args.timeframe,
                require_complete_bars=True,
            )
            if report.status != "PASS":
                raise DukascopyIngestError(
                    f"REAL_DATA_REQUIRED: resampled dataset failed validation: {report.to_dict()}"
                )
            m15_manifest = build_manifest(
                target,
                dataset_id=f"{_parse_date(args.start):%Y%m%d}_{(_parse_date(args.end) - timedelta(days=1)):%Y%m%d}",
                symbol="EURUSD",
                timeframe=args.timeframe,
                source=f"Dukascopy JETTA v1 BID candles resampled to {args.timeframe}",
                source_hash=str(result["manifest"]["source_hash"]),
                quality_status=report.status,
                output_path=Path(args.output) / "normalized" / f"EURUSD_{args.timeframe}_{_parse_date(args.start):%Y%m%d}_{(_parse_date(args.end) - timedelta(days=1)):%Y%m%d}.manifest.json",
                dataset_path=out,
            )
            print(m15_manifest)
        else:
            print(result["quality"])
            if args.manifest:
                print(result["manifest"])
        return 0
    except DukascopyIngestError as exc:
        LOGGER.error(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
