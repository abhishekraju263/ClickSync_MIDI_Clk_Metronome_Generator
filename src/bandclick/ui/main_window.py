"""
Click Sync Main Window (PySide6 — flat low-CPU DAW shell).

Persistent transport + beat ruler over three tabs:
  - CONSOLE: Meter & Grouping, MIDI/WASAPI I/O, and a 4-channel FL-style mixer
  - DIAGNOSTICS: simulated 24-PPQN clock, PLL phase bar, and throttled telemetry
  - MANUAL: transport, tempo, levels, subdivision, and click sound
"""

from __future__ import annotations

import math
import time

from pathlib import Path
from typing import List, Optional, Tuple
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from bandclick.audio.click_synth import (
    CLICK_NOTE_NAMES,
    ClickSoundPreset,
    ClickSoundProfile,
    note_to_freq,
)
from bandclick.audio.device_discovery import AudioDeviceInfo, list_output_devices
from bandclick.audio.sounddevice_engine import SoundDeviceEngine
from bandclick.core.coordinator import SyncCoordinator
from bandclick.core.countin import countin_lead_in_seconds
from bandclick.core.diagnostics import MidiDiagnostics
from bandclick.core.meters import (
    COMMON_TIME_SIGNATURES,
    SubdivisionMode,
    TimeSignatureConfig,
    default_accents_for,
    default_grouping_for,
    parse_grouping_string,
)
from bandclick.core.tap import estimate_tap_bpm
from bandclick.midi.rtmidi_source import RtMidiSource
from bandclick.midi.simulator_source import TimingTestSimulator
from bandclick.ui.widgets.daw_controls import (
    BG,
    BLUE,
    BORDER,
    BORDER_LIGHT,
    CYAN,
    GREEN,
    ORANGE,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    TEXT_DIM,
    WELL,
    DawFader,
    RotaryKnob,
    StereoLevelMeter,
)
from bandclick.ui.widgets.stepped import MidiClockActivityIndicator, PhaseBar, SteppedBar


def _format_peak_db(amp: float) -> str:
        if amp <= 1e-6:
            return "-inf"
        return f"{20.0 * math.log10(amp):+.1f} dB"


def _format_pan(val: float) -> str:
    if abs(val) < 0.04:
        return "C"
    pct = int(round(abs(val) * 50))
    return f"L{pct}" if val < 0 else f"R{pct}"


class MainWindow(QMainWindow):
    """Modern sleek full-screen DAW window for live click monitoring and control."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Click Sync — Live MIDI Click Track")
        self.setWindowIcon(QIcon(str(Path(__file__).resolve().parent.parent.parent.parent / "ClickSync.ico")))
        self.setMinimumSize(1140, 820)
        self.setFocusPolicy(Qt.StrongFocus)

        self._engine = SoundDeviceEngine()
        self._coordinator = SyncCoordinator(self._engine, initial_bpm=120.0)
        self._rtmidi_source = RtMidiSource()
        self._simulator = TimingTestSimulator(initial_bpm=120.0)

        self._audio_devices: List[AudioDeviceInfo] = []
        self._midi_ports: List[str] = []
        self._last_midi_port_snapshot: Tuple[str, ...] = ()
        self._accent_buttons: List[QPushButton] = []
        self._beat_pads: List[QLabel] = []
        self._current_grouping = (1, 1, 1, 1)
        self._metronome_playing = False
        self._metro_beat_index = 0
        self._tap_timestamps: list[float] = []
        self._metro_countin_presses = 0
        self._metro_countin_grouping = (1, 1, 1, 1)
        self._metro_countin_pending = False
        self._metro_countin_last_tap = 0.0
        self._metro_countin_lead_timer: Optional[QTimer] = None
        self._is_initializing = True
        self._build_ui()
        self._apply_modern_theme()
        self._sync_preset_buttons("4/4")
        self._sync_metronome_preset_buttons("4/4")
        self._refresh_audio_devices()
        self._refresh_midi_ports()
        self._open_selected_audio_device()

        self._is_initializing = False
        self._apply_meter_config()
        self._apply_sound_profile()

        # 10 Hz UI telemetry & level meter polling timer (throttled; audio callback untouched)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(100)
        self._poll_timer.timeout.connect(self._poll_telemetry)
        self._poll_timer.start()

        self._last_diag_table_update = 0.0
        self._last_midi_port_poll = 0.0

        # Install global event filter so Spacebar tap tempo is captured regardless
        # of which child widget currently has focus.
        QApplication.instance().installEventFilter(self)

    # ------------------------------------------------------------------
    # UI Construction (No QScrollArea; Fixed Single-Window Tabbed Layout)
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(14, 12, 14, 12)
        root_layout.setSpacing(8)

        # 1. Persistent top Ableton transport bar
        root_layout.addWidget(self._build_transport_bar())

        # 3. Tabbed workspace (CONSOLE | DIAGNOSTICS | MANUAL)
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_live_console_tab(), "CONSOLE")
        self._tabs.addTab(self._build_testing_tab(), "DIAGNOSTICS")
        self._tabs.addTab(self._build_metronome_tab(), "MANUAL")
        root_layout.addWidget(self._tabs, stretch=1)

        self.setCentralWidget(root)

    def _build_live_console_tab(self) -> QWidget:
        tab = QWidget()
        layout = QHBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(14)

        # Left column: Compact Meter/Grouping + MIDI/Audio I/O
        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        left_col.addWidget(self._build_meter_device())
        left_col.addWidget(self._build_io_device(), stretch=1)

        # Right/Center area: 4-Channel Click Mixer Console
        layout.addLayout(left_col, stretch=4)
        layout.addWidget(self._build_mixer_rack(), stretch=6)
        return tab

    def _build_testing_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        header = QFrame()
        header.setObjectName("ChannelStrip")
        hl = QVBoxLayout(header)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(6)
        title = QLabel("DIAGNOSTICS — SIMULATED 24-PPQN MIDI CLOCK + PLL PHASE")
        title.setStyleSheet(f"color: {ORANGE}; font-weight: bold; font-size: 10pt; letter-spacing: 1px;")
        subtitle = QLabel(
            "Simulated standard 24-PPQN MIDI clock (0xF8/0xFA/0xFB/0xFC/0xF2) drives ClockTracker and the audio engine. "
            "Phase error is shown as a stepped −2…+2 pulse ruler; telemetry refreshes at 10 Hz."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(f"color: {TEXT_DIM}; font-size: 9pt;")
        hl.addWidget(title)
        hl.addWidget(subtitle)
        layout.addWidget(header)

        phase_row = QHBoxLayout()
        phase_row.setSpacing(10)
        phase_cap = QLabel("PLL PHASE (−2…+2)")
        phase_cap.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        self._phase_bar = PhaseBar()
        self._phase_value_label = QLabel("+0.000")
        self._phase_value_label.setFont(QFont("Consolas", 9, QFont.Bold))
        self._phase_value_label.setStyleSheet(f"color: {GREEN};")
        phase_row.addWidget(phase_cap)
        phase_row.addWidget(self._phase_bar, stretch=1)
        phase_row.addWidget(self._phase_value_label)
        layout.addLayout(phase_row)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_timing_test_device(), stretch=5)
        body.addWidget(self._build_diagnostics_device(), stretch=6)
        layout.addLayout(body, stretch=1)
        return tab

    def _build_transport_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TransportBar")
        bar.setFixedHeight(140)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignVCenter)

        # Brand + Live MIDI Clock Indicator + Sync status
        brand_col = QVBoxLayout()
        brand_col.setSpacing(8)
        brand_col.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        brand_top_row = QHBoxLayout()
        brand_top_row.setSpacing(8)
        brand_top_row.setContentsMargins(0, 0, 0, 0)
        brand_top_row.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        logo = QLabel()
        logo.setAlignment(Qt.AlignCenter)
        # Square logo thumbnail, flush left, crisp aspect-ratio (contain, no stretch).
        # Height matches the Play + TAP TEMPO button stack (2 x 38 + 4 spacing = 80).
        logo.setFixedSize(80, 80)
        _logo_path = Path(__file__).resolve().parent.parent.parent.parent / "ClickSync.png"
        if _logo_path.exists():
            logo.setPixmap(
                QPixmap(str(_logo_path)).scaled(
                    80, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
        else:
            logo.setText("CLICK SYNC")
            logo.setFont(QFont("Segoe UI", 13, QFont.Bold))
            logo.setStyleSheet(f"color: {ORANGE}; letter-spacing: 2px;")
        brand_top_row.addWidget(logo)

        self._midi_clock_indicator = MidiClockActivityIndicator()
        brand_top_row.addWidget(self._midi_clock_indicator)
        brand_col.addLayout(brand_top_row)

        self._status_badge = QLabel("STOPPED")
        self._status_badge.setAlignment(Qt.AlignCenter)
        self._status_badge.setFixedWidth(150)
        self._status_badge.setFixedHeight(22)
        brand_col.addWidget(self._status_badge)
        layout.addLayout(brand_col)

        # Persistent Play/Stop + Tap Tempo
        transport_col = QVBoxLayout()
        transport_col.setSpacing(4)
        transport_col.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._transport_play_btn = QPushButton("▶ Play")
        self._transport_play_btn.setObjectName("TransportPlay")
        self._transport_play_btn.setFixedHeight(38)
        self._transport_play_btn.clicked.connect(self._on_transport_play_stop)
        self._tap_tempo_btn = QPushButton("TAP TEMPO")
        self._tap_tempo_btn.setFixedHeight(38)
        self._tap_tempo_btn.clicked.connect(self._handle_top_tap_tempo)
        transport_col.addWidget(self._transport_play_btn)
        transport_col.addWidget(self._tap_tempo_btn)
        self._tap_hint = QLabel("TAP TEMPO / COUNT-IN")
        layout.addLayout(transport_col)

        # Modern recessed LCD display well
        lcd = QFrame()
        lcd.setObjectName("LcdWell")
        lcd_layout = QHBoxLayout(lcd)
        lcd_layout.setContentsMargins(14, 6, 14, 6)
        lcd_layout.setSpacing(20)
        lcd_layout.setAlignment(Qt.AlignVCenter)

        bpm_box = QVBoxLayout()
        bpm_box.setSpacing(0)
        bpm_cap = QLabel("TEMPO")
        bpm_cap.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        self._bpm_label = QLabel("120.00")
        self._bpm_label.setFont(QFont("Consolas", 20, QFont.Bold))
        self._bpm_label.setStyleSheet(f"color: {ORANGE};")
        bpm_box.addWidget(bpm_cap)
        bpm_box.addWidget(self._bpm_label)

        pos_box = QVBoxLayout()
        pos_box.setSpacing(0)
        pos_cap = QLabel("BAR . BEAT")
        pos_cap.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        self._bar_beat_label = QLabel("001 . 01")
        self._bar_beat_label.setFont(QFont("Consolas", 18, QFont.Bold))
        self._bar_beat_label.setStyleSheet(f"color: {TEXT};")
        pos_box.addWidget(pos_cap)
        pos_box.addWidget(self._bar_beat_label)

        meter_box = QVBoxLayout()
        meter_box.setSpacing(0)
        meter_cap = QLabel("METER / GROUP")
        meter_cap.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        self._meter_lcd_label = QLabel("4/4 (1+1+1+1)")
        self._meter_lcd_label.setFont(QFont("Consolas", 12, QFont.Bold))
        self._meter_lcd_label.setStyleSheet(f"color: {CYAN};")
        meter_box.addWidget(meter_cap)
        meter_box.addWidget(self._meter_lcd_label)

        lcd_layout.addLayout(bpm_box)
        lcd_layout.addLayout(pos_box)
        lcd_layout.addLayout(meter_box)
        layout.addWidget(lcd)

        # Beat Group Pads
        pads_frame = QFrame()
        pads_frame.setObjectName("LcdWell")
        self._beat_pads_layout = QHBoxLayout(pads_frame)
        self._beat_pads_layout.setContentsMargins(10, 8, 10, 8)
        self._beat_pads_layout.setSpacing(8)
        self._rebuild_beat_pads((1, 1, 1, 1))
        layout.addWidget(pads_frame, stretch=1)

        # MIDI sync status
        midi_col = QVBoxLayout()
        midi_col.setSpacing(2)
        midi_col.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        midi_hdr = QLabel("MIDI SYNC")
        midi_hdr.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        midi_hdr.setAlignment(Qt.AlignRight)
        self._midi_sync_label = QLabel("DISCONNECTED")
        self._midi_sync_label.setFont(QFont("Consolas", 9, QFont.Bold))
        self._midi_sync_label.setStyleSheet(f"color: {TEXT_DIM};")
        self._midi_sync_label.setAlignment(Qt.AlignRight)
        midi_col.addWidget(midi_hdr)
        midi_col.addWidget(self._midi_sync_label)
        layout.addLayout(midi_col)

        # Quick CPU / Underrun indicator
        cpu_col = QVBoxLayout()
        cpu_col.setSpacing(2)
        cpu_col.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cpu_hdr = QLabel("AUDIO CPU")
        cpu_hdr.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        cpu_hdr.setAlignment(Qt.AlignRight)
        self._top_cpu_label = QLabel("0.0% | 0 XR")
        self._top_cpu_label.setFont(QFont("Consolas", 9, QFont.Bold))
        self._top_cpu_label.setStyleSheet(f"color: {GREEN};")
        self._top_cpu_label.setAlignment(Qt.AlignRight)
        self._top_cpu_label.setMinimumWidth(92)
        cpu_col.addWidget(cpu_hdr)
        cpu_col.addWidget(self._top_cpu_label)
        layout.addLayout(cpu_col)

        return bar

    def _build_meter_device(self) -> QGroupBox:
        """Modern time signature, beat grouping, subdivision, and accent toggles."""
        box = QGroupBox("TIME SIGNATURE && BEAT GROUPING")
        grid = QGridLayout(box)
        grid.setContentsMargins(12, 16, 12, 10)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        # Row 0: Preset + Num / Den on a single compact row
        grid.addWidget(QLabel("Preset:"), 0, 0)
        self._meter_preset_combo = QComboBox()
        for label, *_ in COMMON_TIME_SIGNATURES:
            self._meter_preset_combo.addItem(label)
        self._meter_preset_combo.currentIndexChanged.connect(self._on_meter_preset_selected)
        grid.addWidget(self._meter_preset_combo, 0, 1)

        num_den_row = QHBoxLayout()
        num_den_row.setSpacing(6)
        self._num_spin = QSpinBox()
        self._num_spin.setRange(1, 32)
        self._num_spin.setValue(4)
        self._num_spin.setAlignment(Qt.AlignCenter)
        self._num_spin.setFixedWidth(66)
        self._num_spin.setMinimumHeight(30)
        self._num_spin.valueChanged.connect(self._on_manual_num_denom_changed)
        slash_lbl = QLabel("/")
        slash_lbl.setAlignment(Qt.AlignCenter)
        self._denom_combo = QComboBox()
        self._denom_combo.setFixedWidth(62)
        self._denom_combo.setMinimumHeight(30)
        for d in (1, 2, 4, 8, 16):
            self._denom_combo.addItem(str(d), d)
        self._denom_combo.setCurrentText("4")
        self._denom_combo.currentIndexChanged.connect(self._on_manual_num_denom_changed)
        num_den_row.addWidget(self._num_spin)
        num_den_row.addWidget(slash_lbl)
        num_den_row.addWidget(self._denom_combo)
        grid.addLayout(num_den_row, 0, 2, 1, 2)

        # Row 1: Grouping + Subdivision compactly paired
        grid.addWidget(QLabel("Group:"), 1, 0)
        self._grouping_edit = QLineEdit("1+1+1+1")
        self._grouping_edit.setToolTip("Custom beat grouping, e.g. 2+2+3 or 3+2+2 for 7/8")
        self._grouping_edit.textChanged.connect(self._on_grouping_text_changed)
        grid.addWidget(self._grouping_edit, 1, 1)

        grid.addWidget(QLabel("Subdiv:"), 1, 2)
        self._subdiv_combo = QComboBox()
        self._subdiv_combo.addItem("None", SubdivisionMode.NONE)
        self._subdiv_combo.addItem("8th", SubdivisionMode.EIGHTH)
        self._subdiv_combo.addItem("Triplet", SubdivisionMode.TRIPLET)
        self._subdiv_combo.addItem("16th", SubdivisionMode.SIXTEENTH)
        self._subdiv_combo.currentIndexChanged.connect(self._apply_meter_config)
        grid.addWidget(self._subdiv_combo, 1, 3)

        # Row 2: Accents inline
        grid.addWidget(QLabel("Accents:"), 2, 0)
        self._accents_layout = QHBoxLayout()
        self._accents_layout.setSpacing(6)
        grid.addLayout(self._accents_layout, 2, 1, 1, 3)
        self._rebuild_accent_buttons((1, 1, 1, 1))

        # Row 3: Validation message (collapses to zero height when empty)
        self._grouping_error_label = QLabel("")
        self._grouping_error_label.setStyleSheet(f"color: {RED}; font-size: 8pt;")
        self._grouping_error_label.setMaximumHeight(0)
        self._grouping_error_label.setVisible(False)
        grid.addWidget(self._grouping_error_label, 3, 0, 1, 4)

        # Row 4: Quick preset buttons
        grid.addWidget(QLabel("Presets:"), 4, 0)
        preset_btn_row = QHBoxLayout()
        preset_btn_row.setSpacing(6)
        self._preset_buttons = {}
        # Keep only one variant per time signature with the requested default grouping:
        # 6/8→3+3, 5/8→3+2, 7/8→3+2+2 (plus 3/4 and 4/4).
        kept_presets = {
            "3/4": "3/4",
            "4/4": "4/4",
            "6/8 (3+3)": "6/8",
            "5/8 (3+2)": "5/8",
            "7/8 (3+2+2)": "7/8",
        }
        for label, num, denom, grouping in COMMON_TIME_SIGNATURES:
            short = kept_presets.get(label)
            if short is None:
                continue
            btn = QPushButton(short)
            btn.setCheckable(True)
            btn.setObjectName("TimeSigPreset")
            btn.setMinimumWidth(88)
            btn.setMinimumHeight(34)
            btn.setProperty("full_label", label)
            btn.clicked.connect(lambda checked, l=label: self._on_time_sig_preset_clicked(l))
            preset_btn_row.addWidget(btn)
            self._preset_buttons[label] = btn
        preset_btn_row.addStretch(1)
        grid.addLayout(preset_btn_row, 4, 1, 1, 3)

        return box

    def _build_io_device(self) -> QGroupBox:
        box = QGroupBox("MIDI && WASAPI AUDIO I/O")
        grid = QGridLayout(box)
        grid.setContentsMargins(12, 16, 12, 10)
        grid.setSpacing(10)

        grid.addWidget(QLabel("MIDI In:"), 0, 0)
        self._midi_port_combo = QComboBox()
        self._midi_port_combo.setMinimumHeight(30)
        grid.addWidget(self._midi_port_combo, 0, 1, 1, 2)

        midi_btn_row = QHBoxLayout()
        midi_btn_row.setSpacing(8)
        self._midi_refresh_btn = QPushButton("Scan")
        self._midi_connect_btn = QPushButton("Connect")
        self._midi_disconnect_btn = QPushButton("Disconnect")
        for _b in (self._midi_refresh_btn, self._midi_connect_btn, self._midi_disconnect_btn):
            _b.setMinimumHeight(30)
        self._midi_refresh_btn.clicked.connect(self._refresh_midi_ports)
        self._midi_connect_btn.clicked.connect(self._connect_live_midi)
        self._midi_disconnect_btn.clicked.connect(self._disconnect_midi)
        midi_btn_row.addWidget(self._midi_refresh_btn)
        midi_btn_row.addWidget(self._midi_connect_btn)
        midi_btn_row.addWidget(self._midi_disconnect_btn)
        grid.addLayout(midi_btn_row, 1, 0, 1, 3)

        self._midi_status_label = QLabel("MIDI: Disconnected")
        self._midi_status_label.setStyleSheet(f"color: {TEXT_DIM}; font-size: 9pt;")
        grid.addWidget(self._midi_status_label, 2, 0, 1, 3)

        grid.addWidget(QLabel("Audio Out:"), 3, 0)
        self._audio_device_combo = QComboBox()
        self._audio_device_combo.setMinimumHeight(30)
        grid.addWidget(self._audio_device_combo, 3, 1)
        self._audio_refresh_btn = QPushButton("Scan")
        self._audio_refresh_btn.setMinimumHeight(30)
        self._audio_refresh_btn.clicked.connect(self._refresh_audio_devices)
        grid.addWidget(self._audio_refresh_btn, 3, 2)

        grid.addWidget(QLabel("Buffer:"), 4, 0)
        self._buffer_combo = QComboBox()
        for b in (64, 128, 256, 512, 1024):
            self._buffer_combo.addItem(f"{b} samples", b)
        self._buffer_combo.setCurrentText("512 samples")
        self._buffer_combo.setMinimumHeight(30)
        grid.addWidget(self._buffer_combo, 4, 1)

        self._audio_apply_btn = QPushButton("Apply Audio")
        self._audio_apply_btn.setMinimumHeight(30)
        self._audio_apply_btn.clicked.connect(self._open_selected_audio_device)
        grid.addWidget(self._audio_apply_btn, 4, 2)

        self._exclusive_check = QCheckBox("Prefer WASAPI Exclusive (Shared fallback)")
        self._exclusive_check.setChecked(True)
        grid.addWidget(self._exclusive_check, 5, 0, 1, 3)

        self._audio_mode_label = QLabel("Mode: Inactive")
        self._audio_mode_label.setStyleSheet(f"color: {CYAN}; font-size: 9pt;")
        grid.addWidget(self._audio_mode_label, 6, 0, 1, 3)

        grid.setRowStretch(7, 1)
        return box

    def _build_mixer_rack(self) -> QGroupBox:
        box = QGroupBox("CLICK SYNTHESIZER && MIXER CONSOLE")
        outer = QVBoxLayout(box)
        outer.setContentsMargins(12, 16, 12, 10)
        outer.setSpacing(10)

        # Top Sound Engine Strip (Preset selector)
        engine_bar = QFrame()
        engine_bar.setObjectName("ChannelStrip")
        eb_layout = QHBoxLayout(engine_bar)
        eb_layout.setContentsMargins(12, 8, 12, 8)
        eb_layout.addWidget(QLabel("Click Sound Engine:"))
        self._sound_preset_combo = QComboBox()
        for preset in ClickSoundPreset:
            self._sound_preset_combo.addItem(preset.value, preset)
        self._sound_preset_combo.currentIndexChanged.connect(self._apply_sound_profile)
        eb_layout.addWidget(self._sound_preset_combo, stretch=1)
        outer.addWidget(engine_bar)

        # 4 Vertical DAW Channel Strips: ACCENT | MAIN | SUBDIV | MASTER
        strips_row = QHBoxLayout()
        strips_row.setSpacing(12)

        self._accent_note_combo = self._make_note_combo("G5")
        self._accent_pan_knob = RotaryKnob(
            label="ACCENT PAN",
            minimum=-1.0,
            maximum=1.0,
            default=0.0,
            bipolar=True,
            accent_color=ORANGE,
            formatter=_format_pan,
        )
        self._accent_fader = DawFader(
            minimum=0.0,
            maximum=1.25,
            default=1.0,
            accent_color=ORANGE,
        )
        self._accent_meter = StereoLevelMeter(stereo=False, segments=18)
        strips_row.addWidget(
            self._build_channel_strip(
                title="ACCENT",
                badge_color=ORANGE,
                note_combo=self._accent_note_combo,
                knob=self._accent_pan_knob,
                fader=self._accent_fader,
                meter=self._accent_meter,
            )
        )

        self._main_note_combo = self._make_note_combo("C5")
        self._main_pan_knob = RotaryKnob(
            label="MAIN PAN",
            minimum=-1.0,
            maximum=1.0,
            default=0.0,
            bipolar=True,
            accent_color=CYAN,
            formatter=_format_pan,
        )
        self._main_fader = DawFader(
            minimum=0.0,
            maximum=1.0,
            default=0.72,
            accent_color=CYAN,
        )
        self._main_meter = StereoLevelMeter(stereo=False, segments=18)
        strips_row.addWidget(
            self._build_channel_strip(
                title="MAIN BEAT",
                badge_color=CYAN,
                note_combo=self._main_note_combo,
                knob=self._main_pan_knob,
                fader=self._main_fader,
                meter=self._main_meter,
            )
        )

        self._sub_note_combo = self._make_note_combo("G4")
        self._sub_pan_knob = RotaryKnob(
            label="SUBDIV PAN",
            minimum=-1.0,
            maximum=1.0,
            default=0.0,
            bipolar=True,
            accent_color=BLUE,
            formatter=_format_pan,
        )
        self._sub_fader = DawFader(
            minimum=0.0,
            maximum=1.0,
            default=0.40,
            accent_color=BLUE,
        )
        self._sub_meter = StereoLevelMeter(stereo=False, segments=18)
        strips_row.addWidget(
            self._build_channel_strip(
                title="SUBDIV",
                badge_color=BLUE,
                note_combo=self._sub_note_combo,
                knob=self._sub_pan_knob,
                fader=self._sub_fader,
                meter=self._sub_meter,
            )
        )

        self._decay_knob = RotaryKnob(
            label="MASTER DECAY",
            minimum=0.35,
            maximum=2.2,
            default=1.0,
            bipolar=False,
            accent_color=GREEN,
            formatter=lambda v: f"{v:.2f}x",
        )
        self._master_fader = DawFader(
            minimum=0.0,
            maximum=1.0,
            default=0.85,
            accent_color=GREEN,
        )
        self._master_meter = StereoLevelMeter(stereo=True, segments=20)
        strips_row.addWidget(
            self._build_channel_strip(
                title="MASTER L/R",
                badge_color=GREEN,
                note_combo=None,
                knob=self._decay_knob,
                fader=self._master_fader,
                meter=self._master_meter,
            )
        )

        for ctrl in (
            self._accent_pan_knob,
            self._main_pan_knob,
            self._sub_pan_knob,
            self._decay_knob,
            self._accent_fader,
            self._main_fader,
            self._sub_fader,
            self._master_fader,
        ):
            ctrl.valueChanged.connect(self._apply_sound_profile)

        outer.addLayout(strips_row, stretch=1)
        return box

    def _build_channel_strip(
        self,
        title: str,
        badge_color: str,
        note_combo: Optional[QComboBox],
        knob: RotaryKnob,
        fader: DawFader,
        meter: StereoLevelMeter,
    ) -> QFrame:
        strip = QFrame()
        strip.setObjectName("ChannelStrip")
        col = QVBoxLayout(strip)
        col.setContentsMargins(10, 10, 10, 10)
        col.setSpacing(6)
        col.setAlignment(Qt.AlignHCenter)

        hdr = QLabel(title)
        hdr.setAlignment(Qt.AlignCenter)
        hdr.setFixedHeight(24)
        hdr.setStyleSheet(
            f"background-color: {badge_color}; color: #0A0A0A; "
            f"font-weight: bold; font-size: 9pt; border-radius: 4px; letter-spacing: 0.5px;"
        )
        col.addWidget(hdr)

        if note_combo is not None:
            note_lbl = QLabel("NOTE")
            note_lbl.setAlignment(Qt.AlignCenter)
            note_lbl.setStyleSheet(f"color: {TEXT_DIM}; font-size: 7.5pt; letter-spacing: 1px;")
            col.addWidget(note_lbl)
            note_combo.setFixedHeight(28)
            col.addWidget(note_combo)
        else:
            route_lbl = QLabel("ROUTING")
            route_lbl.setAlignment(Qt.AlignCenter)
            route_lbl.setStyleSheet(f"color: {TEXT_DIM}; font-size: 7.5pt; letter-spacing: 1px;")
            col.addWidget(route_lbl)
            out_lbl = QLabel("OUT 1/2")
            out_lbl.setMinimumWidth(184)
            out_lbl.setAlignment(Qt.AlignCenter)
            out_lbl.setFixedHeight(28)
            out_lbl.setStyleSheet(
                f"color: {GREEN}; background-color: {WELL}; "
                f"border: 1px solid #111111; border-radius: 4px; font-family: Consolas; font-size: 9pt;"
            )
            col.addWidget(out_lbl)

        # Knob label above the dial.
        knob_lbl = QLabel(knob._label)
        knob_lbl.setAlignment(Qt.AlignCenter)
        knob_lbl.setContentsMargins(8, 6, 8, 6)
        knob_lbl.setStyleSheet(f"color: {TEXT_DIM}; font-size: 7pt;")
        col.addWidget(knob_lbl, 0, Qt.AlignHCenter)

        col.addWidget(knob, 0, Qt.AlignHCenter)

        # Knob value readout below the dial.
        knob_val_lbl = QLabel(knob._formatter(knob.value()))
        knob_val_lbl.setAlignment(Qt.AlignCenter)
        knob_val_lbl.setFont(QFont("Consolas", 8.5))
        knob_val_lbl.setContentsMargins(8, 4, 8, 4)
        knob_val_lbl.setStyleSheet(f"color: {knob._accent_color.name()};")
        col.addWidget(knob_val_lbl, 0, Qt.AlignHCenter)

        # Keep the value readout in sync as the knob is dragged.
        knob.valueChanged.connect(
            lambda val, _lbl=knob_val_lbl, _fmt=knob._formatter: _lbl.setText(_fmt(val))
        )

        fm_row = QHBoxLayout()
        fm_row.setSpacing(6)
        fm_row.addStretch(1)
        fm_row.addWidget(fader)
        fm_row.addWidget(meter)
        fm_row.addStretch(1)
        fm_row.setContentsMargins(0, 0, 0, 16)
        col.addLayout(fm_row, stretch=1)

        return strip

    def _make_note_combo(self, default_note: str) -> QComboBox:
        combo = QComboBox()
        combo.setMaxVisibleItems(16)
        default_idx = 0
        for idx, note in enumerate(CLICK_NOTE_NAMES):
            freq_hz = int(round(note_to_freq(note)))
            combo.addItem(f"{note} ({freq_hz}Hz)", note)
            if note == default_note:
                default_idx = idx
        combo.setCurrentIndex(default_idx)
        combo.currentIndexChanged.connect(self._apply_sound_profile)
        return combo

    def _build_timing_test_device(self) -> QGroupBox:
        box = QGroupBox("TIMING TEST MODE (SIMULATED 24-PPQN MIDI CLOCK)")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(14)

        desc = QLabel(
            "Simulates any standard external MIDI clock device or DAW sending 24-PPQN MIDI Clock (0xF8), "
            "Start (0xFA), Continue (0xFB), Stop (0xFC), Song Position Pointer (0xF2), tempo changes, "
            "clock interruptions, and optional USB jitter through the full ClockTracker -> AudioEngine pipeline."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {TEXT_DIM}; font-size: 9.5pt;")
        layout.addWidget(desc)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self._sim_enable_btn = QPushButton("Arm Test Mode")
        self._sim_enable_btn.clicked.connect(self._toggle_timing_test_mode)
        self._sim_start_btn = QPushButton("▶ Start (0xFA)")
        self._sim_start_btn.setObjectName("PlayButton")
        self._sim_start_btn.clicked.connect(self._simulator.send_start)
        self._sim_cont_btn = QPushButton("▶ Continue (0xFB)")
        self._sim_cont_btn.clicked.connect(self._simulator.send_continue)
        self._sim_stop_btn = QPushButton("■ Stop (0xFC)")
        self._sim_stop_btn.clicked.connect(self._simulator.send_stop)
        self._sim_start_btn.setEnabled(False)
        self._sim_cont_btn.setEnabled(False)
        self._sim_stop_btn.setEnabled(False)

        btn_row.addWidget(self._sim_enable_btn)
        btn_row.addWidget(self._sim_start_btn)
        btn_row.addWidget(self._sim_cont_btn)
        btn_row.addWidget(self._sim_stop_btn)
        layout.addLayout(btn_row)

        knobs_well = QFrame()
        knobs_well.setObjectName("ChannelStrip")
        knobs_row = QHBoxLayout(knobs_well)
        knobs_row.setContentsMargins(14, 16, 14, 16)
        knobs_row.setAlignment(Qt.AlignCenter)
        knobs_row.setSpacing(30)

        self._sim_bpm_knob = RotaryKnob(
            label="TEST BPM",
            minimum=40.0,
            maximum=240.0,
            default=120.0,
            bipolar=False,
            accent_color=ORANGE,
            formatter=lambda v: f"{v:.1f}",
        )
        self._sim_bpm_knob.valueChanged.connect(self._simulator.set_bpm)

        self._ramp_target_knob = RotaryKnob(
            label="RAMP TO BPM",
            minimum=40.0,
            maximum=240.0,
            default=148.0,
            bipolar=False,
            accent_color=CYAN,
            formatter=lambda v: f"{v:.1f}",
        )

        self._sim_jitter_knob = RotaryKnob(
            label="JITTER (ms)",
            minimum=0.0,
            maximum=8.0,
            default=0.0,
            bipolar=False,
            accent_color=ORANGE,
            formatter=lambda v: f"{v:.1f}ms",
        )
        self._sim_jitter_knob.valueChanged.connect(self._simulator.set_jitter_ms)

        knobs_row.addWidget(self._sim_bpm_knob)
        knobs_row.addWidget(self._ramp_target_knob)
        knobs_row.addWidget(self._sim_jitter_knob)
        layout.addWidget(knobs_well)

        opt_row = QHBoxLayout()
        self._sim_clock_check = QCheckBox("Send Continuous 0xF8 Clock")
        self._sim_clock_check.setChecked(True)
        self._sim_clock_check.toggled.connect(self._simulator.set_clock_enabled)
        self._ramp_btn = QPushButton("Run 4s Tempo Ramp")
        self._ramp_btn.clicked.connect(self._on_run_tempo_ramp)
        self._ramp_btn.setEnabled(False)
        opt_row.addWidget(self._sim_clock_check)
        opt_row.addStretch(1)
        opt_row.addWidget(self._ramp_btn)
        layout.addLayout(opt_row)

        spp_row = QHBoxLayout()
        spp_row.setSpacing(8)
        spp_row.addWidget(QLabel("SPP (16ths):"))
        self._sim_spp_spin = QSpinBox()
        self._sim_spp_spin.setRange(0, 16383)
        self._sim_spp_spin.setValue(16)
        self._sim_spp_btn = QPushButton("Cue SPP (0xF2)")
        self._sim_spp_btn.clicked.connect(lambda: self._simulator.send_song_position(self._sim_spp_spin.value()))
        self._sim_spp_btn.setEnabled(False)
        self._sim_interrupt_btn = QPushButton("Interrupt Clock (1.0s)")
        self._sim_interrupt_btn.clicked.connect(lambda: self._simulator.trigger_clock_interruption(1.0))
        self._sim_interrupt_btn.setEnabled(False)
        spp_row.addWidget(self._sim_spp_spin)
        spp_row.addWidget(self._sim_spp_btn)
        spp_row.addStretch(1)
        spp_row.addWidget(self._sim_interrupt_btn)
        layout.addLayout(spp_row)
        layout.addStretch(1)

        return box

    def _build_metronome_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(18)

        # ---- Row group 1: Transport + Tempo (stepped bar replaces rotary ring) ----
        row1 = QFrame()
        row1.setObjectName("MetroRow")
        r1 = QHBoxLayout(row1)
        r1.setContentsMargins(12, 10, 12, 10)
        r1.setSpacing(18)

        # Play / Stop
        self._metro_play_btn = QPushButton("▶ Play")
        self._metro_play_btn.setObjectName("PlayButton")
        self._metro_play_btn.setFixedWidth(190)
        self._metro_play_btn.setFixedHeight(56)
        self._metro_play_btn.clicked.connect(self._on_metronome_play_stop)
        r1.addWidget(self._metro_play_btn)

        # Tempo text entry
        self._metro_tempo_input = QLineEdit("120")
        self._metro_tempo_input.setFixedWidth(110)
        self._metro_tempo_input.setFixedHeight(44)
        self._metro_tempo_input.setAlignment(Qt.AlignCenter)
        self._metro_tempo_input.setStyleSheet(
            f"background-color: {WELL}; border: 1px solid #121212; border-radius: 4px; "
            f"color: {TEXT}; padding: 6px 10px; font-size: 14pt; font-weight: bold;"
        )
        self._metro_tempo_input.returnPressed.connect(self._on_metronome_tempo_entered)
        self._metro_tempo_input.editingFinished.connect(self._on_metronome_tempo_entered)
        r1.addWidget(self._metro_tempo_input)

        # Tempo increment / decrement buttons (±1 BPM per click), side by side.
        tempo_step_row = QHBoxLayout()
        tempo_step_row.setSpacing(10)
        tempo_step_row.setAlignment(Qt.AlignCenter)
        self._metro_tempo_dec_btn = QPushButton("−")
        self._metro_tempo_dec_btn.setObjectName("TempoStep")
        self._metro_tempo_dec_btn.setFixedSize(44, 44)
        self._metro_tempo_dec_btn.setToolTip("Decrease tempo (−1 BPM)")
        self._metro_tempo_dec_btn.clicked.connect(lambda: self._adjust_metronome_tempo(-1.0))
        self._metro_tempo_inc_btn = QPushButton("+")
        self._metro_tempo_inc_btn.setObjectName("TempoStep")
        self._metro_tempo_inc_btn.setFixedSize(44, 44)
        self._metro_tempo_inc_btn.setToolTip("Increase tempo (+1 BPM)")
        self._metro_tempo_inc_btn.clicked.connect(lambda: self._adjust_metronome_tempo(1.0))
        tempo_step_row.addWidget(self._metro_tempo_dec_btn)
        tempo_step_row.addWidget(self._metro_tempo_inc_btn)
        r1.addLayout(tempo_step_row)

        # Tempo stepped bar (20–300 BPM)
        self._metro_tempo_bar = SteppedBar(20.0, 300.0, 120.0, ORANGE)
        self._metro_tempo_bar.valueChanged.connect(self._on_metronome_tempo_changed)
        r1.addWidget(self._metro_tempo_bar, stretch=1)

        # Tap Tempo button (SPACE works globally while this tab is active)
        self._metro_tap_btn = QPushButton("TAP TEMPO")
        self._metro_tap_btn.setFixedWidth(170)
        self._metro_tap_btn.setFixedHeight(56)
        self._metro_tap_btn.clicked.connect(self._handle_tap_tempo)
        r1.addWidget(self._metro_tap_btn)

        self._metro_tempo_error = QLabel("")
        self._metro_tempo_error.setStyleSheet(f"color: {RED}; font-size: 9pt;")
        self._metro_tempo_error.setMaximumHeight(0)
        self._metro_tempo_error.setVisible(False)
        r1.addWidget(self._metro_tempo_error)

        r1.addStretch(1)
        layout.addWidget(row1)

        # ---- Row group 2: Time Signature (light-up preset bars) ----
        tsig_box = QGroupBox("TIME SIGNATURE")
        tsig_layout = QVBoxLayout(tsig_box)
        tsig_layout.setContentsMargins(14, 16, 14, 14)
        tsig_layout.setSpacing(10)

        bar_row = QHBoxLayout()
        bar_row.setSpacing(14)
        tsig_lbl = QLabel("Presets")
        tsig_lbl.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        bar_row.addWidget(tsig_lbl)
        tsig_btn_row = QHBoxLayout()
        tsig_btn_row.setSpacing(6)
        self._metro_preset_buttons = {}
        kept_presets = {
            "3/4": "3/4",
            "4/4": "4/4",
            "6/8 (3+3)": "6/8",
            "5/8 (3+2)": "5/8",
            "7/8 (3+2+2)": "7/8",
        }
        for label, num, denom, grouping in COMMON_TIME_SIGNATURES:
            short = kept_presets.get(label)
            if short is None:
                continue
            btn = QPushButton(short)
            btn.setCheckable(True)
            btn.setObjectName("TimeSigPreset")
            btn.setMinimumWidth(88)
            btn.setMinimumHeight(34)
            btn.setProperty("full_label", label)
            btn.clicked.connect(lambda checked, l=label: self._on_metronome_preset_clicked(l))
            tsig_btn_row.addWidget(btn)
            self._metro_preset_buttons[label] = btn
        tsig_btn_row.addStretch(1)
        bar_row.addLayout(tsig_btn_row)
        tsig_layout.addLayout(bar_row)
        tsig_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        layout.addWidget(tsig_box)

        # ---- Row group 3: LEVELS (rotary knobs, labelled) ----
        levels_box = QGroupBox("LEVELS")
        levels_layout = QVBoxLayout(levels_box)
        levels_layout.setContentsMargins(16, 18, 16, 18)
        levels_layout.setSpacing(12)

        bar_grid = QGridLayout()
        bar_grid.setSpacing(26)
        bar_grid.setAlignment(Qt.AlignHCenter)
        # Give each knob cell room for label + square dial + value readout with
        # top/bottom clearance; nothing crowds or clips.
        bar_grid.setRowMinimumHeight(0, 150)

        def _pct_formatter(val: float) -> str:
            return f"{val * 100:.0f}%"

        bar_specs = [
            ("MASTER VOLUME", "_metro_volume_bar", self._on_metronome_volume_changed, 0.80, CYAN),
            ("ACCENT LEVEL", "_metro_accent_bar", self._on_metronome_accent_knob_changed, 1.00, ORANGE),
            ("MAIN BEAT", "_metro_main_bar", self._on_metronome_main_knob_changed, 0.72, CYAN),
            ("SUBDIVISION LEVEL", "_metro_sub_bar", self._on_metronome_sub_knob_changed, 0.40, GREEN),
        ]
        for col, (label_text, bar_attr, handler, default, accent) in enumerate(bar_specs):
            cell = QVBoxLayout()
            cell.setSpacing(6)
            cell.setAlignment(Qt.AlignHCenter)

            # Label above the knob.
            lbl = QLabel(label_text)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet(f"color: #C2C7CE; font-size: 9.5pt; font-weight: 600; letter-spacing: 0.5px;")

            # Knob canvas (square dial, no internal text).
            knob = RotaryKnob(
                label="",
                minimum=0.0,
                maximum=1.0,
                default=default,
                bipolar=False,
                accent_color=accent,
                formatter=_pct_formatter,
                size=(80, 80),
            )
            knob.valueChanged.connect(handler)

            # Percentage readout below the knob.
            value_lbl = QLabel(f"{default * 100:.0f}%")
            value_lbl.setAlignment(Qt.AlignCenter)
            value_lbl.setFont(QFont("Consolas", 10, QFont.Bold))
            value_lbl.setStyleSheet(f"color: {TEXT};")
            value_lbl.setFixedHeight(16)

            def _make_value_updater(knob_ref, value_ref):
                def _update(val: float) -> None:
                    value_ref.setText(f"{val * 100:.0f}%")
                return _update

            knob.valueChanged.connect(_make_value_updater(knob, value_lbl))

            cell.addWidget(lbl, 0, Qt.AlignHCenter)
            cell.addWidget(knob, 0, Qt.AlignHCenter)
            cell.addWidget(value_lbl, 0, Qt.AlignHCenter)
            bar_grid.addLayout(cell, 0, col, alignment=Qt.AlignHCenter)
            setattr(self, bar_attr, knob)
            setattr(self, f"{bar_attr}_value", value_lbl)
        for c in range(4):
            bar_grid.setColumnStretch(c, 1)

        levels_layout.addLayout(bar_grid, stretch=0)
        levels_box.setMinimumHeight(170)
        levels_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        layout.addWidget(levels_box)

        # ---- Row group 4: Subdivision + Click sound + Accent ----
        row3 = QFrame()
        row3.setObjectName("MetroRow")
        r3 = QHBoxLayout(row3)
        r3.setContentsMargins(12, 10, 12, 10)
        r3.setSpacing(24)

        sub_col = QVBoxLayout()
        sub_col.setSpacing(6)
        sub_lbl = QLabel("SUBDIVISION")
        sub_lbl.setAlignment(Qt.AlignLeft)
        sub_lbl.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        self._metro_subdiv_combo = QComboBox()
        self._metro_subdiv_combo.setMinimumWidth(140)
        self._metro_subdiv_combo.setMinimumHeight(30)
        self._metro_subdiv_combo.addItem("None", SubdivisionMode.NONE)
        self._metro_subdiv_combo.addItem("8th", SubdivisionMode.EIGHTH)
        self._metro_subdiv_combo.addItem("Triplet", SubdivisionMode.TRIPLET)
        self._metro_subdiv_combo.addItem("16th", SubdivisionMode.SIXTEENTH)
        self._metro_subdiv_combo.currentIndexChanged.connect(self._on_metronome_subdiv_changed)
        sub_col.addWidget(sub_lbl)
        sub_col.addWidget(self._metro_subdiv_combo)
        r3.addLayout(sub_col)

        sound_col = QVBoxLayout()
        sound_col.setSpacing(6)
        sound_lbl = QLabel("CLICK SOUND")
        sound_lbl.setAlignment(Qt.AlignLeft)
        sound_lbl.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        self._metro_sound_combo = QComboBox()
        self._metro_sound_combo.setMinimumWidth(150)
        self._metro_sound_combo.setMinimumHeight(30)
        for preset in ClickSoundPreset:
            self._metro_sound_combo.addItem(preset.value, preset)
        self._metro_sound_combo.currentIndexChanged.connect(self._on_metronome_sound_preset_changed)
        sound_col.addWidget(sound_lbl)
        sound_col.addWidget(self._metro_sound_combo)
        r3.addLayout(sound_col)

        accent_col = QVBoxLayout()
        accent_col.setSpacing(6)
        accent_col.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._metro_countin_lbl = QLabel("COUNT-IN")
        self._metro_countin_lbl.setAlignment(Qt.AlignLeft)
        self._metro_countin_lbl.setStyleSheet(f"color: #C2C7CE; font-size: 9pt; letter-spacing: 0.5px;")
        self._metro_accent_check = QCheckBox("Accent first beat")
        self._metro_accent_check.setChecked(True)
        self._metro_accent_check.setMinimumHeight(30)
        accent_col.addWidget(self._metro_countin_lbl)
        accent_col.addWidget(self._metro_accent_check)
        r3.addLayout(accent_col)

        r3.addStretch(1)
        layout.addWidget(row3)

        # Keep beat/BPM label attributes (used by transport/tempo/poll logic)
        # but do not render the bottom counter card in the MANUAL tab.
        self._metro_beat_label = QLabel("—")
        self._metro_beat_label.setVisible(False)
        self._metro_bpm_label = QLabel("120 BPM — Stopped")
        self._metro_bpm_label.setVisible(False)

        layout.addStretch(1)

        # Initialize metronome state
        self._metronome_playing = False
        self._metro_beat_index = 0
        self._tap_timestamps = []
        self._metro_countin_pending = False
        self._metro_countin_last_tap = 0.0
        self._metro_countin_lead_timer = None
        self._update_tap_tempo_buttons(self._coordinator.get_midi_diagnostics())

        return tab

    def _build_diagnostics_device(self) -> QGroupBox:
        box = QGroupBox("LIVE AUDIO & MIDI DIAGNOSTICS")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(10)

        header = QLabel("Throttled telemetry (10 Hz) — read-only; the audio callback is untouched.")
        header.setStyleSheet(f"color: {TEXT_DIM}; font-size: 9pt;")
        layout.addWidget(header)

        self._diag_table = QTableWidget(0, 2)
        self._diag_table.setObjectName("DiagTable")
        self._diag_table.setHorizontalHeaderLabels(["Metric", "Value"])
        self._diag_table.verticalHeader().setVisible(False)
        self._diag_table.setShowGrid(False)
        self._diag_table.setMinimumHeight(460)
        self._diag_table.verticalHeader().setDefaultSectionSize(22)
        self._diag_table.setColumnWidth(0, 250)
        self._diag_table.setColumnWidth(1, 500)
        self._diag_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self._diag_table.horizontalHeader().setHighlightSections(False)

        rows = [
            ("Transport", "STOPPED"),
            ("BPM", "120.00"),
            ("Bar . Beat", "001 . 01"),
            ("Click count", "0"),
            ("Peak L / R", "-inf / -inf"),
            ("Accent / Main / Sub peaks", "-inf / -inf / -inf"),
            ("Stream", "INACTIVE"),
            ("WASAPI mode", "-"),
            ("Sample rate / buffer", "- / -"),
            ("Output latency", "-"),
            ("Callback last / max", "- / -"),
            ("Buffer budget", "-"),
            ("Underruns / Overruns", "0 / 0"),
            ("Callbacks", "0"),
            ("Audio CPU", "0.0%"),
            ("MIDI source", "Disconnected"),
            ("Clock status", "OK"),
            ("Clock pulses / Hz", "0 / 0.00"),
            ("Estimated BPM", "120.00"),
            ("Jitter", "0.000 ms"),
            ("PLL phase error", "+0.000 pulses"),
            ("Start / Cont / Stop / SPP", "0 / 0 / 0 / 0"),
            ("Filtered msgs", "0"),
            ("Last error", ""),
        ]
        self._diag_items = {}
        for row_idx, (metric, value) in enumerate(rows):
            self._diag_table.insertRow(row_idx)
            key_item = QTableWidgetItem(metric)
            key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            val_item = QTableWidgetItem(value)
            val_item.setFlags(val_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._diag_table.setItem(row_idx, 0, key_item)
            self._diag_table.setItem(row_idx, 1, val_item)
            self._diag_items[metric] = val_item

        layout.addWidget(self._diag_table, stretch=1)

        self._diag_err_lbl = QLabel("")
        self._diag_err_lbl.setWordWrap(True)
        self._diag_err_lbl.setStyleSheet(f"color: {ORANGE}; font-size: 9pt;")
        layout.addWidget(self._diag_err_lbl)
        return box

    # ------------------------------------------------------------------
    # Dynamic Beat Pads & Accent Toggle Buttons
    # ------------------------------------------------------------------

    def _rebuild_accent_buttons(self, grouping: tuple[int, ...]) -> None:
        while self._accents_layout.count():
            item = self._accents_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._accent_buttons.clear()

        for idx, g_val in enumerate(grouping):
            btn = QPushButton(f"{idx + 1}({g_val})")
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.setObjectName("AccentToggle")
            btn.setMinimumWidth(40)
            btn.setMinimumHeight(28)
            btn.toggled.connect(self._apply_meter_config)
            self._accents_layout.addWidget(btn)
            self._accent_buttons.append(btn)
        self._accents_layout.addStretch(1)

    def _rebuild_beat_pads(self, grouping: tuple[int, ...]) -> None:
        while self._beat_pads_layout.count():
            item = self._beat_pads_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._beat_pads.clear()

        for idx, g_val in enumerate(grouping):
            pad = QLabel(f"{idx + 1} ({g_val})")
            pad.setAlignment(Qt.AlignCenter)
            pad.setMinimumWidth(44)
            pad.setMinimumHeight(38)
            self._beat_pads_layout.addWidget(pad)
            self._beat_pads.append(pad)

    # ------------------------------------------------------------------
    # Event Handlers
    # ------------------------------------------------------------------

    def _on_meter_preset_selected(self, idx: int) -> None:
        if idx < 0 or idx >= len(COMMON_TIME_SIGNATURES):
            return
        _label, num, denom, grouping = COMMON_TIME_SIGNATURES[idx]
        if grouping != self._current_grouping:
            self._cancel_countin_lead_in()
            self._metro_countin_presses = 0
        self._num_spin.blockSignals(True)
        self._denom_combo.blockSignals(True)
        self._grouping_edit.blockSignals(True)

        self._num_spin.setValue(num)
        self._denom_combo.setCurrentText(str(denom))
        self._grouping_edit.setText("+".join(str(g) for g in grouping))

        self._num_spin.blockSignals(False)
        self._denom_combo.blockSignals(False)
        self._grouping_edit.blockSignals(False)

        self._current_grouping = grouping
        self._rebuild_accent_buttons(grouping)
        self._rebuild_beat_pads(grouping)
        self._apply_meter_config()
        self._sync_preset_buttons(_label)
        # Keep metronome tab in sync with Live Console preset changes
        self._sync_metronome_preset_buttons(_label)
        # Sync metronome subdivision dropdown to match what was applied
        applied_subdiv = self._subdiv_combo.currentData() or SubdivisionMode.NONE
        self._metro_subdiv_combo.blockSignals(True)
        for i in range(self._metro_subdiv_combo.count()):
            if self._metro_subdiv_combo.itemData(i) == applied_subdiv:
                self._metro_subdiv_combo.setCurrentIndex(i)
                break
        self._metro_subdiv_combo.blockSignals(False)

    def _on_manual_num_denom_changed(self) -> None:
        num = self._num_spin.value()
        denom = int(self._denom_combo.currentData())
        grouping = default_grouping_for(num, denom)
        if grouping != self._current_grouping:
            self._cancel_countin_lead_in()
            self._metro_countin_presses = 0
        self._grouping_edit.blockSignals(True)
        self._grouping_edit.setText("+".join(str(g) for g in grouping))
        self._grouping_edit.blockSignals(False)

        self._current_grouping = grouping
        self._rebuild_accent_buttons(grouping)
        self._rebuild_beat_pads(grouping)
        self._apply_meter_config()

    def _on_grouping_text_changed(self, text: str) -> None:
        num = self._num_spin.value()
        try:
            grouping = parse_grouping_string(text, num)
        except ValueError as exc:
            self._grouping_error_label.setText(str(exc))
            self._grouping_error_label.setMaximumHeight(16777215)
            self._grouping_error_label.setVisible(True)
            return

        self._grouping_error_label.setText("")
        self._grouping_error_label.setMaximumHeight(0)
        self._grouping_error_label.setVisible(False)
        if grouping != self._current_grouping:
            self._current_grouping = grouping
            self._metro_countin_grouping = grouping
            self._metro_countin_presses = 0
            self._cancel_countin_lead_in()
            self._rebuild_accent_buttons(grouping)
            self._rebuild_beat_pads(grouping)
        self._apply_meter_config()

    def _on_time_sig_preset_clicked(self, label: str) -> None:
        for idx, (lbl, num, denom, grouping) in enumerate(COMMON_TIME_SIGNATURES):
            if lbl == label:
                self._meter_preset_combo.blockSignals(True)
                self._meter_preset_combo.setCurrentIndex(idx)
                self._meter_preset_combo.blockSignals(False)
                self._on_meter_preset_selected(idx)
                break

    def _sync_preset_buttons(self, selected_label: str) -> None:
        for lbl, btn in self._preset_buttons.items():
            btn.setChecked(lbl == selected_label)

    def _apply_metronome_time_signature(self, num: int, denom: int, grouping: tuple[int, ...], subdiv_mode: SubdivisionMode) -> None:
        """Sync Live Console UI + coordinator to a time signature chosen from the Metronome tab."""
        if grouping != self._current_grouping:
            self._cancel_countin_lead_in()
            self._metro_countin_presses = 0
        self._num_spin.blockSignals(True)
        self._denom_combo.blockSignals(True)
        self._grouping_edit.blockSignals(True)

        self._num_spin.setValue(num)
        self._denom_combo.setCurrentText(str(denom))
        self._grouping_edit.setText("+".join(str(g) for g in grouping))

        self._num_spin.blockSignals(False)
        self._denom_combo.blockSignals(False)
        self._grouping_edit.blockSignals(False)

        self._current_grouping = grouping
        self._metro_countin_grouping = grouping
        self._metro_countin_presses = 0
        self._rebuild_accent_buttons(grouping)
        self._rebuild_beat_pads(grouping)
        # Set subdivision on the Live Console dropdown too so both tabs agree
        self._subdiv_combo.blockSignals(True)
        for i in range(self._subdiv_combo.count()):
            if self._subdiv_combo.itemData(i) == subdiv_mode:
                self._subdiv_combo.setCurrentIndex(i)
                break
        self._subdiv_combo.blockSignals(False)

        self._apply_meter_config()
        # Light up the matching Live Console preset button, if any
        for lbl, n, d, g in COMMON_TIME_SIGNATURES:
            if n == num and d == denom and tuple(g) == grouping:
                self._sync_preset_buttons(lbl)
                # Keep the Live Console preset dropdown in sync too
                idx = COMMON_TIME_SIGNATURES.index((lbl, n, d, g))
                self._meter_preset_combo.blockSignals(True)
                self._meter_preset_combo.setCurrentIndex(idx)
                self._meter_preset_combo.blockSignals(False)
                break

    def _apply_meter_config(self) -> None:
        if self._is_initializing:
            return
        num = self._num_spin.value()
        denom = int(self._denom_combo.currentData())
        try:
            grouping = parse_grouping_string(self._grouping_edit.text(), num)
        except ValueError as exc:
            self._grouping_error_label.setText(str(exc))
            self._grouping_error_label.setMaximumHeight(16777215)
            self._grouping_error_label.setVisible(True)
            return

        self._grouping_error_label.setText("")
        self._grouping_error_label.setMaximumHeight(0)
        self._grouping_error_label.setVisible(False)
        if len(self._accent_buttons) == len(grouping):
            accents = tuple(btn.isChecked() for btn in self._accent_buttons)
        else:
            accents = default_accents_for(grouping)

        subdiv = self._subdiv_combo.currentData() or SubdivisionMode.NONE
        config = TimeSignatureConfig(
            numerator=num,
            denominator=denom,
            grouping=grouping,
            group_accents=accents,
            subdivision=subdiv,
        )
        self._meter_lcd_label.setText(config.label)
        self._coordinator.set_time_signature(config)
        # Keep metronome subdivision dropdown in sync
        self._metro_subdiv_combo.blockSignals(True)
        for i in range(self._metro_subdiv_combo.count()):
            if self._metro_subdiv_combo.itemData(i) == subdiv:
                self._metro_subdiv_combo.setCurrentIndex(i)
                break
        self._metro_subdiv_combo.blockSignals(False)

    def _apply_sound_profile(self) -> None:
        if self._is_initializing:
            return
        preset = self._sound_preset_combo.currentData() or ClickSoundPreset.WOODBLOCK
        profile = ClickSoundProfile(
            preset=preset,
            master_gain=self._master_fader.value(),
            accent_gain=self._accent_fader.value(),
            main_beat_gain=self._main_fader.value(),
            subdivision_gain=self._sub_fader.value(),
            accent_note=str(self._accent_note_combo.currentData() or "G5"),
            main_beat_note=str(self._main_note_combo.currentData() or "C5"),
            subdivision_note=str(self._sub_note_combo.currentData() or "G4"),
            decay_scale=self._decay_knob.value(),
            accent_pan=self._accent_pan_knob.value(),
            main_beat_pan=self._main_pan_knob.value(),
            subdivision_pan=self._sub_pan_knob.value(),
        )
        self._coordinator.set_sound_profile(profile)

    def _on_transport_play_stop(self) -> None:
        self._set_metronome_playing(not self._metronome_playing)

    def _set_metronome_playing(self, playing: bool) -> None:
        self._cancel_countin_lead_in()
        if playing:
            self._engine.start(bpm=self._metro_tempo_bar.value(), start_pulse=0)
            self._metronome_playing = True
            self._metro_beat_index = 0
        else:
            self._engine.stop()
            self._metronome_playing = False
            self._metro_beat_index = 0

        self._metro_play_btn.setText("■ Stop" if playing else "▶ Play")
        self._metro_play_btn.setObjectName("PlayButton" if playing else "")
        self._transport_play_btn.setText("■ Stop" if playing else "▶ Play")
        self._transport_play_btn.setObjectName("TransportPlay")

        if playing:
            self._metro_beat_label.setText("1")
            self._metro_beat_label.setStyleSheet(f"color: {ORANGE}; font-weight: bold;")
            self._metro_bpm_label.setText(f"{self._metro_tempo_bar.value():.0f} BPM — Playing")
            self._metro_bpm_label.setStyleSheet(f"color: {GREEN};")
        else:
            self._metro_beat_label.setText("—")
            self._metro_beat_label.setStyleSheet(f"color: #C2C7CE;")
            self._metro_bpm_label.setText(f"{self._metro_tempo_bar.value():.0f} BPM — Stopped")
            self._metro_bpm_label.setStyleSheet(f"color: {TEXT};")

    def _on_metronome_play_stop(self) -> None:
        self._set_metronome_playing(not self._metronome_playing)

    def _on_metronome_tempo_changed(self, val: float) -> None:
        self._metro_bpm_label.setText(f"{val:.0f} BPM — {'Playing' if self._metronome_playing else 'Stopped'}")
        if self._metronome_playing:
            # Change tempo in place so the click phase and beat position are preserved.
            self._engine.set_bpm(val)
        try:
            self._metro_tempo_input.blockSignals(True)
            self._metro_tempo_input.setText(f"{val:.0f}")
            self._metro_tempo_input.blockSignals(False)
        except RuntimeError:
            pass
        self._metro_tempo_error.setText("")
        self._metro_tempo_error.setMaximumHeight(0)
        self._metro_tempo_error.setVisible(False)
        if self._metro_countin_pending:
            self._reschedule_countin_lead_in()

    def _on_metronome_tempo_entered(self) -> None:
        text = self._metro_tempo_input.text().strip()
        if not text:
            self._metro_tempo_error.setText("Enter a tempo (20–300 BPM)")
            self._metro_tempo_error.setMaximumHeight(16777215)
            self._metro_tempo_error.setVisible(True)
            return
        try:
            val = float(text)
        except ValueError:
            self._metro_tempo_error.setText("Invalid tempo — enter a number")
            self._metro_tempo_error.setMaximumHeight(16777215)
            self._metro_tempo_error.setVisible(True)
            return
        val = max(20.0, min(300.0, val))
        self._metro_tempo_error.setText("")
        self._metro_tempo_error.setMaximumHeight(0)
        self._metro_tempo_error.setVisible(False)
        self._metro_tempo_bar.setValue(val, emit=True)
        self._metro_bpm_label.setText(f"{val:.0f} BPM — {'Playing' if self._metronome_playing else 'Stopped'}")
        if self._metronome_playing:
            self._engine.set_bpm(val)

    def _adjust_metronome_tempo(self, delta: float) -> None:
        """Adjust tempo by delta BPM, clamped to 20–300, preserving phase when playing."""
        new_val = max(20.0, min(300.0, self._metro_tempo_bar.value() + delta))
        self._metro_tempo_bar.setValue(new_val, emit=True)

    def _on_metronome_preset_clicked(self, label: str) -> None:
        for idx, (lbl, num, denom, grouping) in enumerate(COMMON_TIME_SIGNATURES):
            if lbl == label:
                subdiv = self._metro_subdiv_combo.currentData() or SubdivisionMode.NONE
                self._apply_metronome_time_signature(num, denom, grouping, subdiv)
                self._sync_metronome_preset_buttons(label)
                self._metro_beat_index = 0
                break

    def _sync_metronome_preset_buttons(self, selected_label: str) -> None:
        for lbl, btn in self._metro_preset_buttons.items():
            btn.setChecked(lbl == selected_label)

    def _on_metronome_subdiv_changed(self, idx: int) -> None:
        # Subdivision for the metronome click; stored on the coordinator time signature.
        mode = self._metro_subdiv_combo.currentData() or SubdivisionMode.NONE
        # Reuse current time signature but update subdivision.
        self._apply_metronome_time_signature(
            self._num_spin.value(),
            int(self._denom_combo.currentData()),
            self._current_grouping,
            mode,
        )

    def _on_metronome_volume_changed(self, val: float) -> None:
        preset = self._metro_sound_combo.currentData() or ClickSoundPreset.WOODBLOCK
        profile = ClickSoundProfile(
            preset=preset,
            master_gain=val,
            accent_gain=self._metro_accent_bar.value(),
            main_beat_gain=self._metro_main_bar.value(),
            subdivision_gain=self._metro_sub_bar.value(),
            accent_note=str(self._accent_note_combo.currentData() or "G5"),
            main_beat_note=str(self._main_note_combo.currentData() or "C5"),
            subdivision_note=str(self._sub_note_combo.currentData() or "G4"),
            decay_scale=self._decay_knob.value(),
            accent_pan=self._accent_pan_knob.value(),
            main_beat_pan=self._main_pan_knob.value(),
            subdivision_pan=self._sub_pan_knob.value(),
        )
        self._coordinator.set_sound_profile(profile)

    def _on_metronome_accent_knob_changed(self, val: float) -> None:
        preset = self._metro_sound_combo.currentData() or ClickSoundPreset.WOODBLOCK
        profile = ClickSoundProfile(
            preset=preset,
            master_gain=self._metro_volume_bar.value(),
            accent_gain=val,
            main_beat_gain=self._metro_main_bar.value(),
            subdivision_gain=self._metro_sub_bar.value(),
            accent_note=str(self._accent_note_combo.currentData() or "G5"),
            main_beat_note=str(self._main_note_combo.currentData() or "C5"),
            subdivision_note=str(self._sub_note_combo.currentData() or "G4"),
            decay_scale=self._decay_knob.value(),
            accent_pan=self._accent_pan_knob.value(),
            main_beat_pan=self._main_pan_knob.value(),
            subdivision_pan=self._sub_pan_knob.value(),
        )
        self._coordinator.set_sound_profile(profile)

    def _on_metronome_main_knob_changed(self, val: float) -> None:
        preset = self._metro_sound_combo.currentData() or ClickSoundPreset.WOODBLOCK
        profile = ClickSoundProfile(
            preset=preset,
            master_gain=self._metro_volume_bar.value(),
            accent_gain=self._metro_accent_bar.value(),
            main_beat_gain=val,
            subdivision_gain=self._metro_sub_bar.value(),
            accent_note=str(self._accent_note_combo.currentData() or "G5"),
            main_beat_note=str(self._main_note_combo.currentData() or "C5"),
            subdivision_note=str(self._sub_note_combo.currentData() or "G4"),
            decay_scale=self._decay_knob.value(),
            accent_pan=self._accent_pan_knob.value(),
            main_beat_pan=self._main_pan_knob.value(),
            subdivision_pan=self._sub_pan_knob.value(),
        )
        self._coordinator.set_sound_profile(profile)

    def _on_metronome_sub_knob_changed(self, val: float) -> None:
        preset = self._metro_sound_combo.currentData() or ClickSoundPreset.WOODBLOCK
        profile = ClickSoundProfile(
            preset=preset,
            master_gain=self._metro_volume_bar.value(),
            accent_gain=self._metro_accent_bar.value(),
            main_beat_gain=self._metro_main_bar.value(),
            subdivision_gain=val,
            accent_note=str(self._accent_note_combo.currentData() or "G5"),
            main_beat_note=str(self._main_note_combo.currentData() or "C5"),
            subdivision_note=str(self._sub_note_combo.currentData() or "G4"),
            decay_scale=self._decay_knob.value(),
            accent_pan=self._accent_pan_knob.value(),
            main_beat_pan=self._main_pan_knob.value(),
            subdivision_pan=self._sub_pan_knob.value(),
        )
        self._coordinator.set_sound_profile(profile)

    def _on_metronome_sound_preset_changed(self, idx: int) -> None:
        preset = self._metro_sound_combo.currentData() or ClickSoundPreset.WOODBLOCK
        profile = ClickSoundProfile(
            preset=preset,
            master_gain=self._metro_volume_bar.value(),
            accent_gain=self._metro_accent_bar.value(),
            main_beat_gain=self._metro_main_bar.value(),
            subdivision_gain=self._metro_sub_bar.value(),
            accent_note=str(self._accent_note_combo.currentData() or "G5"),
            main_beat_note=str(self._main_note_combo.currentData() or "C5"),
            subdivision_note=str(self._sub_note_combo.currentData() or "G4"),
            decay_scale=self._decay_knob.value(),
            accent_pan=self._accent_pan_knob.value(),
            main_beat_pan=self._main_pan_knob.value(),
            subdivision_pan=self._sub_pan_knob.value(),
        )
        self._coordinator.set_sound_profile(profile)

    def _refresh_midi_ports(self) -> None:
        self._midi_port_combo.clear()
        try:
            self._midi_ports = self._rtmidi_source.list_ports()
        except Exception as exc:
            self._midi_ports = []
            self._midi_status_label.setText(f"MIDI scan error: {exc}")
            return

        if not self._midi_ports:
            self._midi_port_combo.addItem("No USB MIDI inputs detected")
            self._midi_connect_btn.setEnabled(False)
        else:
            for p in self._midi_ports:
                self._midi_port_combo.addItem(p)
            self._midi_connect_btn.setEnabled(True)
        self._last_midi_port_snapshot = tuple(self._midi_ports)

    def _select_midi_port(self, name: str) -> None:
        idx = self._midi_port_combo.findText(name)
        if idx >= 0:
            self._midi_port_combo.setCurrentIndex(idx)

    def _connect_live_midi(self) -> None:
        idx = self._midi_port_combo.currentIndex()
        if idx < 0 or idx >= len(self._midi_ports):
            return
        self._set_sim_controls_enabled(False)
        try:
            name = self._coordinator.attach_midi_source(
                self._rtmidi_source,
                port_index=idx,
                is_simulated=False,
            )
            self._midi_status_label.setText(f"Connected: {name}")
        except Exception as exc:
            self._midi_status_label.setText(f"MIDI connect error: {exc}")

    def _disconnect_midi(self) -> None:
        # Keep the click running (free-running); the user can press Stop to halt it.
        self._coordinator.detach_midi_source(stop_audio=False)
        self._set_sim_controls_enabled(False)
        self._midi_status_label.setText("MIDI: Disconnected")

    def _toggle_timing_test_mode(self) -> None:
        if self._coordinator.get_midi_diagnostics().is_simulated:
            self._disable_timing_test_mode()
        else:
            self._enable_timing_test_mode()

    def _enable_timing_test_mode(self) -> None:
        self._simulator.set_bpm(self._sim_bpm_knob.value())
        self._simulator.set_jitter_ms(self._sim_jitter_knob.value())
        self._simulator.set_clock_enabled(self._sim_clock_check.isChecked())
        name = self._coordinator.attach_midi_source(
            self._simulator,
            port_index=0,
            is_simulated=True,
        )
        self._set_sim_controls_enabled(True)
        self._midi_status_label.setText(f"Connected: {name}")

    def _disable_timing_test_mode(self) -> None:
        self._coordinator.detach_midi_source()
        self._set_sim_controls_enabled(False)
        self._midi_status_label.setText("MIDI: Disconnected")

    def _set_sim_controls_enabled(self, enabled: bool) -> None:
        self._sim_enable_btn.setText("Disarm Test Mode" if enabled else "Arm Test Mode")
        self._sim_start_btn.setEnabled(enabled)
        self._sim_cont_btn.setEnabled(enabled)
        self._sim_stop_btn.setEnabled(enabled)
        self._ramp_btn.setEnabled(enabled)
        self._sim_spp_btn.setEnabled(enabled)
        self._sim_interrupt_btn.setEnabled(enabled)

    def _on_run_tempo_ramp(self) -> None:
        target = self._ramp_target_knob.value()
        self._simulator.start_tempo_ramp(target_bpm=target, duration_sec=4.0)
        self._sim_bpm_knob.setValue(target, emit=False)

    def _refresh_audio_devices(self) -> None:
        self._audio_device_combo.clear()
        self._audio_devices = list_output_devices()
        for dev in self._audio_devices:
            self._audio_device_combo.addItem(dev.display_label, dev.index)

    def _open_selected_audio_device(self) -> None:
        idx = self._audio_device_combo.currentData()
        buffer_frames = int(self._buffer_combo.currentData() or 256)
        prefer_exclusive = self._exclusive_check.isChecked()
        diag = self._engine.open_stream(
            device_index=idx,
            sample_rate=None,
            buffer_frames=buffer_frames,
            prefer_exclusive=prefer_exclusive,
        )
        self._audio_mode_label.setText(
            f"Mode: {diag.wasapi_mode} | {diag.device_name} ({diag.sample_rate} Hz)"
        )

    # ------------------------------------------------------------------
    # Telemetry Polling (10 Hz throttled)
    # ------------------------------------------------------------------

    def _poll_telemetry(self) -> None:
        now = time.monotonic()
        if self._metro_countin_pending and self._current_grouping != self._metro_countin_grouping:
            self._cancel_countin_lead_in()
        if now - self._last_midi_port_poll >= 0.5:
            self._last_midi_port_poll = now
            conn_event = self._coordinator.poll_midi_connection()
            if conn_event == "lost":
                # Only rescan when the port set actually changes; otherwise a
                # device that is simply unplugged would reset the combo box.
                try:
                    current_ports = tuple(self._rtmidi_source.list_ports())
                except Exception:
                    current_ports = ()
                if current_ports != self._last_midi_port_snapshot:
                    self._last_midi_port_snapshot = current_ports
                    self._refresh_midi_ports()
                playing = self._coordinator.get_transport_snapshot().is_playing
                self._midi_status_label.setText(
                    "MIDI: Device lost — click FREE-RUNNING"
                    if playing
                    else "MIDI: Device lost — click stopped"
                )
            elif conn_event == "reconnected":
                self._refresh_midi_ports()
                source_name = self._coordinator.get_midi_diagnostics().source_name
                self._select_midi_port(source_name)
                self._midi_status_label.setText(f"Reconnected: {source_name}")

        snap = self._coordinator.get_transport_snapshot()
        audio_diag = self._coordinator.get_audio_diagnostics()
        midi_diag = self._coordinator.get_midi_diagnostics()
        self._update_tap_tempo_buttons(midi_diag)
        self._midi_clock_indicator.set_state(
            is_connected=midi_diag.is_connected,
            is_simulated=midi_diag.is_simulated,
            clock_interrupted=midi_diag.clock_interrupted,
            pulse_count=midi_diag.clock_pulse_count,
            clock_hz=midi_diag.clock_hz,
            last_event_age_ms=midi_diag.last_event_age_ms,
        )

        if snap.is_playing:
            free_run = snap.is_playing and self._coordinator.is_free_running()
            if midi_diag.is_simulated:
                mode_tag = "PLAYING • TEST"
                badge_bg = ORANGE
            elif free_run:
                mode_tag = "PLAYING • FREE"
                badge_bg = ORANGE
            else:
                mode_tag = "PLAYING • MIDI"
                badge_bg = GREEN
            self._status_badge.setText(mode_tag)
            self._status_badge.setStyleSheet(
                f"background-color: {badge_bg}; color: #0A0A0A; border-radius: 4px; "
                f"font-weight: bold; font-size: 9.5pt;"
            )
            self._bpm_label.setText(f"{snap.bpm:6.2f}")
        else:
            self._status_badge.setText("ARMED • TEST" if midi_diag.is_simulated else ("MIDI READY" if midi_diag.is_connected else "STOPPED"))
            self._status_badge.setStyleSheet(
                f"background-color: #3E3E3E; color: {TEXT}; border-radius: 4px; "
                f"font-weight: bold; font-size: 9.5pt;"
            )
            self._bpm_label.setText(f"{midi_diag.estimated_bpm:6.2f}")

        self._bar_beat_label.setText(f"{snap.bar_number:03d} . {snap.beat_number:02d}")

        for i, pad in enumerate(self._beat_pads):
            if snap.is_playing and i == snap.group_index:
                if snap.last_click_kind == "accent":
                    pad.setStyleSheet(
                        f"background-color: {ORANGE}; color: #0A0A0A; "
                        f"border: 1px solid #FFAA88; border-radius: 4px; font-weight: bold;"
                    )
                else:
                    pad.setStyleSheet(
                        f"background-color: {CYAN}; color: #0A0A0A; "
                        f"border: 1px solid #88E0FF; border-radius: 4px; font-weight: bold;"
                    )
            else:
                pad.setStyleSheet(
                    f"background-color: #2A2A2A; color: {TEXT_DIM}; "
                    f"border: 1px solid #141414; border-radius: 4px; font-weight: bold;"
                )

        # Metronome beat indicator (beat number within the bar)
        if self._metronome_playing and snap.is_playing:
            beat = snap.beat_number
            if beat != self._metro_beat_index:
                self._metro_beat_index = beat
                accent = self._metro_accent_check.isChecked() and beat == 1
                if accent:
                    self._metro_beat_label.setText(f"{beat}")
                    self._metro_beat_label.setStyleSheet(
                        f"color: {ORANGE}; font-weight: bold;"
                    )
                else:
                    self._metro_beat_label.setText(f"{beat}")
                    self._metro_beat_label.setStyleSheet(f"color: {CYAN};")
        elif self._metronome_playing and not snap.is_playing:
            self._metro_beat_label.setText("—")
            self._metro_beat_label.setStyleSheet(f"color: #C2C7CE;")

        # Update real-time level meters
        self._master_meter.set_levels(snap.peak_left, snap.peak_right)
        self._accent_meter.set_levels(snap.accent_peak)
        self._main_meter.set_levels(snap.main_peak)
        self._sub_meter.set_levels(snap.subdiv_peak)

        # CPU / Underrun header
        cpu_pct = 0.0
        if audio_diag.buffer_budget_ms > 0.0:
            cpu_pct = (audio_diag.last_callback_ms / audio_diag.buffer_budget_ms) * 100.0
        xruns = audio_diag.output_underflow_count + audio_diag.callback_overrun_count
        self._top_cpu_label.setText(f"{cpu_pct:4.1f}% | {xruns} XR")
        self._top_cpu_label.setStyleSheet(
            f"color: {RED if xruns > 0 else GREEN};"
        )

        # MIDI sync status in the persistent transport
        if snap.is_playing and self._coordinator.is_free_running():
            self._midi_sync_label.setText("FREE RUN")
            self._midi_sync_label.setStyleSheet(f"color: {ORANGE};")
        elif midi_diag.connection_lost:
            self._midi_sync_label.setText("PORT LOST")
            self._midi_sync_label.setStyleSheet(f"color: {RED};")
        elif midi_diag.clock_interrupted:
            self._midi_sync_label.setText("CLK LOST")
            self._midi_sync_label.setStyleSheet(f"color: {ORANGE};")
        elif midi_diag.is_connected:
            self._midi_sync_label.setText("SIMULATED" if midi_diag.is_simulated else "MIDI")
            self._midi_sync_label.setStyleSheet(f"color: {ORANGE if midi_diag.is_simulated else CYAN};")
        else:
            self._midi_sync_label.setText("DISCONNECTED")
            self._midi_sync_label.setStyleSheet(f"color: {TEXT_DIM};")

        # Throttled diagnostics table: only while DIAGNOSTICS is visible, max 4 Hz.
        if self._tabs.currentIndex() == 1 and now - self._last_diag_table_update >= 0.25:
            self._last_diag_table_update = now
            items = self._diag_items
            items["Transport"].setText("PLAYING" if snap.is_playing else "STOPPED")
            items["BPM"].setText(f"{snap.bpm:.2f}")
            items["Bar . Beat"].setText(f"{snap.bar_number:03d} . {snap.beat_number:02d}")
            items["Click count"].setText(str(snap.click_counter))
            items["Peak L / R"].setText(f"{_format_peak_db(snap.peak_left)} / {_format_peak_db(snap.peak_right)}")
            items["Accent / Main / Sub peaks"].setText(
                f"{_format_peak_db(snap.accent_peak)} / {_format_peak_db(snap.main_peak)} / {_format_peak_db(snap.subdiv_peak)}"
            )
            items["Stream"].setText("ACTIVE" if audio_diag.is_stream_active else "INACTIVE")
            items["WASAPI mode"].setText(audio_diag.wasapi_mode)
            items["Sample rate / buffer"].setText(f"{audio_diag.sample_rate} / {audio_diag.buffer_frames}")
            items["Output latency"].setText(f"{audio_diag.reported_output_latency_ms:.2f} ms")
            items["Callback last / max"].setText(
                f"{audio_diag.last_callback_ms:.3f} / {audio_diag.max_callback_ms:.3f} ms"
            )
            items["Buffer budget"].setText(f"{audio_diag.buffer_budget_ms:.2f} ms")
            under_text = f"{audio_diag.output_underflow_count} / {audio_diag.callback_overrun_count}"
            if xruns > 0:
                under_text += "  (try 512 / Shared)"
            items["Underruns / Overruns"].setText(under_text)
            items["Callbacks"].setText(str(audio_diag.callback_count))
            items["Audio CPU"].setText(f"{cpu_pct:.1f}%")
            items["MIDI source"].setText(midi_diag.source_name)
            items["Clock status"].setText(
                "FREE RUN"
                if snap.is_playing and self._coordinator.is_free_running()
                else ("INTERRUPTED" if midi_diag.clock_interrupted else ("WAITING" if midi_diag.connection_lost else "OK"))
            )
            items["Clock pulses / Hz"].setText(f"{midi_diag.clock_pulse_count} / {midi_diag.clock_hz:.2f}")
            items["Estimated BPM"].setText(f"{midi_diag.estimated_bpm:.2f}")
            items["Jitter"].setText(f"{midi_diag.jitter_ms:.3f} ms")
            items["PLL phase error"].setText(f"{midi_diag.phase_error_pulses:+.3f} pulses")
            items["Start / Cont / Stop / SPP"].setText(
                f"{midi_diag.start_count} / {midi_diag.continue_count} / {midi_diag.stop_count} / {midi_diag.spp_count}"
            )
            items["Filtered msgs"].setText(str(midi_diag.ignored_message_count))
            items["Last error"].setText(audio_diag.last_error or "—")

            under_item = items["Underruns / Overruns"]
            under_item.setForeground(QColor(RED if xruns > 0 else TEXT))
            phase_item = items["PLL phase error"]
            phase_item.setForeground(QColor(RED if abs(midi_diag.phase_error_pulses) > 0.5 else TEXT))

            # PLL phase stepped ruler
            self._phase_bar.set_value(midi_diag.phase_error_pulses)
            self._phase_value_label.setText(f"{midi_diag.phase_error_pulses:+.3f}")
            self._phase_value_label.setStyleSheet(
                f"color: {RED if abs(midi_diag.phase_error_pulses) > 0.5 else GREEN};"
            )

            self._diag_err_lbl.setText(audio_diag.last_error)

    def eventFilter(self, _obj, event) -> bool:
        # Global spacebar capture for tap tempo. Works regardless of which child
        # widget has focus as long as this window is the active window and the
        # MANUAL tab is current. Space is left to normal handling otherwise, so
        # buttons and text fields keep their default behaviour.
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space:
            if self.isActiveWindow() and self._tabs.currentIndex() == 2:
                focus = QApplication.focusWidget()
                # Let text fields and dropdowns handle SPACE normally so typing a
                # space (or opening a dropdown) never counts as a tap.
                if isinstance(
                    focus,
                    (QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox),
                ):
                    return False
                # SPACE is the MANUAL count-in (auto-start after N presses).
                # The top TAP TEMPO button also counts and starts after N.
                self._handle_space_count_in()
                return True  # consume space only when it is a count-in tap
        return super().eventFilter(_obj, event)

    def _handle_tap_tempo(self) -> None:
        """MANUAL TAP TEMPO: tap to set BPM only (no count-in/auto-start)."""
        if self._midi_clock_active(self._coordinator.get_midi_diagnostics()):
            return
        self._apply_tap_tempo()

    def _handle_top_tap_tempo(self) -> None:
        """Common top button: tap tempo + count-in; starts after N subdivisions."""
        if self._midi_clock_active(self._coordinator.get_midi_diagnostics()):
            return
        self._apply_tap_tempo()
        if self._metronome_playing:
            return
        self._advance_countin(self._current_grouping)

    def _apply_tap_tempo(self) -> None:
        now = time.perf_counter()
        self._tap_timestamps.append(now)
        bpm = estimate_tap_bpm(self._tap_timestamps)
        if bpm is None:
            return
        self._metro_tempo_bar.setValue(bpm, emit=True)
        self._metro_bpm_label.setText(f"{bpm:.0f} BPM — {'Playing' if self._metronome_playing else 'Stopped'}")

    def _midi_clock_active(self, diag: MidiDiagnostics) -> bool:
        """True when a clock source is actively delivering 0xF8 pulses."""
        if not diag.is_connected or diag.last_clock_timestamp <= 0.0:
            return False
        return (time.perf_counter() - diag.last_clock_timestamp) <= 0.30

    def _update_tap_tempo_buttons(self, diag: MidiDiagnostics) -> None:
        clock_active = self._midi_clock_active(diag)
        buttons = [self._tap_tempo_btn]
        if hasattr(self, "_metro_tap_btn"):
            buttons.append(self._metro_tap_btn)
        for btn in buttons:
            btn.setEnabled(not clock_active)
            if btn is self._tap_tempo_btn:
                btn.setToolTip(
                    "Tap tempo/count-in locked while MIDI clock is being received."
                    if clock_active else
                    "Tap tempo and count-in: N taps starts the metronome."
                )
            else:
                btn.setToolTip(
                    "Tap tempo locked while MIDI clock is being received."
                    if clock_active else
                    "Tap tempo (tap twice to set BPM)."
                )

    def _countin_lead_in_seconds(self) -> float:
        """Seconds from the last count-in tap to the next downbeat."""
        denom = int(self._denom_combo.currentData())
        return countin_lead_in_seconds(self._current_grouping, denom, self._metro_tempo_bar.value())

    def _cancel_countin_lead_in(self) -> None:
        if self._metro_countin_lead_timer is not None:
            self._metro_countin_lead_timer.stop()
            self._metro_countin_lead_timer.deleteLater()
            self._metro_countin_lead_timer = None
        self._metro_countin_pending = False
        self._metro_countin_presses = 0
        self._metro_countin_grouping = self._current_grouping
        if hasattr(self, "_metro_countin_lbl"):
            self._metro_countin_lbl.setText("COUNT-IN")
        self._update_countin_hint()

    def _countin_target(self) -> int:
        return len(self._current_grouping)

    def _update_countin_hint(self) -> None:
        if not hasattr(self, "_tap_hint"):
            return
        if self._metro_countin_pending:
            text = "STARTING…"
        elif self._metro_countin_presses > 0:
            text = f"COUNT-IN {self._metro_countin_presses}/{self._countin_target()}"
        else:
            text = "TAP TEMPO / COUNT-IN"
        self._tap_hint.setText(text)

    def _arm_countin_lead_in(self, grouping: tuple[int, ...]) -> None:
        self._metro_countin_grouping = grouping
        self._metro_countin_presses = 0
        self._metro_countin_pending = True
        self._metro_countin_last_tap = time.perf_counter()
        if hasattr(self, "_metro_countin_lbl"):
            self._metro_countin_lbl.setText(f"Count-in {len(grouping)}/{len(grouping)} — starting…")
        self._update_countin_hint()
        self._reschedule_countin_lead_in()

    def _advance_countin(self, grouping: tuple[int, ...]) -> None:
        """Count one subdivision and arm the lead-in when the bar is complete."""
        if self._metronome_playing or self._metro_countin_pending:
            return
        if grouping != self._metro_countin_grouping:
            self._metro_countin_grouping = grouping
            self._metro_countin_presses = 0
        target = len(grouping)
        if target <= 0:
            return
        self._metro_countin_presses += 1
        if self._metro_countin_presses >= target:
            self._arm_countin_lead_in(grouping)
        else:
            if hasattr(self, "_metro_countin_lbl"):
                self._metro_countin_lbl.setText(f"Count-in {self._metro_countin_presses}/{target}")
            self._update_countin_hint()

    def _reschedule_countin_lead_in(self) -> None:
        """(Re)arm the lead-in from the original last tap using the current tempo."""
        if not self._metro_countin_pending or self._metronome_playing:
            return
        remaining = self._metro_countin_last_tap + self._countin_lead_in_seconds() - time.perf_counter()
        if self._metro_countin_lead_timer is not None:
            self._metro_countin_lead_timer.stop()
            self._metro_countin_lead_timer.deleteLater()
            self._metro_countin_lead_timer = None
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._on_countin_lead_in_timeout)
        self._metro_countin_lead_timer = timer
        timer.start(max(0, int(round(max(0.0, remaining) * 1000))))

    def _on_countin_lead_in_timeout(self) -> None:
        timer = self._metro_countin_lead_timer
        self._metro_countin_lead_timer = None
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        if self._metronome_playing:
            return
        self._set_metronome_playing(True)

    def _handle_space_count_in(self) -> None:
        """MANUAL: SPACE counts subdivisions; auto-start after the last tap.

        The metronome deliberately waits one beat group after the final tap so
        the first click is the next downbeat, not coincident with that tap.
        The top TAP TEMPO button uses the same counter and lead-in.
        """
        self._advance_countin(self._current_grouping)

    def closeEvent(self, event) -> None:
        self._poll_timer.stop()
        self._cancel_countin_lead_in()
        self._coordinator.detach_midi_source()
        self._engine.close_stream()
        super().closeEvent(event)
    def _apply_modern_theme(self) -> None:
        self.setStyleSheet(
            f"""
            QMainWindow, QWidget {{
                background-color: {BG};
                color: {TEXT};
                font-family: "Segoe UI", sans-serif;
            }}
            #TransportBar {{
                background-color: {SURFACE};
                border: 1px solid {BORDER};
                border-bottom: 2px solid #0A0A0A;
                border-radius: 8px;
            }}
            #LcdWell {{
                background-color: {WELL};
                border: 1px solid #111111;
                border-radius: 6px;
            }}
            #ChannelStrip {{
                background-color: {SURFACE_ALT};
                border: 1px solid {BORDER};
                border-radius: 6px;
            }}
            #MetroRow {{
                background-color: {SURFACE};
                border: 1px solid {BORDER};
                border-radius: 6px;
            }}
            QPushButton#TransportPlay {{
                background-color: #1E2E1E;
                color: {GREEN};
                border: 1px solid #161616;
                font-weight: bold;
            }}
            QPushButton#TransportPlay:hover:enabled {{
                background-color: #2A4A2A;
                color: #FFFFFF;
            }}
            QPushButton#TransportPlay:pressed {{
                background-color: #162216;
            }}
            QPushButton#TransportPlay:disabled {{
                background-color: #222222;
                color: #5A5A5A;
            }}
            #DiagTable {{
                background-color: {WELL};
                alternate-background-color: {SURFACE};
                gridline-color: {BORDER};
                border: 1px solid {BORDER};
                border-radius: 4px;
                selection-background-color: {ORANGE};
                selection-color: #0A0A0A;
            }}
            #DiagTable::item {{
                padding: 4px 8px;
                border: none;
            }}
            #DiagTable::item:alternate {{
                background-color: {SURFACE};
            }}
            QTabWidget::pane {{
                border: 1px solid {BORDER};
                background-color: {BG};
                border-radius: 6px;
            }}
            QTabBar::tab {{
                background-color: {SURFACE};
                color: {TEXT_DIM};
                border: 1px solid {BORDER};
                border-bottom: none;
                padding: 8px 22px;
                margin-right: 4px;
                font-weight: bold;
                font-size: 9pt;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
            }}
            QTabBar::tab:selected {{
                background-color: {SURFACE_ALT};
                color: {ORANGE};
                border-top: 2px solid {ORANGE};
            }}
            QTabBar::tab:hover:!selected {{
                background-color: {BORDER};
                color: {TEXT};
            }}
            QGroupBox {{
                background-color: {SURFACE};
                border: 1px solid {BORDER};
                border-top: 2px solid {BORDER_LIGHT};
                border-radius: 6px;
                margin-top: 14px;
                padding: 10px 10px 10px 10px;
                font-weight: bold;
                color: {TEXT};
                font-size: 9pt;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 8px;
                color: {TEXT};
            }}
            QPushButton {{
                background-color: #2A2A2A;
                color: {TEXT};
                border: 1px solid #161616;
                border-radius: 5px;
                padding: 6px 14px;
                font-weight: 600;
                font-size: 9pt;
            }}
            QPushButton:hover {{
                background-color: #3A3A3A;
                border-color: {CYAN};
            }}
            QPushButton:pressed {{
                background-color: #1E1E1E;
            }}
            QPushButton:disabled {{
                background-color: #222222;
                color: #A9AEB6;
            }}
            QPushButton#PlayButton {{
                background-color: #1E2E1E;
                color: {GREEN};
                border: 1px solid #161616;
            }}
            QPushButton#PlayButton:hover:enabled {{
                background-color: #2A4A2A;
                color: #FFFFFF;
            }}
            QPushButton#AccentToggle {{
                background-color: #2A2A2A;
                color: {TEXT_DIM};
                padding: 5px 10px;
                font-size: 8.5pt;
                border-radius: 4px;
            }}
            QPushButton#AccentToggle:checked {{
                background-color: {ORANGE};
                color: #0A0A0A;
                border: 1px solid #FFAA88;
            }}
            QPushButton#TimeSigPreset {{
                background-color: #2A2A2A;
                color: {TEXT};
                padding: 4px 10px;
                font-size: 10pt;
                font-weight: 600;
                border-radius: 4px;
                border: 1px solid #161616;
                min-width: 44px;
            }}
            QPushButton#TimeSigPreset:checked {{
                background-color: {ORANGE};
                color: #0A0A0A;
                border: 1px solid #FFAA88;
            }}
            QPushButton#TimeSigPreset:hover:!checked {{
                background-color: #3A3A3A;
                color: {TEXT};
                border-color: {BORDER_LIGHT};
            }}
            QPushButton#TempoStep {{
                background-color: #2A2A2A;
                color: {ORANGE};
                border: 1px solid #161616;
                border-radius: 4px;
                font-size: 12pt;
                font-weight: bold;
                padding: 0;
            }}
            QPushButton#TempoStep:hover {{
                background-color: #3A3A3A;
                border-color: {ORANGE};
                color: {TEXT};
            }}
            QPushButton#TempoStep:pressed {{
                background-color: #1E1E1E;
            }}
            QComboBox, QLineEdit, QSpinBox {{
                background-color: {WELL};
                border: 1px solid #121212;
                border-radius: 5px;
                padding: 5px 10px;
                color: {TEXT};
                font-size: 9pt;
            }}
            QComboBox:hover, QLineEdit:hover, QSpinBox:hover {{
                border-color: {BORDER_LIGHT};
            }}
            QComboBox QAbstractItemView {{
                background-color: #161616;
                color: {TEXT};
                selection-background-color: {ORANGE};
                selection-color: #0A0A0A;
            }}
            QCheckBox {{
                color: {TEXT};
                spacing: 8px;
                font-size: 9pt;
            }}
            QCheckBox::indicator {{
                width: 16px;
                height: 16px;
                background-color: {WELL};
                border: 1px solid {BORDER_LIGHT};
                border-radius: 3px;
            }}
            QCheckBox::indicator:checked {{
                background-color: {ORANGE};
                border-color: {ORANGE};
            }}
            """
        )