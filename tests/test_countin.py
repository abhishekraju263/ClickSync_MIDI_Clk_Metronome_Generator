"""Unit tests for the manual-mode count-in lead-in."""

import pytest

from bandclick.core.countin import countin_lead_in_seconds


def test_lead_in_is_one_quarter_for_4_4():
    # 4/4 last group = 1 quarter = 24 pulses; 120 BPM -> 0.5 s
    assert countin_lead_in_seconds((1, 1, 1, 1), 4, 120.0) == pytest.approx(0.5)


def test_lead_in_uses_last_group_for_compound_meter():
    # 6/8 (3+3): last group is a dotted quarter = 36 pulses; 120 BPM -> 0.75 s
    assert countin_lead_in_seconds((3, 3), 8, 120.0) == pytest.approx(0.75)


def test_lead_in_uses_last_group_for_7_8():
    # 7/8 (3+2+2): last group is 2 eighths = quarter; 120 BPM -> 0.5 s
    assert countin_lead_in_seconds((3, 2, 2), 8, 120.0) == pytest.approx(0.5)


def test_lead_in_uses_final_long_group_for_7_8_alt():
    # 7/8 (2+2+3): last group is 3 eighths = dotted quarter; 120 BPM -> 0.75 s
    assert countin_lead_in_seconds((2, 2, 3), 8, 120.0) == pytest.approx(0.75)


def test_lead_in_3_4_is_one_quarter():
    assert countin_lead_in_seconds((1, 1, 1), 4, 120.0) == pytest.approx(0.5)


def test_lead_in_scales_with_tempo():
    assert countin_lead_in_seconds((1, 1, 1, 1), 4, 60.0) == pytest.approx(1.0)
    assert countin_lead_in_seconds((1, 1, 1, 1), 4, 240.0) == pytest.approx(0.25)


def test_non_positive_bpm_returns_zero():
    assert countin_lead_in_seconds((1, 1, 1, 1), 4, 0.0) == 0.0
    assert countin_lead_in_seconds((1, 1, 1, 1), 4, -120.0) == 0.0