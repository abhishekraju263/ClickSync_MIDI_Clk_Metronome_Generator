"""Unit tests for the tap-tempo estimator."""

import pytest

from bandclick.core.tap import estimate_tap_bpm


def test_two_taps_at_half_second():
    assert estimate_tap_bpm([0.0, 0.5]) == pytest.approx(120.0)


def test_three_taps_at_six_tenths():
    assert estimate_tap_bpm([0.0, 0.6, 1.2]) == pytest.approx(100.0)


def test_four_tap_rolling_average():
    # Intervals 0.5, 0.5, 0.25 -> average 0.416666... -> 144 BPM
    assert estimate_tap_bpm([0.0, 0.5, 1.0, 1.25]) == pytest.approx(
        60.0 / ((0.5 + 0.5 + 0.25) / 3.0)
    )


def test_single_or_no_tap_returns_none():
    assert estimate_tap_bpm([]) is None
    assert estimate_tap_bpm([1.0]) is None


def test_identical_timestamps_return_none():
    assert estimate_tap_bpm([0.5, 0.5]) is None


def test_clamps_to_20_300():
    assert estimate_tap_bpm([0.0, 0.01]) == 300.0
    assert estimate_tap_bpm([0.0, 10.0]) == 20.0


def test_older_taps_are_trimmed():
    # With a 2-tap window the long history must not affect the result.
    ts = [i * 1.0 for i in range(100)] + [100.0, 100.5]
    assert estimate_tap_bpm(ts, max_taps=2) == pytest.approx(120.0)