"""
Universal live MIDI input driver backed by python-rtmidi.

Manufacturer-independent: enumerates any standard MIDI input device and parses
standard MIDI 1.0 Timing Clock (0xF8), Start (0xFA), Continue (0xFB), Stop (0xFC),
and Song Position Pointer (0xF2), while filtering Active Sensing (0xFE) and SysEx.
"""

from __future__ import annotations

import time
from typing import Any, Callable, List, Optional, Tuple
import rtmidi

from bandclick.midi.base import MidiSourceBase

MIDI_SPP = 0xF2
MIDI_CLOCK = 0xF8
MIDI_START = 0xFA
MIDI_CONTINUE = 0xFB
MIDI_STOP = 0xFC


class RtMidiSource(MidiSourceBase):
    """Receives timestamped MIDI System Realtime and Song Position Pointer messages."""

    def __init__(self, midi_in_factory: Optional[Callable[[], Any]] = None) -> None:
        super().__init__()
        self._midi_in_factory = midi_in_factory or rtmidi.MidiIn
        self._midi_in: Optional[Any] = None
        self._connected = False
        self._source_name = "Disconnected"

    def list_ports(self) -> List[str]:
        probe = self._midi_in_factory()
        try:
            return list(probe.get_ports())
        finally:
            probe.delete()

    def open_port(self, port_index: int) -> str:
        self.close()
        midi_in = self._midi_in_factory()
        ports = list(midi_in.get_ports())
        if port_index < 0 or port_index >= len(ports):
            midi_in.delete()
            raise IndexError(f"MIDI port index {port_index} out of range (found {len(ports)} ports).")

        # Deliver timing clock/start/continue/stop (timing=False), drop sysex & active sensing
        midi_in.ignore_types(sysex=True, timing=False, active_sense=True)
        midi_in.set_callback(self._handle_rtmidi_event)
        midi_in.open_port(port_index)

        self._midi_in = midi_in
        self._connected = True
        self._source_name = ports[port_index]
        return self._source_name

    def close(self) -> None:
        if self._midi_in is not None:
            try:
                self._midi_in.cancel_callback()
            except Exception:
                pass
            try:
                self._midi_in.close_port()
            except Exception:
                pass
            try:
                self._midi_in.delete()
            except Exception:
                pass
            self._midi_in = None
        self._connected = False
        self._source_name = "Disconnected"

    def check_connection(self) -> bool:
        """
        Verify that the currently opened MIDI port is still present on the system.
        If it disappeared (USB cable unplugged / power-cycled), close cleanly and return False.
        """
        if not self._connected or self._midi_in is None:
            return False
        try:
            current_ports = self.list_ports()
        except Exception:
            self.close()
            return False

        if self._source_name not in current_ports:
            self.close()
            return False
        return True

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def source_name(self) -> str:
        return self._source_name

    def _handle_rtmidi_event(self, event: Tuple[List[int], float], data: Any = None) -> None:
        now = time.perf_counter()
        message, _delta_time = event
        if not message:
            return

        status_byte = message[0]
        if status_byte == MIDI_CLOCK:
            if self._on_clock is not None:
                self._on_clock(now)
        elif status_byte == MIDI_START:
            if self._on_start is not None:
                self._on_start(now)
        elif status_byte == MIDI_CONTINUE:
            if self._on_continue is not None:
                self._on_continue(now)
        elif status_byte == MIDI_STOP:
            if self._on_stop is not None:
                self._on_stop(now)
        elif status_byte == MIDI_SPP and len(message) >= 3:
            lsb = message[1] & 0x7F
            msb = message[2] & 0x7F
            midi_beats_16th = (msb << 7) | lsb
            if self._on_spp is not None:
                self._on_spp(now, midi_beats_16th)
        else:
            if self._on_ignored is not None:
                self._on_ignored()
