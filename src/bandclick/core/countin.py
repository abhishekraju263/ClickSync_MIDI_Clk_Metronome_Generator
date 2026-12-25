"""
Manual-mode count-in lead-in timing.

The count-in treats one SPACE press per beat group. The final press marks the
start of the last group in the bar, so the metronome should begin one
last-group duration later (the next downbeat) instead of on the final tap.
"""

from __future__ import annotations

from typing import Tuple

from bandclick.core.meters import PPQN


def countin_lead_in_seconds(grouping: Tuple[int, ...], denominator: int, bpm: float) -> float:
    """Seconds between the last count-in tap and the next downbeat.

    ``grouping`` is in denominator units (e.g. ``(3, 2, 2)`` for 7/8), and each
    group's duration is ``group * (96 // denominator)`` 24-PPQN pulses.
    """
    if bpm <= 0.0:
        return 0.0
    unit_pulses = 96 // denominator
    last_group_pulses = grouping[-1] * unit_pulses
    return last_group_pulses * 60.0 / (bpm * PPQN)