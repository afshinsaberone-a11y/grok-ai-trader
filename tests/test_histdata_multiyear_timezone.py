from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from scripts.audit_histdata_multiyear_timezone import (
    comparison_windows,
    dst_boundaries,
    nth_weekday,
    reference_spans,
)


def test_dst_boundaries_match_known_us_rules() -> None:
    assert dst_boundaries(2022) == (date(2022, 3, 13), date(2022, 11, 6))
    assert dst_boundaries(2023) == (date(2023, 3, 12), date(2023, 11, 5))
    assert dst_boundaries(2024) == (date(2024, 3, 10), date(2024, 11, 3))
    assert dst_boundaries(2025) == (date(2025, 3, 9), date(2025, 11, 2))


def test_nth_weekday_rejects_nonexistent_occurrence() -> None:
    try:
        nth_weekday(2025, 2, 6, 5)
    except ValueError as exc:
        assert "does not exist" in str(exc)
    else:
        raise AssertionError("Expected nonexistent weekday occurrence to fail")


def test_six_windows_are_inside_compact_reference_spans() -> None:
    for year in (2022, 2023, 2024, 2025):
        spans = reference_spans(year)
        windows = comparison_windows(year)
        assert len(windows) == 7
        assert {str(w["window"]) for w in windows} == {
            "winter_january", "spring_pre_dst", "spring_post_dst",
            "summer_early_july", "summer_mid_july", "autumn_pre_dst_end", "autumn_post_dst_end",
        }
        for window in windows:
            start = window["start_utc"]
            end = window["end_utc"]
            span_start, span_end = spans[str(window["reference_span"])]
            assert datetime.combine(span_start, datetime.min.time(), timezone.utc) <= start
            assert end <= datetime.combine(span_end, datetime.min.time(), timezone.utc)
            assert end > start


def test_pre_and_post_dst_windows_do_not_touch_transition_sunday() -> None:
    for year in (2022, 2023, 2024, 2025):
        dst_start, dst_end = dst_boundaries(year)
        by_name = {str(w["window"]): w for w in comparison_windows(year)}
        spring_pre = by_name["spring_pre_dst"]
        spring_post = by_name["spring_post_dst"]
        autumn_pre = by_name["autumn_pre_dst_end"]
        autumn_post = by_name["autumn_post_dst_end"]
        assert spring_pre["end_utc"].date() < dst_start
        assert spring_post["start_utc"].date() > dst_start
        assert autumn_pre["end_utc"].date() < dst_end
        assert autumn_post["start_utc"].date() > dst_end
