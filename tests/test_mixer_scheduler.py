"""Offline sample-accurate audio scheduling verification tests."""

import numpy as np
from bandclick.audio.click_synth import ClickSoundProfile, synthesize_click_set
from bandclick.audio.mixer_scheduler import MixerScheduler
from bandclick.core.meters import SubdivisionMode, TimeSignatureConfig


def _find_onset_samples(signal: np.ndarray, threshold: float = 0.08, min_gap: int = 2000) -> list[int]:
    """Detect sample indices where click waveforms start."""
    mono = np.abs(signal[:, 0])
    onsets: list[int] = []
    i = 0
    n = len(mono)
    while i < n:
        if mono[i] >= threshold:
            onsets.append(i)
            i += min_gap
        else:
            i += 1
    return onsets


def test_sample_accurate_4_4_timing_at_120_bpm():
    sample_rate = 48000
    cfg = TimeSignatureConfig(
        numerator=4,
        denominator=4,
        grouping=(1, 1, 1, 1),
        group_accents=(True, False, False, False),
        subdivision=SubdivisionMode.NONE,
    )
    clicks = synthesize_click_set(sample_rate, ClickSoundProfile())
    scheduler = MixerScheduler(sample_rate, clicks, cfg)
    scheduler.start(bpm=120.0, start_pulse=0)

    # Render 2.0 seconds (96,000 samples) in 256-sample blocks
    total_frames = 96000
    block_size = 256
    rendered = np.zeros((total_frames, 2), dtype=np.float32)
    block = np.zeros((block_size, 2), dtype=np.float32)

    for pos in range(0, total_frames, block_size):
        chunk = min(block_size, total_frames - pos)
        sub_buf = block[:chunk]
        scheduler.render_block(sub_buf)
        rendered[pos : pos + chunk] = sub_buf

    # At 120 BPM & 48kHz, each beat is exactly 24,000 samples apart
    onsets = _find_onset_samples(rendered)
    assert len(onsets) == 4
    # Allow <= 30 samples (~0.6ms) for attack envelope to cross threshold
    for idx, expected in enumerate([0, 24000, 48000, 72000]):
        assert abs(onsets[idx] - expected) <= 30


def test_sample_accurate_7_8_2_2_3_grouping():
    sample_rate = 48000
    cfg = TimeSignatureConfig(
        numerator=7,
        denominator=8,
        grouping=(2, 2, 3),
        group_accents=(True, False, False),
        subdivision=SubdivisionMode.NONE,
    )
    clicks = synthesize_click_set(sample_rate, ClickSoundProfile())
    scheduler = MixerScheduler(sample_rate, clicks, cfg)
    scheduler.start(bpm=120.0, start_pulse=0)

    # At 120 BPM: 1 quarter = 24,000 samples, 1 eighth = 12,000 samples
    # 7/8 (2+2+3) main beats at 0, 24,000, 48,000, and Bar 2 beat 1 at 84,000
    total_frames = 96000
    rendered = np.zeros((total_frames, 2), dtype=np.float32)
    block = np.zeros((256, 2), dtype=np.float32)

    for pos in range(0, total_frames, 256):
        chunk = min(256, total_frames - pos)
        scheduler.render_block(block[:chunk])
        rendered[pos : pos + chunk] = block[:chunk]

    onsets = _find_onset_samples(rendered)
    assert len(onsets) == 4
    for idx, expected in enumerate([0, 24000, 48000, 84000]):
        assert abs(onsets[idx] - expected) <= 30


def test_stop_halts_future_clicks_cleanly():
    sample_rate = 48000
    cfg = TimeSignatureConfig(4, 4, (1, 1, 1, 1), (True, False, False, False))
    clicks = synthesize_click_set(sample_rate, ClickSoundProfile())
    scheduler = MixerScheduler(sample_rate, clicks, cfg)
    scheduler.start(bpm=120.0, start_pulse=0)

    block = np.zeros((256, 2), dtype=np.float32)
    scheduler.render_block(block)  # triggers beat 1
    scheduler.stop()

    # After 4000 samples (~83 ms), tail should be completely silent
    for _ in range(20):
        scheduler.render_block(block)
    assert np.max(np.abs(block)) == 0.0


def test_pll_corrects_phase_drift():
    sample_rate = 48000
    cfg = TimeSignatureConfig(4, 4, (1, 1, 1, 1), (True, False, False, False))
    clicks = synthesize_click_set(sample_rate, ClickSoundProfile())
    scheduler = MixerScheduler(sample_rate, clicks, cfg)
    scheduler.start(bpm=120.0, start_pulse=0)

    # Simulate external MIDI pulse running slightly ahead by 0.5 pulses at t=0.5s
    block = np.zeros((256, 2), dtype=np.float32)
    scheduler.update_sync(bpm=120.0, midi_pulse_count=1, pulse_timestamp=0.0)
    scheduler.render_block(block, now_time=0.0)
    assert abs(scheduler.last_phase_error_pulses) > 0.5

    # Repeated blocks smoothly pull phase error down
    for step in range(1, 95):
        t = step * (256 / sample_rate)
        scheduler.render_block(block, now_time=t)

    assert abs(scheduler.last_phase_error_pulses) < 0.35


def test_set_bpm_preserves_transport_position():
    sample_rate = 48000
    cfg = TimeSignatureConfig(4, 4, (1, 1, 1, 1), (True, False, False, False))
    clicks = synthesize_click_set(sample_rate, ClickSoundProfile())
    scheduler = MixerScheduler(sample_rate, clicks, cfg)
    scheduler.start(bpm=120.0, start_pulse=0)

    block = np.zeros((256, 2), dtype=np.float32)
    # Advance past four beats (4 s at 120 BPM) so the transport is in bar 2
    for _ in range(5 * 24000 // 256):
        scheduler.render_block(block)
    before = scheduler.get_transport_snapshot()
    assert before.bar_number == 2
    assert before.total_pulses > 0

    # Tempo change while playing must not reset to bar 1 / pulse 0
    scheduler.set_bpm(60.0)
    for _ in range(24000 // 256):
        scheduler.render_block(block)
    after = scheduler.get_transport_snapshot()
    assert after.bar_number == before.bar_number
    assert after.total_pulses > before.total_pulses
    assert after.bpm == 60.0


def test_peak_level_metering_reports_real_output():
    sample_rate = 48000
    cfg = TimeSignatureConfig(4, 4, (1, 1, 1, 1), (True, False, False, False))
    clicks = synthesize_click_set(sample_rate, ClickSoundProfile(master_gain=0.9))
    scheduler = MixerScheduler(sample_rate, clicks, cfg)

    block = np.zeros((256, 2), dtype=np.float32)
    scheduler.render_block(block)
    snap_idle = scheduler.get_transport_snapshot()
    assert snap_idle.peak_left == 0.0
    assert snap_idle.peak_right == 0.0

    scheduler.start(bpm=120.0, start_pulse=0)
    scheduler.render_block(block)  # Beat 1 (Accent) triggers on frame 0
    snap_active = scheduler.get_transport_snapshot()
    assert snap_active.peak_left > 0.2
    assert snap_active.peak_right > 0.2
    assert snap_active.accent_peak > 0.2
