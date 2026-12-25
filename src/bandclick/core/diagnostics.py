"""
Diagnostic telemetry and transport snapshot data models.
Designed as plain immutable/copyable structures compatible with future C++/JUCE IPC or ABI.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class TransportSnapshot:
    """Thread-safe snapshot of current musical playback state for GUI display."""

    is_playing: bool = False
    bpm: float = 120.0
    bar_number: int = 1
    beat_number: int = 1
    group_index: int = 0
    pulse_in_bar: int = 0
    total_pulses: int = 0
    last_click_kind: Optional[str] = None
    click_counter: int = 0
    peak_left: float = 0.0
    peak_right: float = 0.0
    accent_peak: float = 0.0
    main_peak: float = 0.0
    subdiv_peak: float = 0.0


@dataclass(frozen=True)
class AudioDiagnostics:
    """Live telemetry from the continuous audio stream and callback."""

    is_stream_active: bool = False
    device_name: str = "None"
    host_api: str = "None"
    wasapi_mode: str = "Inactive"  # "WASAPI Exclusive", "WASAPI Shared (Fallback)", "Other"
    sample_rate: int = 48000
    buffer_frames: int = 256
    channels: int = 2
    reported_output_latency_ms: float = 0.0
    callback_count: int = 0
    output_underflow_count: int = 0
    callback_overrun_count: int = 0
    last_callback_ms: float = 0.0
    max_callback_ms: float = 0.0
    buffer_budget_ms: float = 0.0
    phase_error_pulses: float = 0.0
    last_error: str = ""


@dataclass(frozen=True)
class MidiDiagnostics:
    """Live telemetry from the MIDI input or Timing Test simulator."""

    source_name: str = "Disconnected"
    is_connected: bool = False
    connection_lost: bool = False
    is_simulated: bool = False
    clock_interrupted: bool = False
    clock_pulse_count: int = 0
    start_count: int = 0
    continue_count: int = 0
    stop_count: int = 0
    spp_count: int = 0
    last_spp_beats: int = 0
    ignored_message_count: int = 0
    estimated_bpm: float = 120.0
    clock_hz: float = 0.0
    jitter_ms: float = 0.0
    phase_error_pulses: float = 0.0
    last_event_age_ms: float = 0.0
    last_clock_timestamp: float = 0.0
