from __future__ import annotations

import io
import lzma
import struct
from datetime import date

import pandas as pd
import pytest
from botocore.exceptions import ClientError

from research.real_data.dukascopy_s3_ticks import (
    DukascopyS3Error,
    DukascopyS3TickIngestor,
    aggregate_ticks_to_m1,
    decode_tick_bi5,
    s3_key_for,
)


def pack_ticks(rows):
    return lzma.compress(b"".join(struct.pack(">IIIff", *row) for row in rows))


def test_s3_key_uses_zero_based_month():
    assert s3_key_for(date(2025, 1, 6)) == "EURUSD/2025/00/06_ticks.bi5"
    assert s3_key_for(date(2025, 12, 1)) == "EURUSD/2025/11/01_ticks.bi5"


def test_decode_scales_eurusd_prices_and_builds_utc_timestamps():
    day = date(2025, 1, 6)
    ticks = decode_tick_bi5(
        pack_ticks([(1000, 110010, 110000, 1.25, 1.50), (2000, 110012, 110002, 1.0, 1.25)]),
        day,
    )
    assert len(ticks) == 2
    assert ticks.loc[0, "timestamp"] == pd.Timestamp("2025-01-06T00:00:01Z")
    assert ticks.loc[0, "ask"] == pytest.approx(1.10010)
    assert ticks.loc[0, "bid"] == pytest.approx(1.10000)
    assert ticks.loc[1, "bid_volume"] == pytest.approx(1.25)


def test_decode_rejects_truncated_record():
    with pytest.raises(DukascopyS3Error, match="multiple of 20"):
        decode_tick_bi5(lzma.compress(b"not-a-20-byte-record"), date(2025, 1, 6))


def test_decode_rejects_crossed_market():
    with pytest.raises(DukascopyS3Error, match="Crossed BID/ASK"):
        decode_tick_bi5(pack_ticks([(1000, 110000, 110010, 1.0, 1.0)]), date(2025, 1, 6))


def test_aggregate_uses_bid_ohlc_tick_count_and_mean_spread():
    ticks = pd.DataFrame({
        "timestamp": pd.to_datetime(["2025-01-06T00:00:01Z", "2025-01-06T00:00:30Z"], utc=True),
        "ask": [1.10010, 1.10012],
        "bid": [1.10000, 1.10002],
        "ask_volume": [1.0, 1.0],
        "bid_volume": [2.0, 2.0],
    })
    row = aggregate_ticks_to_m1(ticks).iloc[0]
    assert row["timestamp"] == pd.Timestamp("2025-01-06T00:00:00Z")
    assert row["open"] == pytest.approx(1.10000)
    assert row["high"] == pytest.approx(1.10002)
    assert row["low"] == pytest.approx(1.10000)
    assert row["close"] == pytest.approx(1.10002)
    assert row["volume"] == 2.0
    assert row["spread"] == pytest.approx(0.00010)


def test_get_object_sends_requester_pays_and_caches_verified_bytes(tmp_path):
    day = date(2025, 1, 6)
    payload = pack_ticks([(1000, 110010, 110000, 1.0, 1.0)])

    class FakeS3:
        def __init__(self):
            self.calls = []

        def get_object(self, **kwargs):
            self.calls.append(kwargs)
            return {"Body": io.BytesIO(payload)}

    client = FakeS3()
    ingestor = DukascopyS3TickIngestor(tmp_path, s3_client=client)
    result = ingestor.download_day(day)
    assert result is not None
    assert client.calls == [{
        "Bucket": "cfg-public-proper-wallaby",
        "Key": "EURUSD/2025/00/06_ticks.bi5",
        "RequestPayer": "requester",
    }]
    assert result.path.read_bytes() == payload
    assert ingestor.download_day(day) == result
    assert len(client.calls) == 1


def test_missing_s3_key_is_recorded_as_missing(tmp_path):
    class MissingS3:
        def get_object(self, **kwargs):
            raise ClientError({
                "Error": {"Code": "NoSuchKey", "Message": "missing"},
                "ResponseMetadata": {"HTTPStatusCode": 404},
            }, "GetObject")

    ingestor = DukascopyS3TickIngestor(tmp_path, s3_client=MissingS3())
    assert ingestor.download_day(date(2025, 1, 6)) is None
