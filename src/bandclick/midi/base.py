"""Abstract MIDI Clock / Transport source contract (manufacturer-independent)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, List, Optional

MidiTimestampCallback = Callable[[float], None]
MidiSppCallback = Callable[[float, int], None]
MidiVoidCallback = Callable[[], None]


class MidiSourceBase(ABC):
    """Common interface for live USB MIDI and Timing Test Simulator sources."""

    def __init__(self) -> None:
        self._on_clock: Optional[MidiTimestampCallback] = None
        self._on_start: Optional[MidiTimestampCallback] = None
        self._on_continue: Optional[MidiTimestampCallback] = None
        self._on_stop: Optional[MidiTimestampCallback] = None
        self._on_spp: Optional[MidiSppCallback] = None
        self._on_ignored: Optional[MidiVoidCallback] = None

    def set_callbacks(
        self,
        on_clock: MidiTimestampCallback,
        on_start: MidiTimestampCallback,
        on_stop: MidiTimestampCallback,
        on_ignored: Optional[MidiVoidCallback] = None,
        on_continue: Optional[MidiTimestampCallback] = None,
        on_spp: Optional[MidiSppCallback] = None,
    ) -> None:
        self._on_clock = on_clock
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_ignored = on_ignored
        self._on_continue = on_continue
        self._on_spp = on_spp

    @abstractmethod
    def list_ports(self) -> List[str]:
        """Return available MIDI input port names."""

    @abstractmethod
    def open_port(self, port_index: int) -> str:
        """Open a MIDI input source by index and begin listening. Returns port name."""

    def open_port_by_name(self, port_name: str) -> str:
        """Open a MIDI input port matching `port_name`. Raises ValueError if unavailable."""
        ports = self.list_ports()
        for idx, name in enumerate(ports):
            if name == port_name:
                return self.open_port(idx)
        raise ValueError(f"MIDI port '{port_name}' is not currently available.")

    @abstractmethod
    def close(self) -> None:
        """Close the active MIDI source cleanly."""

    def check_connection(self) -> bool:
        """Verify the active MIDI port is still connected and available."""
        return self.is_connected

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if a MIDI source is active."""

    @property
    @abstractmethod
    def source_name(self) -> str:
        """Return active MIDI port or simulator label."""
