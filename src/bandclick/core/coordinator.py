"""
Synchronization Coordinator bridging any MidiSourceBase, MidiClockTracker,
and AudioEngineBase while handling Continue, Song Position Pointer, and
automatic disconnect/reconnect resilience. If the MIDI link drops, the click
keeps free-running at the current tempo and position; it re-syncs when the
device returns or another MIDI device is connected.
"""

from __future__ import annotations

import time
from typing import Optional

from bandclick.audio.click_synth import ClickSoundProfile
from bandclick.audio.engine_base import AudioEngineBase
from bandclick.core.clock_tracker import MidiClockTracker
from bandclick.core.diagnostics import (
    AudioDiagnostics,
    MidiDiagnostics,
    TransportSnapshot,
)
from bandclick.core.meters import TimeSignatureConfig
from bandclick.midi.base import MidiSourceBase


class SyncCoordinator:
    """
    Connects any MidiSourceBase (live USB MIDI or TimingTestSimulator) to
    MidiClockTracker and AudioEngineBase while keeping MIDI and audio threads
    decoupled. A lost MIDI link never stops the click: it free-runs and
    re-syncs to the original device or another connected MIDI device.
    """

    def __init__(
        self,
        audio_engine: AudioEngineBase,
        initial_bpm: float = 120.0,
    ) -> None:
        self._audio = audio_engine
        self._tracker = MidiClockTracker(initial_bpm=initial_bpm)
        self._midi_source: Optional[MidiSourceBase] = None
        self._is_simulated = False
        self._preferred_port_name: Optional[str] = None
        self._connection_lost = False
        self._auto_reconnect = True
        self._free_run = False
        self._resync_pending = False

    def is_free_running(self) -> bool:
        """True while the click plays without an active MIDI clock/transport reference."""
        return self._free_run

    def _free_run_audio(self) -> bool:
        """Keep the click playing at its current tempo/position with no MIDI sync."""
        snap = self._audio.get_transport_snapshot()
        if not snap.is_playing:
            self._free_run = False
            return False
        # Clear the MIDI sync reference but preserve the current tempo/phase.
        self._audio.set_bpm(snap.bpm)
        self._free_run = True
        return True

    def attach_midi_source(
        self,
        source: MidiSourceBase,
        port_index: int = 0,
        is_simulated: bool = False,
        auto_reconnect: bool = True,
    ) -> str:
        self.detach_midi_source(stop_audio=False)
        snap = self._audio.get_transport_snapshot()
        # Preserve the current tempo when swapping devices instead of resetting
        # to the coordinator's default BPM.
        self._tracker.reset(initial_bpm=snap.bpm)
        # If the click is already running, keep it free-running until the new
        # source's first clock/continue re-anchors it to the current position.
        self._resync_pending = snap.is_playing
        self._bind_callbacks(source)
        connected_name = source.open_port(port_index)
        self._midi_source = source
        self._is_simulated = is_simulated
        self._preferred_port_name = None if is_simulated else connected_name
        self._connection_lost = False
        self._auto_reconnect = auto_reconnect
        return connected_name

    def _bind_callbacks(self, source: MidiSourceBase) -> None:
        source.set_callbacks(
            on_clock=self._on_midi_clock,
            on_start=self._on_midi_start,
            on_stop=self._on_midi_stop,
            on_ignored=self._on_midi_ignored,
            on_continue=self._on_midi_continue,
            on_spp=self._on_midi_spp,
        )

    def detach_midi_source(self, stop_audio: bool = True) -> None:
        if self._midi_source is not None:
            self._midi_source.close()
            self._midi_source = None
        if stop_audio:
            self._audio.stop()
            self._free_run = False
        else:
            # Keep the click running at its current tempo/position when the
            # MIDI source is swapped or manually disconnected.
            self._free_run_audio()
        self._resync_pending = False
        self._is_simulated = False
        self._preferred_port_name = None
        self._connection_lost = False

    def poll_midi_connection(self) -> str:
        """
        Monitor live MIDI port availability and handle hot-unplug / auto-reconnect.
        Returns status string: 'ok', 'simulated', 'disconnected', 'lost', or 'reconnected'.
        """
        if self._midi_source is None:
            return "disconnected"
        if self._is_simulated:
            return "simulated"

        if not self._connection_lost:
            if self._midi_source.check_connection():
                return "ok"
            # Port disappeared unexpectedly (USB unplugged / keyboard powered off).
            # Keep the click running at the current tempo/position instead of
            # stopping it; it resumes/syncs when a device sends Start/Continue.
            self._connection_lost = True
            self._resync_pending = self._free_run_audio()
            if not self._resync_pending:
                self._tracker.on_midi_stop()

        # Lost (or a transient check failure): try the preferred port first, then
        # switch to another device so the click keeps getting sync.
        if self._try_reconnect_or_switch():
            return "reconnected"
        return "lost"

    def _try_reconnect_or_switch(self) -> bool:
        """Reopen the preferred port, or switch to another device if it's gone.

        Returns True when a MIDI source is connected again (after a switch) and
        False when no usable port is available. The click keeps free-running
        until the new source sends Start/Continue.
        """
        if not (self._auto_reconnect and self._preferred_port_name):
            return False
        try:
            available = self._midi_source.list_ports()
        except Exception:
            return False
        if self._preferred_port_name in available:
            try:
                self._bind_callbacks(self._midi_source)
                self._midi_source.open_port_by_name(self._preferred_port_name)
                self._connection_lost = False
                return True
            except Exception:
                return False
        # The preferred device is gone. If the click is running and another MIDI
        # device is present, switch to it so the drummer keeps getting sync
        # instead of being left on a stale free-run.
        if self._audio.get_transport_snapshot().is_playing:
            other_ports = [p for p in available if p != self._preferred_port_name]
            if other_ports:
                try:
                    new_name = other_ports[0]
                    self._bind_callbacks(self._midi_source)
                    self._midi_source.open_port_by_name(new_name)
                    self._preferred_port_name = new_name
                    self._connection_lost = False
                    return True
                except Exception:
                    return False
        return False

    def set_time_signature(self, config: TimeSignatureConfig) -> None:
        self._audio.set_time_signature(config)

    def set_sound_profile(self, profile: ClickSoundProfile) -> None:
        self._audio.set_sound_profile(profile)

    def _on_midi_start(self, timestamp: float) -> None:
        # Start means the device began a new transport from position 0.
        self._resync_pending = False
        state = self._tracker.on_midi_start(timestamp)
        self._audio.start(bpm=state.estimated_bpm, start_pulse=0)
        self._free_run = False

    def _on_midi_continue(self, timestamp: float) -> None:
        if self._resync_pending:
            if self._begin_resync(timestamp):
                # The click was free-running through the link drop. Adopt the
                # device tempo/phase without restarting the scheduler at the
                # tracker's stale pulse counter.
                state = self._tracker.on_midi_continue(timestamp)
                self._audio.update_sync(
                    bpm=state.estimated_bpm,
                    midi_pulse_count=state.midi_pulse_count,
                    pulse_timestamp=state.last_pulse_timestamp,
                )
                self._free_run = False
                return
            self._resync_pending = False
        state = self._tracker.on_midi_continue(timestamp)
        self._audio.start(bpm=state.estimated_bpm, start_pulse=state.midi_pulse_count)
        self._free_run = False

    def _on_midi_stop(self, timestamp: float) -> None:
        self._resync_pending = False
        self._tracker.on_midi_stop(timestamp)
        self._audio.stop()
        self._free_run = False

    def _on_midi_spp(self, timestamp: float, midi_beats_16th: int) -> None:
        self._resync_pending = False
        state = self._tracker.on_song_position(midi_beats_16th, timestamp)
        if state.is_playing:
            self._audio.start(bpm=state.estimated_bpm, start_pulse=state.midi_pulse_count)
            self._free_run = False

    def _on_midi_clock(self, timestamp: float) -> None:
        if self._resync_pending:
            if not self._begin_resync(timestamp):
                return
        state = self._tracker.on_midi_clock(timestamp)
        if state.is_playing:
            self._audio.update_sync(
                bpm=state.estimated_bpm,
                midi_pulse_count=state.midi_pulse_count,
                pulse_timestamp=state.last_pulse_timestamp,
            )
            self._free_run = False

    def _begin_resync(self, timestamp: float) -> bool:
        """Re-anchor the tracker to the free-running click before syncing.

        After a link drop the tracker's pulse counter is frozen while the audio
        kept playing. Aligning to the audio's current pulse count prevents the
        next Continue/Clock from restarting the click at a stale position.
        """
        snap = self._audio.get_transport_snapshot()
        if not snap.is_playing:
            self._resync_pending = False
            return False
        # Adopt the click's current tempo first; incoming clocks refine it.
        self._tracker.set_tempo(snap.bpm)
        tracker_pulses = self._tracker.pulse_count
        if snap.total_pulses > 0 or tracker_pulses == 0:
            self._tracker.align_pulse_count(snap.total_pulses, timestamp)
        else:
            # The audio snapshot has no usable pulse position (e.g. a test
            # double); fast-forward the frozen counter by the elapsed gap.
            self._tracker.fast_forward(timestamp)
        self._resync_pending = False
        return True

    def _on_midi_ignored(self) -> None:
        self._tracker.on_ignored_message()

    def get_transport_snapshot(self) -> TransportSnapshot:
        return self._audio.get_transport_snapshot()

    def get_audio_diagnostics(self) -> AudioDiagnostics:
        return self._audio.get_diagnostics()

    def get_midi_diagnostics(self) -> MidiDiagnostics:
        state = self._tracker.get_state()
        connected = (
            self._midi_source is not None
            and self._midi_source.is_connected
            and not self._connection_lost
        )
        if self._connection_lost and self._preferred_port_name:
            name = f"{self._preferred_port_name} (Disconnected)"
        elif self._midi_source is not None:
            name = self._midi_source.source_name
        else:
            name = "Disconnected"

        age_ms = (
            (time.perf_counter() - state.last_event_timestamp) * 1000.0
            if state.last_event_timestamp > 0.0
            else 0.0
        )
        audio_diag = self._audio.get_diagnostics()
        return MidiDiagnostics(
            source_name=name,
            is_connected=connected,
            connection_lost=self._connection_lost,
            is_simulated=self._is_simulated,
            clock_interrupted=state.clock_interrupted,
            clock_pulse_count=state.clock_pulse_total,
            start_count=state.start_count,
            continue_count=state.continue_count,
            stop_count=state.stop_count,
            spp_count=state.spp_count,
            last_spp_beats=state.last_spp_beats,
            ignored_message_count=state.ignored_count,
            estimated_bpm=state.estimated_bpm,
            clock_hz=state.clock_hz,
            jitter_ms=state.jitter_ms,
            phase_error_pulses=round(audio_diag.phase_error_pulses, 3),
            last_event_age_ms=round(age_ms, 1),
            last_clock_timestamp=state.last_clock_timestamp,
        )
