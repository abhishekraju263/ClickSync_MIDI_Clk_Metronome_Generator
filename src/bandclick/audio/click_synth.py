"""
Pre-rendered NumPy float32 click sound synthesis with musical note selection,
adjustable envelope decay, and stereo panning.

All click waveforms are generated outside the real-time audio callback so that
playback mixing is purely lock-free array slicing.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import List, Tuple
import numpy as np

_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def build_note_table(min_octave: int = 3, max_octave: int = 7) -> Tuple[str, ...]:
    """Generate ordered chromatic note names from C<min_octave> through C<max_octave>."""
    notes: List[str] = []
    for octave in range(min_octave, max_octave):
        for name in _NOTE_NAMES:
            notes.append(f"{name}{octave}")
    notes.append(f"C{max_octave}")
    return tuple(notes)


CLICK_NOTE_NAMES: Tuple[str, ...] = build_note_table(3, 7)


def note_to_midi(note_name: str) -> int:
    """Convert scientific pitch notation (e.g. 'A4', 'C#5', 'G5') to MIDI note number."""
    cleaned = note_name.strip().upper()
    if len(cleaned) < 2:
        raise ValueError(f"Invalid note name: '{note_name}'")

    if cleaned[1] in ("#", "B"):
        pitch_part = cleaned[:2]
        octave_part = cleaned[2:]
    else:
        pitch_part = cleaned[:1]
        octave_part = cleaned[1:]

    flat_map = {"DB": "C#", "EB": "D#", "GB": "F#", "AB": "G#", "BB": "A#"}
    pitch_part = flat_map.get(pitch_part, pitch_part)

    if pitch_part not in _NOTE_NAMES:
        raise ValueError(f"Unknown pitch class in note '{note_name}'")
    try:
        octave = int(octave_part)
    except ValueError as exc:
        raise ValueError(f"Invalid octave in note '{note_name}'") from exc

    semitone = _NOTE_NAMES.index(pitch_part)
    return (octave + 1) * 12 + semitone


def note_to_freq(note_name: str) -> float:
    """Convert a musical note name to frequency in Hz (A4 = 440.0 Hz equal temperament)."""
    midi = note_to_midi(note_name)
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


class ClickSoundPreset(str, Enum):
    """Built-in click sound profiles designed to cut cleanly in live headphone mixes."""

    WOODBLOCK = "Woodblock"
    CLASSIC_SINE = "Classic Sine"
    CRISP_RIM = "Crisp Rim"
    DIGITAL_PERC = "Digital Perc"


@dataclass(frozen=True)
class ClickSoundProfile:
    """User-configurable click sound settings, musical notes, pan, decay, and levels."""

    preset: ClickSoundPreset = ClickSoundPreset.WOODBLOCK
    master_gain: float = 0.85
    accent_gain: float = 1.0
    main_beat_gain: float = 0.72
    subdivision_gain: float = 0.40
    accent_note: str = "G5"
    main_beat_note: str = "C5"
    subdivision_note: str = "G4"
    decay_scale: float = 1.0     # 0.4 (ultra-tight) to 2.0 (resonant)
    accent_pan: float = 0.0      # -1.0 (L) to +1.0 (R)
    main_beat_pan: float = 0.0
    subdivision_pan: float = 0.0

    def __post_init__(self) -> None:
        if not (0.0 <= self.master_gain <= 1.0):
            raise ValueError("master_gain must be between 0.0 and 1.0.")
        if not (0.3 <= self.decay_scale <= 2.5):
            raise ValueError("decay_scale must be between 0.3 and 2.5.")
        # Validate note names eagerly
        note_to_freq(self.accent_note)
        note_to_freq(self.main_beat_note)
        note_to_freq(self.subdivision_note)


@dataclass(frozen=True)
class RenderedClickSet:
    """Stereo float32 buffers pre-rendered for a specific device sample rate."""

    sample_rate: int
    accent: np.ndarray       # shape (N, 2), float32
    main_beat: np.ndarray    # shape (N, 2), float32
    subdivision: np.ndarray  # shape (N, 2), float32


def synthesize_click_set(
    sample_rate: int,
    profile: ClickSoundProfile,
) -> RenderedClickSet:
    """Generate pre-rendered stereo float32 click buffers for Accent, Main Beat, and Subdivision."""
    f_acc = note_to_freq(profile.accent_note)
    f_main = note_to_freq(profile.main_beat_note)
    f_sub = note_to_freq(profile.subdivision_note)
    d_scale = float(profile.decay_scale)

    if profile.preset == ClickSoundPreset.CLASSIC_SINE:
        acc_mono = _synth_sine_click(sample_rate, f_acc, duration_ms=28.0 * d_scale)
        main_mono = _synth_sine_click(sample_rate, f_main, duration_ms=24.0 * d_scale)
        sub_mono = _synth_sine_click(sample_rate, f_sub, duration_ms=16.0 * d_scale)
    elif profile.preset == ClickSoundPreset.WOODBLOCK:
        acc_mono = _synth_woodblock(sample_rate, f_acc, duration_ms=34.0 * d_scale)
        main_mono = _synth_woodblock(sample_rate, f_main, duration_ms=30.0 * d_scale)
        sub_mono = _synth_woodblock(sample_rate, f_sub, duration_ms=20.0 * d_scale)
    elif profile.preset == ClickSoundPreset.CRISP_RIM:
        acc_mono = _synth_rim(sample_rate, f_acc, duration_ms=26.0 * d_scale, snap=0.35)
        main_mono = _synth_rim(sample_rate, f_main, duration_ms=22.0 * d_scale, snap=0.25)
        sub_mono = _synth_rim(sample_rate, f_sub, duration_ms=15.0 * d_scale, snap=0.15)
    else:  # DIGITAL_PERC
        acc_mono = _synth_digital_perc(sample_rate, f_acc, duration_ms=24.0 * d_scale)
        main_mono = _synth_digital_perc(sample_rate, f_main, duration_ms=20.0 * d_scale)
        sub_mono = _synth_digital_perc(sample_rate, f_sub, duration_ms=14.0 * d_scale)

    master = float(profile.master_gain)
    return RenderedClickSet(
        sample_rate=sample_rate,
        accent=_to_stereo_float32(acc_mono * (master * profile.accent_gain), profile.accent_pan),
        main_beat=_to_stereo_float32(main_mono * (master * profile.main_beat_gain), profile.main_beat_pan),
        subdivision=_to_stereo_float32(sub_mono * (master * profile.subdivision_gain), profile.subdivision_pan),
    )


def _to_stereo_float32(mono: np.ndarray, pan: float = 0.0) -> np.ndarray:
    pan_clamped = max(-1.0, min(1.0, float(pan)))
    # Equal-power stereo panning
    angle = (pan_clamped + 1.0) * (np.pi / 4.0)
    gain_l = float(np.cos(angle)) * np.sqrt(2.0) * 0.70710678
    gain_r = float(np.sin(angle)) * np.sqrt(2.0) * 0.70710678
    left = np.clip(mono * (gain_l * 1.41421356), -0.98, 0.98).astype(np.float32)
    right = np.clip(mono * (gain_r * 1.41421356), -0.98, 0.98).astype(np.float32)
    stereo = np.column_stack((left, right))
    return np.ascontiguousarray(stereo, dtype=np.float32)


def _envelope(num_samples: int, sample_rate: int, attack_ms: float, decay_tau_ms: float) -> np.ndarray:
    t = np.arange(num_samples, dtype=np.float64) / float(sample_rate)
    attack_sec = max(1e-4, attack_ms / 1000.0)
    tau_sec = max(1e-4, decay_tau_ms / 1000.0)
    attack = np.minimum(1.0, t / attack_sec)
    decay = np.exp(-t / tau_sec)
    fade_samples = min(num_samples, max(1, int(0.002 * sample_rate)))
    fade = np.ones(num_samples, dtype=np.float64)
    fade[-fade_samples:] = np.linspace(1.0, 0.0, fade_samples)
    return attack * decay * fade


def _synth_sine_click(sample_rate: int, freq: float, duration_ms: float) -> np.ndarray:
    n = max(16, int(sample_rate * duration_ms / 1000.0))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    env = _envelope(n, sample_rate, attack_ms=0.5, decay_tau_ms=duration_ms * 0.28)
    wave = np.sin(2.0 * np.pi * freq * t)
    return 0.9 * wave * env


def _synth_woodblock(sample_rate: int, freq: float, duration_ms: float) -> np.ndarray:
    n = max(16, int(sample_rate * duration_ms / 1000.0))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    env1 = _envelope(n, sample_rate, attack_ms=0.3, decay_tau_ms=duration_ms * 0.25)
    env2 = _envelope(n, sample_rate, attack_ms=0.2, decay_tau_ms=duration_ms * 0.10)
    body = 0.68 * np.sin(2.0 * np.pi * freq * t) * env1
    overtone = 0.32 * np.sin(2.0 * np.pi * (freq * 1.47) * t) * env2
    transient = 0.18 * np.sin(2.0 * np.pi * (freq * 2.31) * t) * env2
    return body + overtone + transient


def _synth_rim(sample_rate: int, freq: float, duration_ms: float, snap: float) -> np.ndarray:
    n = max(16, int(sample_rate * duration_ms / 1000.0))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    env_body = _envelope(n, sample_rate, attack_ms=0.15, decay_tau_ms=duration_ms * 0.22)
    env_snap = _envelope(n, sample_rate, attack_ms=0.1, decay_tau_ms=2.2)
    phase_mod = np.sin(2.0 * np.pi * (freq * 2.75) * t)
    body = (0.75 * np.sin(2.0 * np.pi * freq * t) + 0.25 * np.sin(2.0 * np.pi * (freq * 1.63) * t)) * env_body
    transient = snap * np.tanh(3.0 * phase_mod) * env_snap
    return 0.85 * (body + transient)


def _synth_digital_perc(sample_rate: int, freq: float, duration_ms: float) -> np.ndarray:
    n = max(16, int(sample_rate * duration_ms / 1000.0))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    sweep_freq = freq * (1.0 + 0.85 * np.exp(-t / 0.0025))
    phase = 2.0 * np.pi * np.cumsum(sweep_freq) / float(sample_rate)
    env = _envelope(n, sample_rate, attack_ms=0.15, decay_tau_ms=duration_ms * 0.24)
    return 0.9 * np.sin(phase) * env
