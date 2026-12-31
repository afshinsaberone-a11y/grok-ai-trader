from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from scripts.audit_histdata_multiyear_timezone import (
    comparison_windows,
    dst_boundaries,
    evaluate,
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


def test_eleven_windows_are_inside_compact_reference_spans() -> None:
    for year in (2022, 2023, 2024, 2025):
        spans = reference_spans(year)
        windows = comparison_windows(year)
        assert len(windows) == 11
        assert {str(w["window"]) for w in windows} == {
            "winter_january", "spring_pre_dst", "spring_post_dst",
            "june_mid", "summer_early_july", "summer_mid_july", "july_late",
            "august_mid", "september_mid", "autumn_pre_dst_end", "autumn_post_dst_end",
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





def test_adjacent_month_controls_use_second_and_fourth_tuesdays() -> None:
    for year in (2022, 2023, 2024, 2025):
        by_name = {str(w["window"]): w for w in comparison_windows(year)}
        for name, month, occurrence in (
            ("june_mid", 6, 2),
            ("july_late", 7, 4),
            ("august_mid", 8, 2),
            ("september_mid", 9, 2),
        ):
            expected = nth_weekday(year, month, 1, occurrence)
            window = by_name[name]
            assert window["start_utc"].date() == expected
            assert window["end_utc"].date() == expected + timedelta(days=3)
            assert window["reference_span"] == "summer_extended"


def test_summer_mapping_comparison_distinguishes_fixed_est_from_new_york() -> None:
    local = datetime(2024, 7, 10, 12, 0)
    values = (1.1, 1.1001, 1.0999, 1.10005)
    ny_utc = local.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
    window = {
        "year": 2024,
        "window": "summer_fixture",
        "start_utc": ny_utc,
        "end_utc": ny_utc + timedelta(minutes=1),
    }
    reference = {ny_utc: values}

    ny = evaluate([(local, values)], reference, window, "america_new_york")
    fixed = evaluate([(local, values)], reference, window, "fixed_est")

    assert ny["common_timestamps"] == 1
    assert ny["exact_ohlc_matches"] == 1
    assert fixed["common_timestamps"] == 0


def test_conflicting_histdata_rows_are_excluded_not_selected() -> None:
    local = datetime(2024, 7, 10, 12, 0)
    values_a = (1.1, 1.1001, 1.0999, 1.10005)
    values_b = (1.1, 1.1002, 1.0998, 1.10005)
    ny_utc = local.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
    window = {
        "year": 2024,
        "window": "duplicate_fixture",
        "start_utc": ny_utc,
        "end_utc": ny_utc + timedelta(minutes=1),
    }
    result = evaluate([(local, values_a), (local, values_b)], {ny_utc: values_a}, window, "america_new_york")

    assert result["hist_conflicting_duplicate_timestamps"] == 1
    assert result["overlapping_conflicting_duplicate_timestamp_groups_excluded"] == 1
    assert result["common_timestamps"] == 0
