"""
Abstract Audio Engine interface.

Designed as the migration seam between the Python/PortAudio engine and a
future compiled C++/JUCE audio engine DLL without modifying UI or core meter logic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from bandclick.audio.click_synth import ClickSoundProfile
from bandclick.core.diagnostics import AudioDiagnostics, TransportSnapshot
from bandclick.core.meters import TimeSignatureConfig


class AudioEngineBase(ABC):
    """Contract for continuous low-latency click audio engines."""

    @abstractmethod
    def open_stream(
        self,
        device_index: Optional[int] = None,
        sample_rate: Optional[int] = None,
        buffer_frames: int = 256,
        prefer_exclusive: bool = True,
    ) -> AudioDiagnostics:
        """Open and start a continuous audio output stream (outputs silence until started)."""

    @abstractmethod
    def close_stream(self) -> None:
        """Stop and close the audio output stream cleanly."""

    @abstractmethod
    def start(self, bpm: float, start_pulse: int = 0) -> None:
        """Begin sample-accurate click scheduling immediately from start_pulse."""

    @abstractmethod
    def stop(self) -> None:
        """Halt new click triggers cleanly while letting active click tails decay."""

    @abstractmethod
    def update_sync(
        self,
        bpm: float,
        midi_pulse_count: int,
        pulse_timestamp: float,
    ) -> None:
        """Update tempo and MIDI clock phase reference for PLL drift correction."""

    def set_bpm(self, bpm: float) -> None:
        """Change tempo in place without resetting the transport position.

        Engines that support in-place tempo changes override this method.
        """
        raise NotImplementedError("set_bpm is not supported by this engine")

    @abstractmethod
    def set_time_signature(self, config: TimeSignatureConfig) -> None:
        """Update active time signature, beat grouping, accents, and subdivisions."""

    @abstractmethod
    def set_sound_profile(self, profile: ClickSoundProfile) -> None:
        """Update click sound preset and gain levels."""

    @abstractmethod
    def get_transport_snapshot(self) -> TransportSnapshot:
        """Return latest transport state for UI rendering."""

    @abstractmethod
    def get_diagnostics(self) -> AudioDiagnostics:
        """Return latest stream diagnostics, underrun counts, and callback timing."""
