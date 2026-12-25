"""
MIDI 24-PPQN Clock Tracker & Adaptive Tempo Estimator.

Manufacturer-independent pure timing logic (no audio I/O, no GUI, no blocking sleeps).
Handles standard MIDI 1.0 Timing Clock (0xF8), Start (0xFA), Continue (0xFB),
Stop (0xFC), and Song Position Pointer (0xF2), with jitter smoothing, dropped-pulse
resilience, and clock-interruption detection.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import threading
import time
from typing import Deque, Optional


MIN_BPM = 20.0
MAX_BPM = 300.0
PPQN = 24
PULSES_PER_MIDI_BEAT_16TH = 6  # MIDI 1.0 spec: 1 SPP beat = 1/16 note = 6 PPQN clocks


@dataclass(frozen=True)
class ClockState:
    """Immutable snapshot of the current MIDI clock synchronization state."""

    is_playing: bool
    estimated_bpm: float
    midi_pulse_count: int
    last_pulse_timestamp: float
    clock_hz: float
    jitter_ms: float
    clock_pulse_total: int
    start_count: int
    continue_count: int
    stop_count: int
    spp_count: int
    last_spp_beats: int
    ignored_count: int
    last_event_timestamp: float
    clock_interrupted: bool
    last_clock_timestamp: float


class MidiClockTracker:
    """
    Processes timestamped MIDI System Realtime and Song Position Pointer events:
      - 0xF8 (Timing Clock, 24 PPQN)
      - 0xFA (Start)
      - 0xFB (Continue)
      - 0xFC (Stop)
      - 0xF2 (Song Position Pointer, 16th-note beats)
      - Filters Active Sensing (0xFE) and unrelated channel traffic
    """

    def __init__(self, initial_bpm: float = 120.0, window_size: int = 24) -> None:
        self._lock = threading.Lock()
        self._window_size = max(4, window_size)
        self._pulse_times: Deque[float] = deque(maxlen=self._window_size + 1)
        self._recent_deltas: Deque[float] = deque(maxlen=24)

        self._is_playing: bool = False
        self._estimated_bpm: float = float(initial_bpm)
        self._midi_pulse_count: int = 0
        self._last_pulse_timestamp: float = 0.0
        self._last_start_timestamp: float = 0.0

        self._clock_pulse_total: int = 0
        self._start_count: int = 0
        self._continue_count: int = 0
        self._stop_count: int = 0
        self._spp_count: int = 0
        self._last_spp_beats: int = 0
        self._ignored_count: int = 0
        self._last_event_timestamp: float = 0.0
        self._last_clock_timestamp: float = 0.0

        # Tracks consecutive pulses deviating from current BPM to snap on real tempo changes
        # while ignoring isolated missing/irregular pulses.
        self._step_detect_count: int = 0
        self._step_dir: int = 0
        self._outlier_times: Deque[float] = deque(maxlen=4)
        self._saw_outlier: bool = False

    def reset(self, initial_bpm: Optional[float] = None) -> None:
        with self._lock:
            self._pulse_times.clear()
            self._recent_deltas.clear()
            self._outlier_times.clear()
            self._is_playing = False
            if initial_bpm is not None:
                self._estimated_bpm = max(MIN_BPM, min(MAX_BPM, float(initial_bpm)))
            self._midi_pulse_count = 0
            self._last_pulse_timestamp = 0.0
            self._last_start_timestamp = 0.0
            self._step_detect_count = 0
            self._step_dir = 0
            self._saw_outlier = False
            self._last_clock_timestamp = 0.0

    def on_midi_start(self, timestamp: Optional[float] = None) -> ClockState:
        now = time.perf_counter() if timestamp is None else float(timestamp)
        with self._lock:
            self._is_playing = True
            self._midi_pulse_count = 0
            self._last_start_timestamp = now
            self._last_pulse_timestamp = now
            self._start_count += 1
            self._last_event_timestamp = now
            return self._snapshot_locked(now)

    def on_midi_continue(self, timestamp: Optional[float] = None) -> ClockState:
        """Resume playback from current (or SPP-cued) pulse position without resetting to 0."""
        now = time.perf_counter() if timestamp is None else float(timestamp)
        with self._lock:
            self._is_playing = True
            self._last_start_timestamp = now
            self._last_pulse_timestamp = now
            self._continue_count += 1
            self._last_event_timestamp = now
            return self._snapshot_locked(now)

    def on_midi_stop(self, timestamp: Optional[float] = None) -> ClockState:
        now = time.perf_counter() if timestamp is None else float(timestamp)
        with self._lock:
            self._is_playing = False
            self._stop_count += 1
            self._last_event_timestamp = now
            return self._snapshot_locked(now)

    def align_pulse_count(
        self,
        pulse_count: int,
        now: Optional[float] = None,
    ) -> None:
        """Re-anchor the pulse counter to an absolute position without restarting.

        Used after a MIDI link drop: the click has been free-running at the last
        tempo, so the tracker's frozen counter is behind the audio engine's
        current position. Aligning to the audio position lets the next clock or
        Continue resume the phase without jumping or restarting the click.
        """
        now = time.perf_counter() if now is None else float(now)
        with self._lock:
            self._midi_pulse_count = max(0, int(pulse_count))
            self._is_playing = True
            self._last_pulse_timestamp = now
            self._last_event_timestamp = now
            self._pulse_times.clear()
            self._recent_deltas.clear()
            self._outlier_times.clear()
            self._step_detect_count = 0
            self._step_dir = 0
            self._saw_outlier = False

    def set_tempo(self, bpm: float) -> None:
        """Update the estimated tempo without touching the pulse position."""
        with self._lock:
            self._estimated_bpm = max(MIN_BPM, min(MAX_BPM, float(bpm)))

    def fast_forward(self, now: Optional[float] = None) -> None:
        """Advance the pulse counter by elapsed time at the last known tempo.

        Used when the audio snapshot doesn't expose a usable pulse position
        (e.g. a test double): the click kept free-running through the gap, so
        the tracker's frozen counter is fast-forwarded instead of reused.
        """
        now = time.perf_counter() if now is None else float(now)
        with self._lock:
            if self._last_clock_timestamp <= 0.0:
                self._last_pulse_timestamp = now
                self._last_event_timestamp = now
                return
            elapsed = now - self._last_clock_timestamp
            if elapsed > 0.0:
                pulses = int(round(elapsed * self._estimated_bpm * PPQN / 60.0))
                if pulses > 0:
                    self._midi_pulse_count += pulses
            self._last_pulse_timestamp = now
            self._last_clock_timestamp = now
            self._last_event_timestamp = now
            self._pulse_times.clear()
            self._recent_deltas.clear()
            self._outlier_times.clear()
            self._step_detect_count = 0
            self._step_dir = 0
            self._saw_outlier = False

    @property
    def pulse_count(self) -> int:
        with self._lock:
            return self._midi_pulse_count

    def on_song_position(
        self,
        midi_beats_16th: int,
        timestamp: Optional[float] = None,
    ) -> ClockState:
        """Cue transport pulse count from MIDI Song Position Pointer (1 beat = 6 pulses)."""
        now = time.perf_counter() if timestamp is None else float(timestamp)
        beats = max(0, int(midi_beats_16th))
        with self._lock:
            self._last_spp_beats = beats
            self._midi_pulse_count = beats * PULSES_PER_MIDI_BEAT_16TH
            self._spp_count += 1
            self._last_event_timestamp = now
            return self._snapshot_locked(now)

    def on_ignored_message(self) -> None:
        with self._lock:
            self._ignored_count += 1

    def on_midi_clock(self, timestamp: Optional[float] = None) -> ClockState:
        now = time.perf_counter() if timestamp is None else float(timestamp)
        with self._lock:
            self._clock_pulse_total += 1
            self._last_clock_timestamp = now
            self._last_event_timestamp = now

            if self._pulse_times:
                dt = now - self._pulse_times[-1]
                min_dt = 60.0 / (PPQN * MAX_BPM) * 0.5
                max_dt = 0.35  # > 350ms gap indicates clock interruption / pause

                if dt > max_dt:
                    # Clock resumed after interruption: re-anchor smoothing window cleanly
                    self._pulse_times.clear()
                    self._recent_deltas.clear()
                    self._outlier_times.clear()
                    self._step_detect_count = 0
                    self._saw_outlier = False
                    self._pulse_times.append(now)
                elif dt >= min_dt:
                    instant_bpm = 60.0 / (PPQN * dt)
                    nominal_dt = 60.0 / (PPQN * max(self._estimated_bpm, MIN_BPM))
                    signed_diff = (instant_bpm - self._estimated_bpm) / max(self._estimated_bpm, 1.0)
                    rel_diff = abs(signed_diff)
                    direction = 1 if signed_diff >= 0.0 else -1
                    established = len(self._pulse_times) >= 4

                    # Long gaps (> 1.55x nominal interval) indicate either dropped clock pulses
                    # or a large downward tempo jump. Wait for 3 consecutive slow pulses before accepting.
                    if established and dt > 1.55 * nominal_dt:
                        if self._step_dir != -1:
                            self._step_detect_count = 1
                            self._step_dir = -1
                            self._outlier_times.clear()
                        else:
                            self._step_detect_count += 1
                        self._outlier_times.append(now)
                        self._saw_outlier = True

                        if self._step_detect_count >= 3 and len(self._outlier_times) >= 3:
                            # Confirmed real large downward tempo step (e.g., 150 -> 80 BPM)
                            self._pulse_times.clear()
                            for t in self._outlier_times:
                                self._pulse_times.append(t)
                            self._recent_deltas.clear()
                            self._outlier_times.clear()
                            self._step_detect_count = 0
                            self._step_dir = 0
                            self._saw_outlier = False
                            self._recompute_bpm_from_window()
                    else:
                        if self._saw_outlier:
                            # Previous gap was an isolated missing pulse; reset span cleanly
                            # so that missing-pulse gap does not skew multi-pulse span BPM.
                            self._pulse_times.clear()
                            self._outlier_times.clear()
                            self._saw_outlier = False

                        self._recent_deltas.append(dt)
                        if established and rel_diff > 0.06:
                            if self._step_dir == direction:
                                self._step_detect_count += 1
                            else:
                                self._step_dir = direction
                                self._step_detect_count = 1
                        else:
                            self._step_detect_count = 0
                            self._step_dir = 0

                        if self._step_detect_count >= 4 and len(self._pulse_times) >= 4:
                            tail = list(self._pulse_times)[-3:] + [now]
                            self._pulse_times.clear()
                            for t in tail:
                                self._pulse_times.append(t)
                            self._step_detect_count = 0
                            self._step_dir = 0
                        else:
                            self._pulse_times.append(now)

                        self._recompute_bpm_from_window()
            else:
                self._pulse_times.append(now)

            if self._is_playing:
                # Standard MIDI spec: a clock tick immediately following Start/Continue
                # (<35% of a pulse) represents pulse 0 / start tick, not +1.
                nominal_dt = 60.0 / (PPQN * max(self._estimated_bpm, MIN_BPM))
                since_start = now - self._last_start_timestamp
                if (
                    self._midi_pulse_count == self._last_spp_beats * PULSES_PER_MIDI_BEAT_16TH
                    and since_start < (0.35 * nominal_dt)
                    and self._clock_pulse_total > 0
                    and since_start >= 0.0
                    and (now - self._last_pulse_timestamp) < (0.35 * nominal_dt)
                ):
                    pass
                else:
                    self._midi_pulse_count += 1

            self._last_pulse_timestamp = now
            return self._snapshot_locked(now)

    def _recompute_bpm_from_window(self) -> None:
        if len(self._pulse_times) < 2:
            return
        span = self._pulse_times[-1] - self._pulse_times[0]
        intervals = len(self._pulse_times) - 1
        if span <= 0.0 or intervals <= 0:
            return
        window_bpm = (60.0 * intervals) / (PPQN * span)
        window_bpm = max(MIN_BPM, min(MAX_BPM, window_bpm))
        if intervals <= 3:
            # Fast initial acquisition when first locking onto a new keyboard
            self._estimated_bpm = window_bpm
        else:
            alpha = 0.35 if intervals < 8 else 0.20
            self._estimated_bpm = (1.0 - alpha) * self._estimated_bpm + alpha * window_bpm

    def get_state(self, now_timestamp: Optional[float] = None) -> ClockState:
        now = time.perf_counter() if now_timestamp is None else float(now_timestamp)
        with self._lock:
            return self._snapshot_locked(now)

    def _snapshot_locked(self, now: float) -> ClockState:
        nominal_dt = 60.0 / (PPQN * max(self._estimated_bpm, MIN_BPM))
        clock_hz = (self._estimated_bpm * PPQN) / 60.0

        jitter_ms = 0.0
        if len(self._recent_deltas) >= 2:
            sq_err = [(d - nominal_dt) ** 2 for d in self._recent_deltas]
            jitter_ms = math.sqrt(sum(sq_err) / len(sq_err)) * 1000.0

        interrupted = False
        if self._is_playing and self._last_pulse_timestamp > 0.0:
            gap = now - self._last_pulse_timestamp
            if gap > max(0.35, 8.0 * nominal_dt):
                interrupted = True

        return ClockState(
            is_playing=self._is_playing,
            estimated_bpm=round(self._estimated_bpm, 2),
            midi_pulse_count=self._midi_pulse_count,
            last_pulse_timestamp=self._last_pulse_timestamp,
            clock_hz=round(clock_hz, 2),
            jitter_ms=round(jitter_ms, 3),
            clock_pulse_total=self._clock_pulse_total,
            start_count=self._start_count,
            continue_count=self._continue_count,
            stop_count=self._stop_count,
            spp_count=self._spp_count,
            last_spp_beats=self._last_spp_beats,
            ignored_count=self._ignored_count,
            last_event_timestamp=self._last_event_timestamp,
            clock_interrupted=interrupted,
            last_clock_timestamp=self._last_clock_timestamp,
        )
