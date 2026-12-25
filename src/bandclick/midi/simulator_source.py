"""
Timing Test Mode: Simulated external 24-PPQN MIDI Clock, Start, Continue, Stop,
Song Position Pointer, Clock Interruption, and Tempo generator.

Simulates any standard MIDI Clock hardware/DAW over a dedicated simulator thread
so the entire ClockTracker -> AudioEngine pipeline can be verified without hardware.
"""

from __future__ import annotations

import ctypes
import random
import sys
import threading
import time
from typing import List, Optional

from bandclick.midi.base import MidiSourceBase

PPQN = 24


class TimingTestSimulator(MidiSourceBase):
    """
    Simulates 24 PPQN MIDI clock pulses, Start (0xFA), Continue (0xFB), Stop (0xFC),
    Song Position Pointer (0xF2), step tempo changes, smooth tempo ramps,
    clock interruptions, and optional jitter injection.
    """

    def __init__(self, initial_bpm: float = 120.0) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._connected = False
        self._clock_enabled = True
        self._interrupt_until = 0.0
        self._bpm = float(initial_bpm)
        self._jitter_ms = 0.0

        # Optional linear tempo ramp state
        self._ramp_active = False
        self._ramp_start_bpm = float(initial_bpm)
        self._ramp_target_bpm = float(initial_bpm)
        self._ramp_start_time = 0.0
        self._ramp_duration = 0.0

    def list_ports(self) -> List[str]:
        return ["Simulated MIDI Clock (Timing Test Mode)"]

    def open_port(self, port_index: int = 0) -> str:
        self.close()
        self._stop_event.clear()
        self._connected = True
        self._interrupt_until = 0.0
        self._thread = threading.Thread(
            target=self._run_clock_loop,
            name="ClickSync-MidiSimulator",
            daemon=True,
        )
        self._thread.start()
        return self.source_name

    def close(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def source_name(self) -> str:
        return "Timing Test Simulator (24 PPQN)"

    @property
    def current_bpm(self) -> float:
        with self._lock:
            return self._bpm

    def set_bpm(self, bpm: float) -> None:
        clamped = max(20.0, min(300.0, float(bpm)))
        with self._lock:
            self._ramp_active = False
            self._bpm = clamped

    def start_tempo_ramp(self, target_bpm: float, duration_sec: float = 4.0) -> None:
        target = max(20.0, min(300.0, float(target_bpm)))
        dur = max(0.1, float(duration_sec))
        now = time.perf_counter()
        with self._lock:
            self._ramp_start_bpm = self._bpm
            self._ramp_target_bpm = target
            self._ramp_start_time = now
            self._ramp_duration = dur
            self._ramp_active = True

    def set_jitter_ms(self, jitter_ms: float) -> None:
        with self._lock:
            self._jitter_ms = max(0.0, min(15.0, float(jitter_ms)))

    def set_clock_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._clock_enabled = bool(enabled)

    def trigger_clock_interruption(self, duration_sec: float = 0.8) -> None:
        """Temporarily suppress outgoing 0xF8 pulses to test interruption & recovery."""
        dur = max(0.05, float(duration_sec))
        with self._lock:
            self._interrupt_until = time.perf_counter() + dur

    def send_start(self) -> None:
        if not self._connected:
            return
        now = time.perf_counter()
        if self._on_start is not None:
            self._on_start(now)

    def send_continue(self) -> None:
        if not self._connected:
            return
        now = time.perf_counter()
        if self._on_continue is not None:
            self._on_continue(now)

    def send_stop(self) -> None:
        if not self._connected:
            return
        now = time.perf_counter()
        if self._on_stop is not None:
            self._on_stop(now)

    def send_song_position(self, midi_beats_16th: int) -> None:
        if not self._connected:
            return
        now = time.perf_counter()
        beats = max(0, min(16383, int(midi_beats_16th)))
        if self._on_spp is not None:
            self._on_spp(now, beats)

    def _run_clock_loop(self) -> None:
        winmm = None
        if sys.platform == "win32":
            try:
                winmm = ctypes.windll.winmm
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None

        try:
            next_tick = time.perf_counter()
            while not self._stop_event.is_set():
                now = time.perf_counter()
                with self._lock:
                    if self._ramp_active:
                        progress = (now - self._ramp_start_time) / self._ramp_duration
                        if progress >= 1.0:
                            self._bpm = self._ramp_target_bpm
                            self._ramp_active = False
                        else:
                            self._bpm = (
                                self._ramp_start_bpm
                                + (self._ramp_target_bpm - self._ramp_start_bpm) * progress
                            )
                    bpm = self._bpm
                    clock_enabled = self._clock_enabled and (now >= self._interrupt_until)
                    jitter_sec = self._jitter_ms / 1000.0

                interval = 60.0 / (PPQN * max(20.0, bpm))
                jitter_offset = random.uniform(-jitter_sec, jitter_sec) if jitter_sec > 0.0 else 0.0
                target_time = next_tick + jitter_offset

                remaining = target_time - time.perf_counter()
                if remaining > 0.003:
                    self._stop_event.wait(remaining - 0.002)
                while not self._stop_event.is_set() and time.perf_counter() < target_time:
                    pass

                if self._stop_event.is_set():
                    break

                fire_time = time.perf_counter()
                if clock_enabled and self._on_clock is not None:
                    self._on_clock(fire_time)

                next_tick += interval
                if next_tick < fire_time - 0.25:
                    next_tick = fire_time + interval
        finally:
            if winmm is not None:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass
