"""Unit tests for 24-PPQN MIDI clock tracking, Continue, SPP, jitter, and interruptions."""

import random
import pytest
from bandclick.core.clock_tracker import MidiClockTracker, PPQN


@pytest.mark.parametrize("target_bpm", [60.0, 95.0, 128.0, 175.0])
def test_steady_bpm_estimation_across_clock_rates(target_bpm: float):
    tracker = MidiClockTracker(initial_bpm=120.0)
    dt = 60.0 / (PPQN * target_bpm)

    t = 10.0
    tracker.on_midi_start(t)
    for _ in range(48):
        t += dt
        state = tracker.on_midi_clock(t)

    assert state.is_playing is True
    assert abs(state.estimated_bpm - target_bpm) < 0.35
    assert state.midi_pulse_count == 48
    assert state.jitter_ms < 0.01
    assert state.clock_interrupted is False


def test_fast_tempo_step_change():
    tracker = MidiClockTracker(initial_bpm=120.0)
    dt_100 = 60.0 / (PPQN * 100.0)
    dt_150 = 60.0 / (PPQN * 150.0)

    t = 0.0
    tracker.on_midi_start(t)
    for _ in range(24):
        t += dt_100
        tracker.on_midi_clock(t)
    assert abs(tracker.get_state(t).estimated_bpm - 100.0) < 0.5

    # Step jump to 150 BPM
    for _ in range(12):
        t += dt_150
        state = tracker.on_midi_clock(t)

    assert abs(state.estimated_bpm - 150.0) < 2.5

    # Large downward step jump from 150 -> 75 BPM (dt > 1.55 * nominal_dt)
    dt_75 = 60.0 / (PPQN * 75.0)
    for _ in range(12):
        t += dt_75
        state = tracker.on_midi_clock(t)

    assert abs(state.estimated_bpm - 75.0) < 2.5


def test_start_immediate_clock_pulse_zero_handling():
    tracker = MidiClockTracker(initial_bpm=120.0)
    dt = 60.0 / (PPQN * 120.0)  # ~20.83 ms

    tracker.on_midi_start(1.000)
    # Immediate clock 0.5ms after Start (< 35% of pulse) stays at pulse 0
    s0 = tracker.on_midi_clock(1.0005)
    assert s0.midi_pulse_count == 0

    # Next clock ~20.83ms later advances to pulse 1
    s1 = tracker.on_midi_clock(1.0005 + dt)
    assert s1.midi_pulse_count == 1

    s_stop = tracker.on_midi_stop(1.05)
    assert s_stop.is_playing is False
    assert s_stop.stop_count == 1


def test_last_clock_timestamp_tracks_clock_only():
    tracker = MidiClockTracker(initial_bpm=120.0)
    t = 0.0
    tracker.on_midi_start(t)
    t += 60.0 / (PPQN * 120.0)
    state = tracker.on_midi_clock(t)
    assert state.last_clock_timestamp == pytest.approx(t)

    # Time passing without new clock leaves the last clock timestamp untouched.
    state_later = tracker.get_state(t + 5.0)
    assert state_later.last_clock_timestamp == pytest.approx(t)


def test_transport_messages_do_not_update_clock_timestamp():
    tracker = MidiClockTracker(initial_bpm=120.0)
    tracker.on_midi_start(10.0)
    assert tracker.get_state(10.0).last_clock_timestamp == 0.0
    tracker.on_midi_stop(12.0)
    assert tracker.get_state(12.0).last_clock_timestamp == 0.0


def test_midi_continue_and_song_position_pointer():
    tracker = MidiClockTracker(initial_bpm=120.0)
    dt = 60.0 / (PPQN * 120.0)

    # Start and run 24 pulses (1 quarter note)
    t = 0.0
    tracker.on_midi_start(t)
    for _ in range(24):
        t += dt
        tracker.on_midi_clock(t)
    assert tracker.get_state(t).midi_pulse_count == 24

    # Stop preserves pulse position; Continue resumes without resetting to 0
    tracker.on_midi_stop(t + 0.01)
    s_cont = tracker.on_midi_continue(t + 0.05)
    assert s_cont.is_playing is True
    assert s_cont.continue_count == 1
    assert s_cont.midi_pulse_count == 24

    # Cue Song Position Pointer to 16 sixteenth-note beats (= 96 pulses = Bar 2 in 4/4)
    tracker.on_midi_stop(t + 0.1)
    s_spp = tracker.on_song_position(16, t + 0.12)
    assert s_spp.spp_count == 1
    assert s_spp.last_spp_beats == 16
    assert s_spp.midi_pulse_count == 96

    s_cont2 = tracker.on_midi_continue(t + 0.15)
    assert s_cont2.is_playing is True
    assert s_cont2.midi_pulse_count == 96
    s_next = tracker.on_midi_clock(t + 0.15 + dt)
    assert s_next.midi_pulse_count == 97


def test_missing_pulse_and_clock_interruption_recovery():
    tracker = MidiClockTracker(initial_bpm=120.0)
    dt = 60.0 / (PPQN * 120.0)

    t = 0.0
    tracker.on_midi_start(t)
    for _ in range(24):
        t += dt
        tracker.on_midi_clock(t)
    assert abs(tracker.get_state(t).estimated_bpm - 120.0) < 0.2

    # Drop 2 consecutive clock pulses (3 * dt gap), then resume 120 BPM
    t += 3.0 * dt
    s_drop = tracker.on_midi_clock(t)
    # Single missing-pulse gap must not pull estimated BPM down wildly
    assert abs(s_drop.estimated_bpm - 120.0) < 1.0

    for _ in range(6):
        t += dt
        s_rec = tracker.on_midi_clock(t)
    assert abs(s_rec.estimated_bpm - 120.0) < 0.5

    # Prolonged interruption (> 0.6s) flags clock_interrupted=True, then recovers when clock resumes
    assert tracker.get_state(t + 0.8).clock_interrupted is True
    t += 0.85
    s_resumed = tracker.on_midi_clock(t)
    assert s_resumed.clock_interrupted is False
    for _ in range(6):
        t += dt
        s_resumed = tracker.on_midi_clock(t)
    assert abs(s_resumed.estimated_bpm - 120.0) < 1.5


def test_irregular_jittery_midi_clock_smoothing():
    rng = random.Random(42)
    tracker = MidiClockTracker(initial_bpm=120.0)
    nominal_dt = 60.0 / (PPQN * 120.0)

    t = 0.0
    tracker.on_midi_start(t)
    # Send 96 pulses with +-2.5 ms timing jitter on timestamps
    for idx in range(1, 97):
        ideal_t = idx * nominal_dt
        jittered_t = ideal_t + rng.uniform(-0.0025, 0.0025)
        state = tracker.on_midi_clock(jittered_t)

    assert abs(state.estimated_bpm - 120.0) < 1.5
    assert state.jitter_ms > 0.2
