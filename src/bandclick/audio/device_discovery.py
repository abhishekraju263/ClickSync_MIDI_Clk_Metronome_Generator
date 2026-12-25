"""
Windows audio device discovery with WASAPI prioritization.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional
import sounddevice as sd


@dataclass(frozen=True)
class AudioDeviceInfo:
    """Describes an available audio output device."""

    index: int
    name: str
    host_api_name: str
    is_wasapi: bool
    max_output_channels: int
    default_sample_rate: int
    is_default_for_api: bool

    @property
    def display_label(self) -> str:
        default_tag = " [Default]" if self.is_default_for_api else ""
        return f"{self.name} ({self.host_api_name}, {self.default_sample_rate} Hz){default_tag}"


def list_output_devices() -> List[AudioDeviceInfo]:
    """
    Enumerate output audio devices, placing Windows WASAPI devices first
    (prioritizing headphone / speaker endpoints).
    """
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()

    wasapi_indices = {
        idx for idx, api in enumerate(hostapis)
        if "WASAPI" in str(api.get("name", "")).upper()
    }

    results: List[AudioDeviceInfo] = []
    for idx, dev in enumerate(devices):
        max_out = int(dev.get("max_output_channels", 0))
        if max_out <= 0:
            continue

        api_idx = int(dev.get("hostapi", -1))
        api_info = hostapis[api_idx] if 0 <= api_idx < len(hostapis) else {}
        api_name = str(api_info.get("name", "Unknown"))
        is_wasapi = api_idx in wasapi_indices
        is_default = (api_info.get("default_output_device") == idx)

        results.append(
            AudioDeviceInfo(
                index=idx,
                name=str(dev.get("name", f"Device {idx}")),
                host_api_name=api_name,
                is_wasapi=is_wasapi,
                max_output_channels=max_out,
                default_sample_rate=int(round(float(dev.get("default_samplerate", 48000)))),
                is_default_for_api=is_default,
            )
        )

    # Sort: WASAPI devices first, wired Realtek/headphone jack first, default output, index
    def _sort_key(d: AudioDeviceInfo) -> tuple:
        upper = d.name.upper()
        if "REALTEK" in upper or "SPEAKER/HP" in upper:
            jack_priority = 0
        elif "HEADPHONE" in upper:
            jack_priority = 1
        else:
            jack_priority = 2
        return (0 if d.is_wasapi else 1, jack_priority, 0 if d.is_default_for_api else 1, d.index)

    results.sort(key=_sort_key)
    return results


def pick_preferred_output_device() -> Optional[AudioDeviceInfo]:
    """Return the top recommended output device (WASAPI headphone/default if available)."""
    devices = list_output_devices()
    return devices[0] if devices else None
