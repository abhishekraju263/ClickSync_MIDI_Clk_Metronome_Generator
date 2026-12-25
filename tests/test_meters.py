"""Unit tests for time signatures, custom beat groupings, accents, and 24-PPQN grids."""

import pytest
from bandclick.core.meters import (
    ClickKind,
    SubdivisionMode,
    TimeSignatureConfig,
    build_bar_grid,
    default_accents_for,
    parse_grouping_string,
)


def test_parse_grouping_valid_and_invalid():
    assert parse_grouping_string("2+2+3", 7) == (2, 2, 3)
    assert parse_grouping_string("3+2+2", 7) == (3, 2, 2)
    assert parse_grouping_string("1, 1, 1, 1", 4) == (1, 1, 1, 1)

    with pytest.raises(ValueError, match="sums to 6"):
        parse_grouping_string("2+2+2", 7)

    with pytest.raises(ValueError, match="> 0"):
        parse_grouping_string("0+4+3", 7)

    with pytest.raises(ValueError):
        parse_grouping_string("abc", 4)


def test_seven_eight_custom_groupings_ppqn_offsets():
    # 7/8 with 2+2+3 => 84 pulses per bar, main beats at 0, 24, 48
    cfg_223 = TimeSignatureConfig(
        numerator=7,
        denominator=8,
        grouping=(2, 2, 3),
        group_accents=(True, False, False),
        subdivision=SubdivisionMode.NONE,
    )
    assert cfg_223.bar_pulses == 84
    grid_223 = build_bar_grid(cfg_223)
    assert [(e.pulse_offset, e.kind) for e in grid_223] == [
        (0, ClickKind.ACCENT),
        (24, ClickKind.MAIN_BEAT),
        (48, ClickKind.MAIN_BEAT),
    ]

    # 7/8 with 3+2+2 => main beats at 0, 36, 60
    cfg_322 = TimeSignatureConfig(
        numerator=7,
        denominator=8,
        grouping=(3, 2, 2),
        group_accents=(True, False, True),
        subdivision=SubdivisionMode.NONE,
    )
    grid_322 = build_bar_grid(cfg_322)
    assert [(e.pulse_offset, e.kind) for e in grid_322] == [
        (0, ClickKind.ACCENT),
        (36, ClickKind.MAIN_BEAT),
        (60, ClickKind.ACCENT),
    ]


def test_subdivisions_respect_main_beat_precedence():
    cfg = TimeSignatureConfig(
        numerator=7,
        denominator=8,
        grouping=(2, 2, 3),
        group_accents=default_accents_for((2, 2, 3)),
        subdivision=SubdivisionMode.EIGHTH,
    )
    grid = build_bar_grid(cfg)
    assert [e.pulse_offset for e in grid] == [0, 12, 24, 36, 48, 60, 72]
    assert grid[0].kind == ClickKind.ACCENT
    assert grid[1].kind == ClickKind.SUBDIVISION
    assert grid[2].kind == ClickKind.MAIN_BEAT
    assert grid[4].kind == ClickKind.MAIN_BEAT


def test_sixteenth_and_triplet_subdivisions_in_4_4():
    cfg_16 = TimeSignatureConfig(
        numerator=4,
        denominator=4,
        grouping=(1, 1, 1, 1),
        group_accents=(True, False, False, False),
        subdivision=SubdivisionMode.SIXTEENTH,
    )
    grid_16 = build_bar_grid(cfg_16)
    assert len(grid_16) == 16
    assert grid_16[0].pulse_offset == 0
    assert grid_16[0].kind == ClickKind.ACCENT
    assert grid_16[1].pulse_offset == 6
    assert grid_16[1].kind == ClickKind.SUBDIVISION
    assert grid_16[4].pulse_offset == 24
    assert grid_16[4].kind == ClickKind.MAIN_BEAT

    cfg_trip = TimeSignatureConfig(
        numerator=4,
        denominator=4,
        grouping=(1, 1, 1, 1),
        group_accents=(True, False, False, False),
        subdivision=SubdivisionMode.TRIPLET,
    )
    grid_trip = build_bar_grid(cfg_trip)
    assert [e.pulse_offset for e in grid_trip] == [0, 8, 16, 24, 32, 40, 48, 56, 64, 72, 80, 88]
