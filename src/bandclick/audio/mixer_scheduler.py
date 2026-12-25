"""
Sample-accurate click mixer and PLL phase-locked pulse scheduler.

Runs purely on integer/float buffer math with zero blocking operations,
zero sleeps, and zero dynamic allocations inside render_block().
Suitable for offline Pytest verification and direct 1:1 porting to C++/JUCE.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import List, Optional, Tuple
import numpy as np

from bandclick.audio.click_synth import RenderedClickSet
from bandclick.core.diagnostics import TransportSnapshot
from bandclick.core.meters import (
    ClickKind,
    GridEvent,
    PPQN,
    TimeSignatureConfig,
    build_bar_grid,
)

MAX_ACTIVE_VOICES = 8


@dataclass
class _ActiveVoice:
    active: bool = False
    kind: Optional[ClickKind] = None
    buffer: Optional[np.ndarray] = None
    read_pos: int = 0


class MixerScheduler:
    """
    Maintains sample-accurate pulse progression and mixes pre-rendered click buffers.
    """

    def __init__(
        self,
        sample_rate: int,
        click_set: RenderedClickSet,
        time_signature: TimeSignatureConfig,
    ) -> None:
        self._sample_rate = int(sample_rate)
        self._click_set = click_set
        self._time_sig = time_signature
        self._bar_pulses = time_signature.bar_pulses
        self._pulse_lookup: Tuple[Optional[GridEvent], ...] = self._compile_lookup(time_signature)

        # Pre-allocated voice pool (never resized in render_block)
        self._voices: List[_ActiveVoice] = [_ActiveVoice() for _ in range(MAX_ACTIVE_VOICES)]
        self._next_voice_slot = 0

        # Transport / timing state
        self._is_playing = False
        self._bpm = 120.0
        self._pulse_pos = 0.0
        self._last_triggered_pulse = -1

        # External MIDI clock sync reference (for PLL drift correction)
        self._has_sync_ref = False
        self._sync_bpm = 120.0
        self._sync_midi_pulse = 0
        self._sync_timestamp = 0.0
        self._last_phase_error_pulses = 0.0

        # Telemetry for UI
        self._current_bar = 1
        self._current_beat = 1
        self._current_group_idx = 0
        self._current_pulse_in_bar = 0
        self._last_click_kind: Optional[str] = None
        self._click_counter = 0
        self._peak_left = 0.0
        self._peak_right = 0.0
        self._accent_peak = 0.0
        self._main_peak = 0.0
        self._subdiv_peak = 0.0
        self._accent_buf_peak = self._buf_peak(click_set.accent)
        self._main_buf_peak = self._buf_peak(click_set.main_beat)
        self._subdiv_buf_peak = self._buf_peak(click_set.subdivision)

    @staticmethod
    def _buf_peak(buf: np.ndarray) -> float:
        if buf.size == 0:
            return 0.0
        return max(abs(float(buf.min())), abs(float(buf.max())))

    @staticmethod
    def _compile_lookup(config: TimeSignatureConfig) -> Tuple[Optional[GridEvent], ...]:
        table: List[Optional[GridEvent]] = [None] * config.bar_pulses
        for event in build_bar_grid(config):
            table[event.pulse_offset] = event
        return tuple(table)

    def set_time_signature(self, config: TimeSignatureConfig) -> None:
        self._time_sig = config
        self._bar_pulses = config.bar_pulses
        self._pulse_lookup = self._compile_lookup(config)

    def set_click_set(self, click_set: RenderedClickSet) -> None:
        self._click_set = click_set
        self._accent_buf_peak = self._buf_peak(click_set.accent)
        self._main_buf_peak = self._buf_peak(click_set.main_beat)
        self._subdiv_buf_peak = self._buf_peak(click_set.subdivision)

    def start(self, bpm: float, start_pulse: int = 0) -> None:
        self._is_playing = True
        self._bpm = max(20.0, min(300.0, float(bpm)))
        self._sync_bpm = self._bpm
        self._pulse_pos = float(start_pulse)
        self._last_triggered_pulse = int(start_pulse) - 1
        self._has_sync_ref = False
        self._last_phase_error_pulses = 0.0
        self._current_bar = (start_pulse // self._bar_pulses) + 1
        self._current_pulse_in_bar = start_pulse % self._bar_pulses
        self._current_beat = 1
        self._current_group_idx = 0
        for p in range(self._current_pulse_in_bar, -1, -1):
            ev = self._pulse_lookup[p]
            if ev is not None:
                self._current_beat = ev.beat_number
                self._current_group_idx = ev.group_index
                break

    def set_bpm(self, bpm: float) -> None:
        """Change tempo without resetting the transport position.

        Unlike :meth:`start` this preserves the current pulse position and
        click phase so tempo changes (including tap tempo) do not restart the
        sequence on beat 1.
        """
        clamped = max(20.0, min(300.0, float(bpm)))
        self._bpm = clamped
        self._sync_bpm = clamped
        # A manual tempo change takes over from any external PLL reference so
        # the click keeps its current phase instead of being pulled toward the
        # old MIDI-clock rate.
        self._has_sync_ref = False
        self._last_phase_error_pulses = 0.0

    def stop(self) -> None:
        self._is_playing = False
        self._has_sync_ref = False
        self._last_phase_error_pulses = 0.0

    def update_sync(
        self,
        bpm: float,
        midi_pulse_count: int,
        pulse_timestamp: float,
    ) -> None:
        clamped_bpm = max(20.0, min(300.0, float(bpm)))
        self._bpm = clamped_bpm
        self._sync_bpm = clamped_bpm
        self._sync_midi_pulse = int(midi_pulse_count)
        self._sync_timestamp = float(pulse_timestamp)
        self._has_sync_ref = True

    @property
    def last_phase_error_pulses(self) -> float:
        return self._last_phase_error_pulses

    def get_transport_snapshot(self) -> TransportSnapshot:
        return TransportSnapshot(
            is_playing=self._is_playing,
            bpm=round(self._bpm, 2),
            bar_number=self._current_bar,
            beat_number=self._current_beat,
            group_index=self._current_group_idx,
            pulse_in_bar=self._current_pulse_in_bar,
            total_pulses=max(0, self._last_triggered_pulse),
            last_click_kind=self._last_click_kind,
            click_counter=self._click_counter,
            peak_left=self._peak_left,
            peak_right=self._peak_right,
            accent_peak=self._accent_peak,
            main_peak=self._main_peak,
            subdiv_peak=self._subdiv_peak,
        )

    def render_block(self, outdata: np.ndarray, now_time: Optional[float] = None) -> None:
        """
        Fill `outdata` (shape: (num_frames, channels), dtype float32) sample-accurately.
        Performs zero allocations and zero blocking calls.
        """
        outdata.fill(0.0)
        num_frames = outdata.shape[0]
        if num_frames <= 0:
            return

        if self._is_playing:
            effective_bpm = self._compute_effective_bpm(now_time)
            pulses_per_sample = (effective_bpm * PPQN) / (60.0 * float(self._sample_rate))

            if pulses_per_sample > 0.0:
                p0 = self._pulse_pos
                bar_pulses = self._bar_pulses
                lookup = self._pulse_lookup
                next_pulse = self._last_triggered_pulse + 1

                while True:
                    if next_pulse <= p0:
                        frame_idx = 0
                    else:
                        frame_idx = int(math.ceil((next_pulse - p0) / pulses_per_sample - 1e-12))

                    if frame_idx >= num_frames:
                        break

                    pulse_in_bar = next_pulse % bar_pulses
                    event = lookup[pulse_in_bar]
                    if event is not None:
                        self._trigger_voice(event.kind, frame_idx)
                        self._current_bar = (next_pulse // bar_pulses) + 1
                        self._current_beat = event.beat_number
                        self._current_group_idx = event.group_index
                        self._current_pulse_in_bar = pulse_in_bar
                        self._last_click_kind = event.kind.value
                        self._click_counter += 1

                    self._last_triggered_pulse = next_pulse
                    next_pulse += 1

                self._pulse_pos = p0 + num_frames * pulses_per_sample

        # Decay existing meter ballistics
        self._peak_left *= 0.84
        self._peak_right *= 0.84
        self._accent_peak *= 0.84
        self._main_peak *= 0.84
        self._subdiv_peak *= 0.84

        # Mix all active voices into outdata (including tails after stop)
        had_active = False
        for v in self._voices:
            if v.active:
                had_active = True
                break
        self._mix_active_voices(outdata)
        if had_active:
            self._measure_outdata_peaks(outdata)

    def _compute_effective_bpm(self, now_time: Optional[float]) -> float:
        if not self._has_sync_ref or now_time is None:
            self._last_phase_error_pulses = 0.0
            return self._bpm

        dt_since_pulse = max(0.0, min(0.5, now_time - self._sync_timestamp))
        expected_midi_pulse = (
            float(self._sync_midi_pulse)
            + dt_since_pulse * (self._sync_bpm * PPQN / 60.0)
        )
        phase_err = expected_midi_pulse - self._pulse_pos
        self._last_phase_error_pulses = phase_err

        # If phase diverges severely (e.g. > 3 pulses), snap cleanly
        if abs(phase_err) >= 3.0:
            self._pulse_pos = expected_midi_pulse
            self._last_triggered_pulse = int(math.floor(self._pulse_pos)) - 1
            self._last_phase_error_pulses = 0.0
            return self._sync_bpm

        # Gentle proportional PLL rate nudge (bounded to +/- 4%)
        correction = max(-0.04, min(0.04, 0.12 * phase_err))
        return max(20.0, min(300.0, self._sync_bpm * (1.0 + correction)))

    def _trigger_voice(self, kind: ClickKind, start_frame: int) -> None:
        if kind == ClickKind.ACCENT:
            buf = self._click_set.accent
            if self._accent_buf_peak > self._accent_peak:
                self._accent_peak = self._accent_buf_peak
        elif kind == ClickKind.MAIN_BEAT:
            buf = self._click_set.main_beat
            if self._main_buf_peak > self._main_peak:
                self._main_peak = self._main_buf_peak
        else:
            buf = self._click_set.subdivision
            if self._subdiv_buf_peak > self._subdiv_peak:
                self._subdiv_peak = self._subdiv_buf_peak

        voice = self._voices[self._next_voice_slot]
        self._next_voice_slot = (self._next_voice_slot + 1) % MAX_ACTIVE_VOICES
        voice.active = True
        voice.kind = kind
        voice.buffer = buf
        # Encode negative initial read_pos to delay start until `start_frame` inside this block
        voice.read_pos = -start_frame

    def _mix_active_voices(self, outdata: np.ndarray) -> None:
        num_frames = outdata.shape[0]
        channels = outdata.shape[1]

        for voice in self._voices:
            if not voice.active or voice.buffer is None:
                continue

            buf = voice.buffer
            buf_len = buf.shape[0]

            if voice.read_pos < 0:
                out_start = -voice.read_pos
                read_start = 0
            else:
                out_start = 0
                read_start = voice.read_pos

            if out_start >= num_frames:
                voice.read_pos += num_frames
                continue

            avail_out = num_frames - out_start
            avail_buf = buf_len - read_start
            copy_len = avail_out if avail_out < avail_buf else avail_buf

            if copy_len > 0:
                if channels == 2:
                    outdata[out_start : out_start + copy_len] += buf[read_start : read_start + copy_len]
                elif channels == 1:
                    outdata[out_start : out_start + copy_len, 0] += buf[read_start : read_start + copy_len, 0]
                else:
                    # Multi-channel device: route click to ch 0 & 1 (headphone L/R)
                    outdata[out_start : out_start + copy_len, :2] += buf[read_start : read_start + copy_len]

            new_read_pos = read_start + copy_len
            if new_read_pos >= buf_len:
                voice.active = False
                voice.kind = None
                voice.buffer = None
                voice.read_pos = 0
            else:
                voice.read_pos = new_read_pos

    def _measure_outdata_peaks(self, outdata: np.ndarray) -> None:
        """Measure stereo peaks of the rendered output block with zero heap allocations."""
        channels = outdata.shape[1]
        if channels >= 1:
            ch0 = outdata[:, 0]
            pk_l = max(abs(float(ch0.min())), abs(float(ch0.max())))
            if pk_l > self._peak_left:
                self._peak_left = pk_l
        if channels >= 2:
            ch1 = outdata[:, 1]
            pk_r = max(abs(float(ch1.min())), abs(float(ch1.max())))
            if pk_r > self._peak_right:
                self._peak_right = pk_r
        else:
            self._peak_right = self._peak_left
