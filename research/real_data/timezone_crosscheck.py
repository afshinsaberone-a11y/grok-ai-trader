"""Verify HistData fixed-EST (no DST) source timestamps against UTC targets."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

TARGETS = [
    datetime(2026, 7, 5, 22, 31, tzinfo=timezone.utc),
    datetime(2026, 7, 5, 22, 32, tzinfo=timezone.utc),
    datetime(2026, 7, 5, 22, 34, tzinfo=timezone.utc),
    datetime(2026, 7, 5, 22, 35, tzinfo=timezone.utc),
]
HISTDATA_FIXED_EST = timezone(timedelta(hours=-5), name="EST")


def main() -> int:
    print("TIMEZONE_POLICY=HistData fixed EST (UTC-05:00; no DST adjustment)")
    print("UTC_TARGET_TO_HISTDATA_SOURCE_LOCAL=")
    for target in TARGETS:
        local = target.astimezone(HISTDATA_FIXED_EST)
        print(f"  {target.isoformat()} -> {local.strftime('%Y-%m-%d %H:%M:%S %z %Z')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
