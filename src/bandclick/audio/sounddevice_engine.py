"""
Continuous PortAudio / sounddevice audio engine for Windows.

Prefers WASAPI Exclusive mode for lowest latency and bypasses Windows mixer
resampling; automatically falls back to WASAPI Shared if Exclusive mode is
unavailable or held by another application.
"""

from __future__ import annotations

from collections import deque
import time
from typing import Any, Deque, Optional, Tuple
import numpy as np
import sounddevice as sd

from bandclick.audio.click_synth import (
    ClickSoundProfile,
    RenderedClickSet,
    synthesize_click_set,
)
from bandclick.audio.device_discovery import AudioDeviceInfo, list_output_devices
from bandclick.audio.engine_base import AudioEngineBase
from bandclick.audio.mixer_scheduler import MixerScheduler
from bandclick.core.diagnostics import AudioDiagnostics, TransportSnapshot
from bandclick.core.meters import (
    TimeSignatureConfig,
    default_accents_for,
    default_grouping_for,
)


class SoundDeviceEngine(AudioEngineBase):
    """
    PortAudio-backed continuous click audio engine.
    Communication into the real-time audio callback uses a lock-free deque
    and immutable snapshot references.
    """

    def __init__(
        self,
        initial_time_signature: Optional[TimeSignatureConfig] = None,
        initial_sound_profile: Optional[ClickSoundProfile] = None,
    ) -> None:
        if initial_time_signature is None:
            grp = default_grouping_for(4, 4)
            initial_time_signature = TimeSignatureConfig(
                numerator=4,
                denominator=4,
                grouping=grp,
                group_accents=default_accents_for(grp),
            )
        self._time_sig = initial_time_signature
        self._sound_profile = initial_sound_profile or ClickSoundProfile()

        self._stream: Optional[sd.OutputStream] = None
        self._scheduler: Optional[MixerScheduler] = None
        self._cmd_queue: Deque[Tuple[str, Any]] = deque()

        # Active stream metadata
        self._device_name = "None"
        self._host_api = "None"
        self._wasapi_mode = "Inactive"
        self._sample_rate = 48000
        self._buffer_frames = 256
        self._channels = 2
        self._reported_latency_ms = 0.0
        self._last_error = ""

        # Callback telemetry (updated inside audio callback, read by UI thread)
        self._callback_count = 0
        self._output_underflow_count = 0
        self._callback_overrun_count = 0
        self._last_callback_ms = 0.0
        self._max_callback_ms = 0.0
        self._last_phase_error_pulses = 0.0
        self._latest_transport = TransportSnapshot()

    def open_stream(
        self,
        device_index: Optional[int] = None,
        sample_rate: Optional[int] = None,
        buffer_frames: int = 256,
        prefer_exclusive: bool = True,
    ) -> AudioDiagnostics:
        self.close_stream()
        self._reset_telemetry()

        devices = list_output_devices()
        target_dev: Optional[AudioDeviceInfo] = None
        if device_index is not None:
            for d in devices:
                if d.index == device_index:
                    target_dev = d
                    break
        if target_dev is None and devices:
            target_dev = devices[0]

        if target_dev is None:
            self._last_error = "No audio output devices found."
            return self.get_diagnostics()

        chosen_rate = int(sample_rate or target_dev.default_sample_rate or 48000)
        channels = min(2, max(1, target_dev.max_output_channels))
        self._sample_rate = chosen_rate
        self._buffer_frames = int(buffer_frames)
        self._channels = channels
        self._device_name = target_dev.name
        self._host_api = target_dev.host_api_name

        # Pre-render click buffers OUTSIDE the callback
        click_set = synthesize_click_set(chosen_rate, self._sound_profile)
        self._scheduler = MixerScheduler(chosen_rate, click_set, self._time_sig)
        self._cmd_queue.clear()

        stream, wasapi_mode, error_note = self._open_with_wasapi_fallback(
            device_index=target_dev.index,
            is_wasapi=target_dev.is_wasapi,
            sample_rate=chosen_rate,
            channels=channels,
            buffer_frames=self._buffer_frames,
            prefer_exclusive=prefer_exclusive,
        )

        if stream is None:
            self._wasapi_mode = "Failed"
            self._last_error = error_note
            return self.get_diagnostics()

        self._stream = stream
        self._wasapi_mode = wasapi_mode
        self._last_error = error_note
        self._stream.start()

        try:
            self._reported_latency_ms = round(float(self._stream.latency) * 1000.0, 2)
        except Exception:
            self._reported_latency_ms = 0.0

        return self.get_diagnostics()

    def _open_with_wasapi_fallback(
        self,
        device_index: int,
        is_wasapi: bool,
        sample_rate: int,
        channels: int,
        buffer_frames: int,
        prefer_exclusive: bool,
    ) -> Tuple[Optional[sd.OutputStream], str, str]:
        if is_wasapi and prefer_exclusive:
            try:
                stream = sd.OutputStream(
                    device=device_index,
                    samplerate=sample_rate,
                    channels=channels,
                    dtype="float32",
                    blocksize=buffer_frames,
                    latency="low",
                    extra_settings=sd.WasapiSettings(exclusive=True),
                    callback=self._audio_callback,
                )
                return stream, "WASAPI Exclusive", ""
            except Exception as exc:
                exclusive_err = str(exc)
                # Automatic fallback to WASAPI Shared
                try:
                    stream = sd.OutputStream(
                        device=device_index,
                        samplerate=sample_rate,
                        channels=channels,
                        dtype="float32",
                        blocksize=buffer_frames,
                        latency="low",
                        extra_settings=sd.WasapiSettings(exclusive=False),
                        callback=self._audio_callback,
                    )
                    return (
                        stream,
                        "WASAPI Shared (Fallback)",
                        f"Exclusive unavailable ({exclusive_err}); running WASAPI Shared.",
                    )
                except Exception as shared_exc:
                    return None, "Failed", f"Exclusive failed: {exclusive_err} | Shared failed: {shared_exc}"

        if is_wasapi:
            try:
                stream = sd.OutputStream(
                    device=device_index,
                    samplerate=sample_rate,
                    channels=channels,
                    dtype="float32",
                    blocksize=buffer_frames,
                    latency="low",
                    extra_settings=sd.WasapiSettings(exclusive=False),
                    callback=self._audio_callback,
                )
                return stream, "WASAPI Shared", ""
            except Exception as exc:
                return None, "Failed", str(exc)

        # Non-WASAPI host API (e.g., DirectSound / MME / WDM-KS)
        try:
            stream = sd.OutputStream(
                device=device_index,
                samplerate=sample_rate,
                channels=channels,
                dtype="float32",
                blocksize=buffer_frames,
                latency="low",
                callback=self._audio_callback,
            )
            return stream, f"Standard ({self._host_api})", ""
        except Exception as exc:
            return None, "Failed", str(exc)

    def close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._wasapi_mode = "Inactive"

    def start(self, bpm: float, start_pulse: int = 0) -> None:
        self._cmd_queue.append(("start", (float(bpm), int(start_pulse))))

    def stop(self) -> None:
        self._cmd_queue.append(("stop", None))

    def set_bpm(self, bpm: float) -> None:
        self._cmd_queue.append(("set_bpm", float(bpm)))

    def update_sync(
        self,
        bpm: float,
        midi_pulse_count: int,
        pulse_timestamp: float,
    ) -> None:
        self._cmd_queue.append(("sync", (float(bpm), int(midi_pulse_count), float(pulse_timestamp))))

    def set_time_signature(self, config: TimeSignatureConfig) -> None:
        self._time_sig = config
        self._cmd_queue.append(("time_sig", config))

    def set_sound_profile(self, profile: ClickSoundProfile) -> None:
        self._sound_profile = profile
        # Synthesize outside callback, then swap buffer reference via queue
        click_set: RenderedClickSet = synthesize_click_set(self._sample_rate, profile)
        self._cmd_queue.append(("click_set", click_set))

    def get_transport_snapshot(self) -> TransportSnapshot:
        return self._latest_transport

    def get_diagnostics(self) -> AudioDiagnostics:
        budget_ms = (float(self._buffer_frames) / float(max(1, self._sample_rate))) * 1000.0
        is_active = self._stream is not None and bool(self._stream.active)
        return AudioDiagnostics(
            is_stream_active=is_active,
            device_name=self._device_name,
            host_api=self._host_api,
            wasapi_mode=self._wasapi_mode,
            sample_rate=self._sample_rate,
            buffer_frames=self._buffer_frames,
            channels=self._channels,
            reported_output_latency_ms=self._reported_latency_ms,
            callback_count=self._callback_count,
            output_underflow_count=self._output_underflow_count,
            callback_overrun_count=self._callback_overrun_count,
            last_callback_ms=round(self._last_callback_ms, 3),
            max_callback_ms=round(self._max_callback_ms, 3),
            buffer_budget_ms=round(budget_ms, 2),
            phase_error_pulses=round(self._last_phase_error_pulses, 3),
            last_error=self._last_error,
        )

    def _reset_telemetry(self) -> None:
        self._callback_count = 0
        self._output_underflow_count = 0
        self._callback_overrun_count = 0
        self._last_callback_ms = 0.0
        self._max_callback_ms = 0.0
        self._reported_latency_ms = 0.0
        self._last_phase_error_pulses = 0.0
        self._last_error = ""

    def _audio_callback(
        self,
        outdata: np.ndarray,
        frames: int,
        time_info: Any,
        status: sd.CallbackFlags,
    ) -> None:
        """
        Real-time PortAudio callback:
        - No locks
        - No sleeps
        - No allocations / I/O / logging
        """
        t_start = time.perf_counter()

        if status.output_underflow:
            self._output_underflow_count += 1

        scheduler = self._scheduler
        if scheduler is None:
            outdata.fill(0.0)
            return

        # Drain pending lock-free commands
        while True:
            try:
                cmd, payload = self._cmd_queue.popleft()
            except IndexError:
                break

            if cmd == "sync":
                bpm, pulse_cnt, pulse_ts = payload
                scheduler.update_sync(bpm, pulse_cnt, pulse_ts)
            elif cmd == "start":
                bpm, start_pulse = payload
                scheduler.start(bpm, start_pulse)
            elif cmd == "set_bpm":
                scheduler.set_bpm(payload)
            elif cmd == "stop":
                scheduler.stop()
            elif cmd == "time_sig":
                scheduler.set_time_signature(payload)
            elif cmd == "click_set":
                scheduler.set_click_set(payload)

        scheduler.render_block(outdata, now_time=t_start)
        self._latest_transport = scheduler.get_transport_snapshot()
        self._last_phase_error_pulses = scheduler.last_phase_error_pulses

        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        self._callback_count += 1
        self._last_callback_ms = elapsed_ms
        if elapsed_ms > self._max_callback_ms:
            self._max_callback_ms = elapsed_ms

        budget_ms = (float(frames) / float(max(1, self._sample_rate))) * 1000.0
        if elapsed_ms > budget_ms:
            self._callback_overrun_count += 1
