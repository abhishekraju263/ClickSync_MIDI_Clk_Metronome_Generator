"""Unit tests for NumPy click waveform synthesis, musical note frequencies, and stereo pan."""

import numpy as np
import pytest
from bandclick.audio.click_synth import (
    CLICK_NOTE_NAMES,
    ClickSoundPreset,
    ClickSoundProfile,
    note_to_freq,
    synthesize_click_set,
)


def test_note_to_freq_equal_temperament():
    assert pytest.approx(note_to_freq("A4"), rel=1e-5) == 440.0
    assert pytest.approx(note_to_freq("A5"), rel=1e-5) == 880.0
    assert pytest.approx(note_to_freq("C5"), rel=1e-4) == 523.2511
    assert "G5" in CLICK_NOTE_NAMES
    assert "C3" in CLICK_NOTE_NAMES
    assert "C7" in CLICK_NOTE_NAMES

    with pytest.raises(ValueError):
        note_to_freq("H4")


def test_all_click_presets_render_stereo_float32_without_clipping():
    for preset in ClickSoundPreset:
        profile = ClickSoundProfile(preset=preset, master_gain=0.9)
        clicks = synthesize_click_set(48000, profile)

        for buf in (clicks.accent, clicks.main_beat, clicks.subdivision):
            assert buf.dtype == np.float32
            assert buf.ndim == 2
            assert buf.shape[1] == 2
            assert buf.shape[0] > 100
            assert buf.flags["C_CONTIGUOUS"]
            assert np.max(np.abs(buf)) <= 0.985
            assert np.max(np.abs(buf)) > 0.05

        acc_peak = float(np.max(np.abs(clicks.accent)))
        main_peak = float(np.max(np.abs(clicks.main_beat)))
        sub_peak = float(np.max(np.abs(clicks.subdivision)))
        assert acc_peak > main_peak > sub_peak


def test_stereo_pan_and_decay_scale():
    profile_left = ClickSoundProfile(
        preset=ClickSoundPreset.CLASSIC_SINE,
        accent_note="A5",
        accent_pan=-1.0,
        decay_scale=0.5,
    )
    profile_long = ClickSoundProfile(
        preset=ClickSoundPreset.CLASSIC_SINE,
        accent_note="A5",
        accent_pan=1.0,
        decay_scale=2.0,
    )
    c_left = synthesize_click_set(48000, profile_left)
    c_long = synthesize_click_set(48000, profile_long)

    # Hard-left pan puts energy in left channel, near-zero in right
    assert np.max(np.abs(c_left.accent[:, 0])) > 0.5
    assert np.max(np.abs(c_left.accent[:, 1])) < 1e-4

    # Hard-right pan puts energy in right channel, near-zero in left
    assert np.max(np.abs(c_long.accent[:, 1])) > 0.5
    assert np.max(np.abs(c_long.accent[:, 0])) < 1e-4

    # Larger decay_scale renders a longer click waveform
    assert c_long.accent.shape[0] > c_left.accent.shape[0]
