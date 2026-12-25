"""
Musical time signatures, custom beat groupings, and 24-PPQN subdivision grids.

All musical positions are represented in exact integer 24-PPQN MIDI clock pulses
(1 quarter note = 24 pulses, 1 eighth note = 12 pulses, 1 sixteenth note = 6 pulses,
1 eighth-note triplet = 8 pulses).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import List, Tuple

PPQN = 24
VALID_DENOMINATORS = (1, 2, 4, 8, 16)


class ClickKind(str, Enum):
    """Role of a click event within a bar."""

    ACCENT = "accent"          # Bar downbeat (or user-accented main beat)
    MAIN_BEAT = "main_beat"    # Non-accented main beat / group start
    SUBDIVISION = "subdivision"  # Subdivision between main beats


class SubdivisionMode(str, Enum):
    """Supported rhythmic subdivision modes."""

    NONE = "none"              # Main beats / group starts only
    EIGHTH = "eighth"          # Every 12 pulses (eighth-note grid)
    TRIPLET = "triplet"        # 3 subdivisions per main beat (when integer divisible) or 8-pulse triplets
    SIXTEENTH = "sixteenth"    # Every 6 pulses (sixteenth-note grid)


@dataclass(frozen=True)
class GridEvent:
    """Single click event at an exact PPQN pulse offset inside one bar."""

    pulse_offset: int
    kind: ClickKind
    group_index: int
    beat_number: int  # 1-based main-beat index inside the bar


@dataclass(frozen=True)
class TimeSignatureConfig:
    """Validated time signature with custom beat grouping and per-group accents."""

    numerator: int
    denominator: int
    grouping: Tuple[int, ...]
    group_accents: Tuple[bool, ...]
    subdivision: SubdivisionMode = SubdivisionMode.NONE

    def __post_init__(self) -> None:
        if self.numerator < 1 or self.numerator > 32:
            raise ValueError(f"Numerator must be between 1 and 32, got {self.numerator}.")
        if self.denominator not in VALID_DENOMINATORS:
            raise ValueError(
                f"Denominator must be one of {VALID_DENOMINATORS}, got {self.denominator}."
            )
        if not self.grouping:
            raise ValueError("Beat grouping cannot be empty.")
        if any(g <= 0 for g in self.grouping):
            raise ValueError(f"All grouping values must be positive integers, got {self.grouping}.")
        if sum(self.grouping) != self.numerator:
            raise ValueError(
                f"Beat grouping {self.grouping} sums to {sum(self.grouping)}, "
                f"expected {self.numerator} for {self.numerator}/{self.denominator}."
            )
        if len(self.group_accents) != len(self.grouping):
            raise ValueError(
                f"group_accents length ({len(self.group_accents)}) must match "
                f"grouping length ({len(self.grouping)})."
            )

    @property
    def pulses_per_denominator_unit(self) -> int:
        """Exact number of 24-PPQN pulses per single denominator unit."""
        # 4/D * 24 = 96 / D; exact integer for D in {1, 2, 4, 8, 16}.
        return 96 // self.denominator

    @property
    def bar_pulses(self) -> int:
        """Total 24-PPQN pulses in one complete bar."""
        return self.numerator * self.pulses_per_denominator_unit

    @property
    def label(self) -> str:
        grouping_str = "+".join(str(g) for g in self.grouping)
        return f"{self.numerator}/{self.denominator} ({grouping_str})"


def default_grouping_for(numerator: int, denominator: int) -> Tuple[int, ...]:
    """Return sensible default beat grouping for standard and compound/odd meters."""
    if denominator == 8:
        if numerator == 5:
            return (3, 2)
        if numerator == 6:
            return (3, 3)
        if numerator == 7:
            return (2, 2, 3)
        if numerator == 9:
            return (3, 3, 3)
        if numerator == 12:
            return (3, 3, 3, 3)
        if numerator % 3 == 0:
            return tuple([3] * (numerator // 3))
        if numerator % 2 == 0:
            return tuple([2] * (numerator // 2))
        # General odd /8 meter: groups of 2 ending in 3
        groups = [2] * ((numerator - 3) // 2) + [3]
        return tuple(groups) if numerator >= 3 else (numerator,)

    if denominator == 16:
        if numerator % 4 == 0:
            return tuple([4] * (numerator // 4))
        if numerator == 7:
            return (2, 2, 3)
        if numerator == 5:
            return (2, 3)

    return tuple([1] * numerator)


def default_accents_for(grouping: Tuple[int, ...]) -> Tuple[bool, ...]:
    """Accent beat 1 (downbeat) by default; remaining main beats are normal."""
    return tuple(i == 0 for i in range(len(grouping)))


def parse_grouping_string(text: str, expected_numerator: int) -> Tuple[int, ...]:
    """
    Parse a custom beat grouping string like '2+2+3', '3+2+2', or '2, 2, 3'.
    Raises ValueError on invalid format or mismatched sum.
    """
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Grouping string cannot be empty.")

    parts = [p for p in re.split(r"[+,\s]+", cleaned) if p]
    try:
        values = tuple(int(p) for p in parts)
    except ValueError as exc:
        raise ValueError(f"Invalid beat grouping '{text}': expected positive integers separated by '+'.") from exc

    if any(v <= 0 for v in values):
        raise ValueError(f"All beat group sizes must be > 0, got {values}.")
    if sum(values) != expected_numerator:
        raise ValueError(
            f"Grouping {'+'.join(str(v) for v in values)} sums to {sum(values)}, "
            f"but time signature numerator is {expected_numerator}."
        )
    return values


def build_bar_grid(config: TimeSignatureConfig) -> List[GridEvent]:
    """
    Construct the ordered list of GridEvent items for one bar in 24-PPQN resolution.
    Main-beat boundaries take precedence over subdivisions at identical pulse offsets.
    """
    unit_pulses = config.pulses_per_denominator_unit
    bar_pulses = config.bar_pulses

    # 1. Compute main beat pulse offsets from beat grouping
    main_beat_map: dict[int, GridEvent] = {}
    cursor = 0
    for idx, group_units in enumerate(config.grouping):
        kind = ClickKind.ACCENT if config.group_accents[idx] else ClickKind.MAIN_BEAT
        main_beat_map[cursor] = GridEvent(
            pulse_offset=cursor,
            kind=kind,
            group_index=idx,
            beat_number=idx + 1,
        )
        cursor += group_units * unit_pulses

    events: dict[int, GridEvent] = dict(main_beat_map)

    # 2. Add subdivisions if requested
    if config.subdivision == SubdivisionMode.EIGHTH:
        step = 12  # 1 eighth note = 12 pulses
        _add_uniform_subdivisions(events, main_beat_map, step, bar_pulses)
    elif config.subdivision == SubdivisionMode.SIXTEENTH:
        step = 6  # 1 sixteenth note = 6 pulses
        _add_uniform_subdivisions(events, main_beat_map, step, bar_pulses)
    elif config.subdivision == SubdivisionMode.TRIPLET:
        # Place 3 equal subdivisions inside each main beat group when cleanly divisible,
        # otherwise fall back to standard 8-pulse triplet-eighth grid within each group.
        sorted_starts = sorted(main_beat_map.keys())
        for i, start in enumerate(sorted_starts):
            end = sorted_starts[i + 1] if i + 1 < len(sorted_starts) else bar_pulses
            group_len = end - start
            step = group_len // 3 if group_len % 3 == 0 and group_len >= 3 else 8
            pos = start + step
            parent = main_beat_map[start]
            while pos < end:
                if pos not in events:
                    events[pos] = GridEvent(
                        pulse_offset=pos,
                        kind=ClickKind.SUBDIVISION,
                        group_index=parent.group_index,
                        beat_number=parent.beat_number,
                    )
                pos += step

    return [events[p] for p in sorted(events.keys())]


def _add_uniform_subdivisions(
    events: dict[int, GridEvent],
    main_beat_map: dict[int, GridEvent],
    step: int,
    bar_pulses: int,
) -> None:
    sorted_starts = sorted(main_beat_map.keys())
    current_group_idx = 0
    for pulse in range(0, bar_pulses, step):
        while (
            current_group_idx + 1 < len(sorted_starts)
            and pulse >= sorted_starts[current_group_idx + 1]
        ):
            current_group_idx += 1
        if pulse not in events:
            parent = main_beat_map[sorted_starts[current_group_idx]]
            events[pulse] = GridEvent(
                pulse_offset=pulse,
                kind=ClickKind.SUBDIVISION,
                group_index=parent.group_index,
                beat_number=parent.beat_number,
            )


COMMON_TIME_SIGNATURES: List[Tuple[str, int, int, Tuple[int, ...]]] = [
    ("4/4", 4, 4, (1, 1, 1, 1)),
    ("3/4", 3, 4, (1, 1, 1)),
    ("2/4", 2, 4, (1, 1)),
    ("6/8 (3+3)", 6, 8, (3, 3)),
    ("5/4 (3+2)", 5, 4, (3, 2)),
    ("5/8 (3+2)", 5, 8, (3, 2)),
    ("5/8 (2+3)", 5, 8, (2, 3)),
    ("7/8 (2+2+3)", 7, 8, (2, 2, 3)),
    ("7/8 (3+2+2)", 7, 8, (3, 2, 2)),
    ("7/8 (2+3+2)", 7, 8, (2, 3, 2)),
    ("9/8 (3+3+3)", 9, 8, (3, 3, 3)),
    ("12/8 (3+3+3+3)", 12, 8, (3, 3, 3, 3)),
]
