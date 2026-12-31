from __future__ import annotations

import pytest

from scripts.audit_histdata_duplicate_variants import TOLERANCE, _within_tolerance


def test_exact_half_pip_boundary_is_included() -> None:
    assert _within_tolerance(TOLERANCE)


def test_float_rounding_around_half_pip_boundary_is_included() -> None:
    assert _within_tolerance(TOLERANCE + 5e-13)


def test_value_materially_over_half_pip_boundary_is_rejected() -> None:
    assert not _within_tolerance(TOLERANCE + 1e-9)
