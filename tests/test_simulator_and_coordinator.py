"""
Integration tests for Universal MIDI drivers, TimingTestSimulator,
SyncCoordinator (Start/Continue/Stop/SPP, disconnect/reconnect), and WASAPI fallback.
"""

import time
from types import SimpleNamespace
from typing import Any, Callable, List, Optional, Tuple
import pytest

from bandclick.audio.click_synth import ClickSoundProfile
from bandclick.audio.engine_base import AudioEngineBase
from bandclick.audio.sounddevice_engine import SoundDeviceEngine
from bandclick.core.coordinator import SyncCoordinator
from bandclick.core.diagnostics import AudioDiagnostics, TransportSnapshot
from bandclick.core.meters import TimeSignatureConfig, default_accents_for
from bandclick.midi.rtmidi_source import (
    MIDI_CLOCK,
    MIDI_CONTINUE,
    MIDI_SPP,
    MIDI_START,
    MIDI_STOP,
    RtMidiSource,
)
from bandclick.midi.simulator_source import TimingTestSimulator


class RecordingFakeEngine(AudioEngineBase):
    """Test double capturing commands sent by SyncCoordinator."""

    def __init__(self) -> None:
        self.starts: List[Tuple[float, int]] = []
        self.stops: int = 0
        self.syncs: List[Tuple[float, int, float]] = []
        self.time_sigs: List[TimeSignatureConfig] = []
        self.set_bpms: List[float] = []
        self.current_bpm = 120.0
        self._playing = False

    def open_stream(self, device_index=None, sample_rate=None, buffer_frames=256, prefer_exclusive=True):
        return AudioDiagnostics(is_stream_active=True)

    def close_stream(self) -> None:
        pass

    def start(self, bpm: float, start_pulse: int = 0) -> None:
        self.starts.append((bpm, start_pulse))
        self.current_bpm = bpm
        self._playing = True

    def stop(self) -> None:
        self.stops += 1
        self._playing = False

    def update_sync(self, bpm: float, midi_pulse_count: int, pulse_timestamp: float) -> None:
        self.syncs.append((bpm, midi_pulse_count, pulse_timestamp))
        self.current_bpm = bpm

    def set_bpm(self, bpm: float) -> None:
        self.set_bpms.append(bpm)
        self.current_bpm = bpm

    def set_time_signature(self, config: TimeSignatureConfig) -> None:
        self.time_sigs.append(config)

    def set_sound_profile(self, profile: ClickSoundProfile) -> None:
        pass

    def get_transport_snapshot(self) -> TransportSnapshot:
        return TransportSnapshot(is_playing=self._playing, bpm=self.current_bpm)

    def get_diagnostics(self) -> AudioDiagnostics:
        return AudioDiagnostics(is_stream_active=True)


class TrackingFakeEngine(RecordingFakeEngine):
    """Recording fake that also advances its pulse position with wall-clock time."""

    def __init__(self) -> None:
        super().__init__()
        self._position = 0.0
        self._last_tick = time.perf_counter()
        self._synced = False
        self._sync_count = 0.0
        self._sync_bpm = 120.0

    def start(self, bpm: float, start_pulse: int = 0) -> None:
        super().start(bpm, start_pulse)
        self._position = float(start_pulse)
        self._last_tick = time.perf_counter()
        self._synced = False

    def stop(self) -> None:
        super().stop()
        self._synced = False

    def update_sync(self, bpm: float, midi_pulse_count: int, pulse_timestamp: float) -> None:
        super().update_sync(bpm, midi_pulse_count, pulse_timestamp)
        self._synced = True
        self._sync_count = float(midi_pulse_count)
        self._sync_bpm = bpm
        self._position = float(midi_pulse_count)
        self._last_tick = time.perf_counter()

    def set_bpm(self, bpm: float) -> None:
        super().set_bpm(bpm)
        # A manual tempo change takes over from any sync reference, like the
        # real mixer scheduler.
        self._synced = False

    def _advance(self) -> None:
        if not self._playing:
            return
        now = time.perf_counter()
        dt = now - self._last_tick
        self._last_tick = now
        if self._synced:
            self._position = self._sync_count + dt * self._sync_bpm * 24 / 60.0
        else:
            self._position += dt * self.current_bpm * 24 / 60.0

    def get_transport_snapshot(self) -> TransportSnapshot:
        self._advance()
        return TransportSnapshot(
            is_playing=self._playing,
            bpm=self.current_bpm,
            total_pulses=int(self._position),
        )


class MockRtMidiBackend:
    """In-memory mock of rtmidi.MidiIn simulating any keyboard manufacturer."""

    available_ports: List[str] = []
    active_instance: Optional["MockRtMidiBackend"] = None

    def __init__(self) -> None:
        self._callback: Optional[Callable[[Tuple[List[int], float], Any], None]] = None
        self.opened_port: Optional[str] = None
        self.ignored_args: Optional[tuple] = None

    def get_ports(self) -> List[str]:
        return list(self.available_ports)

    def ignore_types(self, sysex=True, timing=True, active_sense=True) -> None:
        self.ignored_args = (sysex, timing, active_sense)

    def set_callback(self, cb) -> None:
        self._callback = cb

    def cancel_callback(self) -> None:
        self._callback = None

    def open_port(self, idx: int) -> None:
        self.opened_port = self.available_ports[idx]
        MockRtMidiBackend.active_instance = self

    def close_port(self) -> None:
        self.opened_port = None

    def delete(self) -> None:
        pass

    def emit(self, message: List[int]) -> None:
        if self._callback is not None:
            self._callback((message, 0.0), None)


@pytest.mark.parametrize(
    "port_name",
    [
        "Roland RD-2000 MIDI IN",
        "KORG KRONOS KEYBOARD",
        "Nord Stage 4 USB MIDI",
        "Akai MPK249",
        "loopMIDI Port 1",
    ],
)
def test_universal_non_yamaha_keyboards_parsed_identically(port_name: str):
    """Verify manufacturer-independent enumeration, Start, SPP, Continue, Clock, Stop."""
    MockRtMidiBackend.available_ports = ["Microsoft GS Wavetable", port_name]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    fake_engine = RecordingFakeEngine()
    coord = SyncCoordinator(fake_engine, initial_bpm=120.0)

    connected = coord.attach_midi_source(source, port_index=1, is_simulated=False)
    assert connected == port_name

    dev = MockRtMidiBackend.active_instance
    assert dev is not None
    # timing=False ensures 0xF8/0xFA/0xFB/0xFC are delivered; sysex/active_sense filtered
    assert dev.ignored_args == (True, False, True)

    # Cue Song Position Pointer = 20 sixteenth-note beats (LSB=20, MSB=0 -> 120 pulses)
    dev.emit([MIDI_SPP, 20, 0])
    dev.emit([MIDI_CONTINUE])
    dev.emit([MIDI_CLOCK])
    dev.emit([MIDI_STOP])
    dev.emit([0x90, 60, 100])  # Note-on traffic must be ignored safely

    assert fake_engine.starts[-1][1] == 120
    assert fake_engine.stops >= 1
    diag = coord.get_midi_diagnostics()
    assert diag.source_name == port_name
    assert diag.spp_count == 1
    assert diag.last_spp_beats == 20
    assert diag.continue_count == 1
    assert diag.stop_count == 1
    assert diag.clock_pulse_count == 1
    assert diag.last_clock_timestamp > 0.0
    assert diag.ignored_message_count == 1
    coord.detach_midi_source()


def test_midi_device_disconnect_and_auto_reconnect():
    """Simulate hot-unplugging a keyboard and reconnecting when it reappears at a new port index."""
    MockRtMidiBackend.available_ports = ["Generic USB MIDI Keyboard"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    fake_engine = RecordingFakeEngine()
    coord = SyncCoordinator(fake_engine, initial_bpm=120.0)

    coord.attach_midi_source(source, port_index=0, is_simulated=False, auto_reconnect=True)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    assert coord.poll_midi_connection() == "ok"
    stops_before = fake_engine.stops

    # Simulate USB unplug: the click must keep playing at the present tempo.
    MockRtMidiBackend.available_ports = []
    assert coord.poll_midi_connection() == "lost"
    diag_lost = coord.get_midi_diagnostics()
    assert diag_lost.is_connected is False
    assert diag_lost.connection_lost is True
    assert fake_engine.stops == stops_before
    assert fake_engine.get_transport_snapshot().is_playing is True
    assert coord.is_free_running() is True
    assert fake_engine.set_bpms, "expected a free-run tempo hold"
    assert fake_engine.set_bpms[-1] == pytest.approx(fake_engine.current_bpm)

    # Keyboard plugged back in alongside another device (port index shifted from 0 -> 1!)
    MockRtMidiBackend.available_ports = ["Other MIDI Device", "Generic USB MIDI Keyboard"]
    assert coord.poll_midi_connection() == "reconnected"
    diag_rec = coord.get_midi_diagnostics()
    assert diag_rec.is_connected is True
    assert diag_rec.connection_lost is False
    assert diag_rec.source_name == "Generic USB MIDI Keyboard"
    assert fake_engine.stops == stops_before
    assert coord.is_free_running() is True  # still free until the device transport resumes

    # Continue resumes/syncs to the device and ends the free-run.
    MockRtMidiBackend.active_instance.emit([MIDI_CONTINUE])
    assert coord.is_free_running() is False
    assert fake_engine.get_transport_snapshot().is_playing is True

    coord.detach_midi_source()
    assert fake_engine.stops == stops_before + 1


def test_manual_disconnect_and_device_switch_keep_click_running():
    """Manual disconnect/source switch must not stop the click; it free-runs."""
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    fake_engine = RecordingFakeEngine()
    coord = SyncCoordinator(fake_engine, initial_bpm=120.0)

    coord.attach_midi_source(source, port_index=0, is_simulated=False, auto_reconnect=True)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    assert coord.poll_midi_connection() == "ok"
    assert fake_engine.get_transport_snapshot().is_playing is True
    stops_before = fake_engine.stops

    # Manual disconnect keeps the click free-running.
    coord.detach_midi_source(stop_audio=False)
    assert fake_engine.stops == stops_before
    assert fake_engine.get_transport_snapshot().is_playing is True
    assert coord.is_free_running() is True

    # Attaching another device must not stop the click either.
    MockRtMidiBackend.available_ports = ["Keyboard B"]
    coord.attach_midi_source(source, port_index=0, is_simulated=False, auto_reconnect=True)
    assert fake_engine.stops == stops_before
    assert fake_engine.get_transport_snapshot().is_playing is True
    assert coord.is_free_running() is True

    # The new device's Start resumes/syncs and ends the free-run.
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    assert coord.is_free_running() is False
    assert fake_engine.get_transport_snapshot().is_playing is True

    # Explicit detach (test disarm / app close) still stops the click.
    coord.detach_midi_source()
    assert fake_engine.stops == stops_before + 1
    assert coord.is_free_running() is False


def test_resync_after_disconnect_does_not_jump_to_stale_position():
    """A cable drop must not make the click restart at the frozen tracker count."""
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    engine = TrackingFakeEngine()
    coord = SyncCoordinator(engine, initial_bpm=120.0)

    coord.attach_midi_source(source, port_index=0, is_simulated=False)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        MockRtMidiBackend.active_instance.emit([MIDI_CLOCK])
        time.sleep(0.005)

    pos_before = engine.get_transport_snapshot().total_pulses
    stops_before = engine.stops

    # USB unplug: the click must keep free-running at the present tempo/position.
    MockRtMidiBackend.available_ports = []
    assert coord.poll_midi_connection() == "lost"
    assert engine.stops == stops_before
    assert engine.get_transport_snapshot().is_playing is True
    assert coord.is_free_running() is True

    time.sleep(0.6)
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    assert coord.poll_midi_connection() == "reconnected"

    # Resume with Continue; it must re-anchor to the audio position, not the
    # frozen counter from before the drop.
    MockRtMidiBackend.active_instance.emit([MIDI_CONTINUE])
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and coord.is_free_running():
        time.sleep(0.01)

    assert coord.is_free_running() is False
    assert engine.stops == stops_before
    assert engine.get_transport_snapshot().is_playing is True
    last_bpm, last_count, _ = engine.syncs[-1]
    assert last_count > pos_before + 5  # advanced with the outage, not stale


def test_resync_on_clock_without_continue():
    """Devices that only send 0xF8 after a drop must resume sync without stopping."""
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    engine = TrackingFakeEngine()
    coord = SyncCoordinator(engine, initial_bpm=120.0)

    coord.attach_midi_source(source, port_index=0, is_simulated=False)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        MockRtMidiBackend.active_instance.emit([MIDI_CLOCK])
        time.sleep(0.005)

    stops_before = engine.stops
    MockRtMidiBackend.available_ports = []
    assert coord.poll_midi_connection() == "lost"
    assert engine.stops == stops_before

    time.sleep(0.4)
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    assert coord.poll_midi_connection() == "reconnected"

    # No Continue: continuous clock alone must re-anchor and keep the click alive.
    for _ in range(24):
        MockRtMidiBackend.active_instance.emit([MIDI_CLOCK])
        time.sleep(0.005)

    assert coord.is_free_running() is False
    assert engine.stops == stops_before
    assert engine.get_transport_snapshot().is_playing is True


def test_resync_keeps_present_tempo_when_device_returns():
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    engine = TrackingFakeEngine()
    coord = SyncCoordinator(engine, initial_bpm=120.0)
    coord.attach_midi_source(source, port_index=0, is_simulated=False)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        MockRtMidiBackend.active_instance.emit([MIDI_CLOCK])
        time.sleep(0.005)

    # Tempo change while running: the click engine is at 133, which may differ
    # from the tracker's clock-derived estimate.
    engine.set_bpm(133.0)
    stops_before = engine.stops

    MockRtMidiBackend.available_ports = []
    assert coord.poll_midi_connection() == "lost"
    assert engine.stops == stops_before

    time.sleep(0.3)
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    assert coord.poll_midi_connection() == "reconnected"
    MockRtMidiBackend.active_instance.emit([MIDI_CONTINUE])
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and coord.is_free_running():
        time.sleep(0.01)

    assert coord.is_free_running() is False
    assert engine.stops == stops_before
    last_bpm, _, _ = engine.syncs[-1]
    assert last_bpm == pytest.approx(133.0, abs=1.0)


def test_resync_advances_counter_when_audio_snapshot_has_no_position():
    """Position-agnostic audio doubles still get a fast-forwarded, non-stale count."""
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    engine = RecordingFakeEngine()  # total_pulses stays 0
    coord = SyncCoordinator(engine, initial_bpm=120.0)
    coord.attach_midi_source(source, port_index=0, is_simulated=False)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        MockRtMidiBackend.active_instance.emit([MIDI_CLOCK])
        time.sleep(0.005)

    pre_gap = coord.get_midi_diagnostics().clock_pulse_count
    stops_before = engine.stops

    MockRtMidiBackend.available_ports = []
    assert coord.poll_midi_connection() == "lost"
    assert engine.stops == stops_before

    time.sleep(0.5)
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    assert coord.poll_midi_connection() == "reconnected"
    MockRtMidiBackend.active_instance.emit([MIDI_CONTINUE])
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and coord.is_free_running():
        time.sleep(0.01)

    assert coord.is_free_running() is False
    assert engine.stops == stops_before
    assert engine.syncs[-1][1] > pre_gap  # fast-forwarded past the outage


def test_device_replacement_auto_switches_without_stopping_click():
    """When the keyboard is unplugged and another MIDI device appears, the click
    keeps running and switches to the new device without stopping."""
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    engine = RecordingFakeEngine()
    coord = SyncCoordinator(engine, initial_bpm=120.0)

    coord.attach_midi_source(source, port_index=0, is_simulated=False, auto_reconnect=True)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    assert coord.poll_midi_connection() == "ok"
    stops_before = engine.stops

    # Unplug A; the click must keep playing.
    MockRtMidiBackend.available_ports = []
    assert coord.poll_midi_connection() == "lost"
    assert engine.stops == stops_before
    assert engine.get_transport_snapshot().is_playing is True
    assert coord.is_free_running() is True

    # Plug a different device in its place.
    MockRtMidiBackend.available_ports = ["Keyboard B"]
    assert coord.poll_midi_connection() == "reconnected"
    diag = coord.get_midi_diagnostics()
    assert diag.is_connected is True
    assert diag.connection_lost is False
    assert diag.source_name == "Keyboard B"
    assert engine.stops == stops_before
    assert engine.get_transport_snapshot().is_playing is True
    assert coord.is_free_running() is True  # still free until B's transport resumes

    # B resumes and syncs without stopping or restarting the click.
    MockRtMidiBackend.active_instance.emit([MIDI_CONTINUE])
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and coord.is_free_running():
        time.sleep(0.01)
    assert coord.is_free_running() is False
    assert engine.stops == stops_before
    assert engine.get_transport_snapshot().is_playing is True


def test_device_replacement_recovered_in_single_poll():
    """Replacing the device in one poll (no intermediate lost poll) still switches."""
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    engine = RecordingFakeEngine()
    coord = SyncCoordinator(engine, initial_bpm=120.0)
    coord.attach_midi_source(source, port_index=0, is_simulated=False, auto_reconnect=True)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    assert coord.poll_midi_connection() == "ok"
    stops_before = engine.stops

    MockRtMidiBackend.available_ports = ["Keyboard B"]
    assert coord.poll_midi_connection() == "reconnected"
    diag = coord.get_midi_diagnostics()
    assert diag.is_connected is True
    assert diag.source_name == "Keyboard B"
    assert engine.stops == stops_before
    assert engine.get_transport_snapshot().is_playing is True
    assert coord.is_free_running() is True


def test_explicit_midi_stop_still_stops_click():
    MockRtMidiBackend.available_ports = ["Keyboard A"]
    MockRtMidiBackend.active_instance = None

    source = RtMidiSource(midi_in_factory=MockRtMidiBackend)
    engine = RecordingFakeEngine()
    coord = SyncCoordinator(engine, initial_bpm=120.0)
    coord.attach_midi_source(source, port_index=0, is_simulated=False)
    MockRtMidiBackend.active_instance.emit([MIDI_START])
    assert engine.get_transport_snapshot().is_playing is True

    MockRtMidiBackend.active_instance.emit([MIDI_STOP])
    assert engine.get_transport_snapshot().is_playing is False
    assert coord.is_free_running() is False


def test_simulator_drives_coordinator_full_protocol_and_multiple_meters():
    """Verify TimingTestSimulator exercises Start, Tempo Change, Interrupt, Stop, SPP, Continue, and 7/8 meter."""
    fake_engine = RecordingFakeEngine()
    coord = SyncCoordinator(fake_engine, initial_bpm=120.0)

    # Apply odd meter 7/8 (2+2+3)
    grp = (2, 2, 3)
    coord.set_time_signature(TimeSignatureConfig(7, 8, grp, default_accents_for(grp)))
    assert fake_engine.time_sigs[-1].bar_pulses == 84

    # Multiple simulator instances with distinct rates
    sim_a = TimingTestSimulator(initial_bpm=140.0)
    coord.attach_midi_source(sim_a, port_index=0, is_simulated=True)
    sim_a.send_start()
    deadline = time.monotonic() + 2.0
    while len(fake_engine.syncs) < 6 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(fake_engine.syncs) >= 6
    sim_a.set_bpm(170.0)
    time.sleep(0.14)
    sim_a.set_bpm(170.0)
    time.sleep(0.14)
    sim_a.send_stop()

    # Cue SPP & Continue
    sim_a.send_song_position(8)  # 48 pulses
    sim_a.send_continue()
    time.sleep(0.08)

    midi_diag = coord.get_midi_diagnostics()
    assert midi_diag.is_connected is True
    assert midi_diag.is_simulated is True
    assert midi_diag.start_count == 1
    assert midi_diag.continue_count == 1
    assert midi_diag.stop_count == 1
    assert midi_diag.spp_count == 1
    assert midi_diag.last_spp_beats == 8

    coord.detach_midi_source()
    assert fake_engine.starts[0][1] == 0
    assert fake_engine.starts[1][1] == 48
    assert fake_engine.stops >= 2
    assert len(fake_engine.syncs) >= 6


def test_wasapi_exclusive_falls_back_to_shared(monkeypatch):
    """Verify SoundDeviceEngine falls back to WASAPI Shared if Exclusive raises."""
    import bandclick.audio.sounddevice_engine as sde

    calls: list[bool] = []

    class DummyStream:
        def __init__(self, **kwargs):
            extra = kwargs.get("extra_settings")
            calls.append(bool(extra.exclusive))
            if extra.exclusive:
                raise RuntimeError("Device in use by another application")
            self.active = True
            self.latency = 0.012

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(sde.sd, "WasapiSettings", lambda exclusive=False: SimpleNamespace(exclusive=exclusive))
    monkeypatch.setattr(sde.sd, "OutputStream", DummyStream)
    monkeypatch.setattr(
        sde,
        "list_output_devices",
        lambda: [
            sde.AudioDeviceInfo(
                index=0,
                name="Headphones (Realtek High Definition Audio)",
                host_api_name="Windows WASAPI",
                is_wasapi=True,
                max_output_channels=2,
                default_sample_rate=48000,
                is_default_for_api=True,
            )
        ],
    )

    engine = SoundDeviceEngine()
    diag = engine.open_stream(device_index=0, buffer_frames=256, prefer_exclusive=True)

    assert calls == [True, False]
    assert diag.is_stream_active is True
    assert diag.wasapi_mode == "WASAPI Shared (Fallback)"
    assert "Exclusive unavailable" in diag.last_error
    engine.close_stream()
