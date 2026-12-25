"""
Tap-tempo arithmetic (pure and testable).

The tap window keeps the most recent ``max_taps`` timestamps and averages the
intervals between consecutive taps, so a single tap or an irregular roll does
not produce a divide-by-zero or a stale estimate.
"""

from __future__ import annotations

from typing import Iterable, Optional

MIN_BPM = 20.0
MAX_BPM = 300.0
DEFAULT_MAX_TAPS = 4


def estimate_tap_bpm(
    timestamps: Iterable[float],
    max_taps: int = DEFAULT_MAX_TAPS,
) -> Optional[float]:
    """Return BPM from tap timestamps, or ``None`` when fewer than two taps exist."""
    stamps = [float(t) for t in list(timestamps)[-max_taps:]]
    if len(stamps) < 2:
        return None

    intervals = [later - earlier for earlier, later in zip(stamps, stamps[1:])]
    avg_interval = sum(intervals) / len(intervals)
    if avg_interval <= 0.0:
        return None

    return max(MIN_BPM, min(MAX_BPM, 60.0 / avg_interval))