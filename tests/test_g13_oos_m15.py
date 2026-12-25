import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from research.optimization.g13_oos_m15 import (
    OOS_END, OOS_START, canonical_hash, prep_oos, verify_data_manifest,
)

HANDOFF = Path('artifacts/g13/frozen/g13-candidate-handoff-m15.json')


def test_frozen_handoff_hashes_and_count():
    h = json.loads(HANDOFF.read_text(encoding='utf-8'))
    assert h['validation_qualified_count'] == 16
    assert len(h['candidates']) == 16
    for c in h['candidates']:
        assert c['config_hash'] == canonical_hash(c['params'])


def test_oos_window_is_2026_only():
    assert OOS_START == pd.Timestamp('2026-01-01', tz='UTC')
    assert OOS_END == pd.Timestamp('2027-01-01', tz='UTC')


def test_oos_prep_keeps_only_warmup_and_oos(tmp_path):
    p = tmp_path / 'x.csv'
    rows = []
    for day in ('2025-12-31 23:45:00+00:00', '2026-01-01 00:00:00+00:00', '2026-12-31 23:45:00+00:00', '2027-01-01 00:00:00+00:00'):
        rows.append({'timestamp': day, 'open': 1.1, 'high': 1.2, 'low': 1.0, 'close': 1.1})
    pd.DataFrame(rows).to_csv(p, index=False)
    d = prep_oos(pd.read_csv(p))
    assert d.index.min() == pd.Timestamp('2025-12-31 23:45:00+00:00')
    assert d.index.max() == pd.Timestamp('2026-12-31 23:45:00+00:00')
    assert (d.index.year == 2027).sum() == 0

def _write_verified_m15_inputs(tmp_path: Path):
    data_path = tmp_path / "EURUSD_M15_fixture.csv"
    manifest_path = tmp_path / "EURUSD_M15_fixture.manifest.json"
    frame = pd.DataFrame({
        "timestamp": ["2026-01-05T00:00:00+00:00", "2026-01-05T00:15:00+00:00"],
        "open": [1.1, 1.1], "high": [1.2, 1.2],
        "low": [1.0, 1.0], "close": [1.1, 1.1],
        "volume": [1.0, 1.0], "spread": [float("nan"), float("nan")],
    })
    frame.to_csv(data_path, index=False)
    timestamps = pd.to_datetime(frame["timestamp"], utc=True)
    manifest = {
        "symbol": "EURUSD",
        "timeframe": "M15",
        "source": "Dukascopy JETTA real M1 -> session-aware M15 resample",
        "quality_status": "PASS",
        "rows": len(frame),
        "start": timestamps.min().isoformat(),
        "end": timestamps.max().isoformat(),
        "data_sha256": hashlib.sha256(data_path.read_bytes()).hexdigest(),
        "source_hash": "a" * 64,
        "parent_manifest_sha256": "b" * 64,
        "parent_data_sha256": "c" * 64,
    }
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    return data_path, manifest_path, frame


def test_oos_data_manifest_is_bound_to_actual_m15_bytes(tmp_path: Path):
    data_path, manifest_path, frame = _write_verified_m15_inputs(tmp_path)
    provenance = verify_data_manifest(data_path, manifest_path, frame)
    assert provenance["status"] == "VERIFIED"
    assert provenance["symbol"] == "EURUSD"
    assert provenance["timeframe"] == "M15"
    assert provenance["synthetic_data"] is False
    assert provenance["dataset_sha256"] == hashlib.sha256(data_path.read_bytes()).hexdigest()
    assert provenance["manifest_sha256"] == hashlib.sha256(manifest_path.read_bytes()).hexdigest()


def test_oos_data_manifest_rejects_tampered_dataset_bytes(tmp_path: Path):
    data_path, manifest_path, frame = _write_verified_m15_inputs(tmp_path)
    data_path.write_text(data_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="G13_OOS_DATASET_SHA256_MISMATCH"):
        verify_data_manifest(data_path, manifest_path, frame)


def test_oos_data_manifest_is_mandatory(tmp_path: Path):
    data_path, _manifest_path, frame = _write_verified_m15_inputs(tmp_path)
    with pytest.raises(RuntimeError, match="G13_OOS_DATA_MANIFEST_REQUIRED"):
        verify_data_manifest(data_path, None, frame)
