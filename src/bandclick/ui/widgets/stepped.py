"""
Flat stepped widgets for the Click Sync DAW shell:
  - SteppedBar: horizontal stepped level bar (click/drag, wheel, arrow keys)
  - PhaseBar: horizontal PLL phase ruler from -2 to +2 pulses
  - BeatRuler: flat beat ruler with beat-1 top bar and current-group highlight

All widgets are painted flat with 1px borders; no gradients, shadows, or blur.
"""

from __future__ import annotations

from typing import Optional, Sequence

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from bandclick.ui.widgets.daw_controls import (
    AMBER,
    BORDER,
    CYAN,
    GREEN,
    ORANGE,
    RED,
    TEXT,
    TEXT_DIM,
    WELL,
)


def _pen(color: str, width: float = 1.0) -> QPen:
    p = QPen(QColor(color))
    p.setWidthF(width)
    p.setCapStyle(Qt.RoundCap)
    return p


class SteppedBar(QWidget):
    """Horizontal stepped level bar with 0..1 range and valueChanged signal."""

    valueChanged = Signal(float)

    def __init__(
        self,
        minimum: float = 0.0,
        maximum: float = 1.0,
        default: float = 0.8,
        accent_color: str = GREEN,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._min = float(minimum)
        self._max = float(maximum)
        self._default = float(default)
        self._value = float(default)
        self._accent_color = QColor(accent_color)
        self._dragging = False

        self.setMinimumHeight(26)
        self.setMaximumHeight(30)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip("Click/drag to set, scroll wheel to adjust, double-click to reset")

    def value(self) -> float:
        return self._value

    def setValue(self, val: float, emit: bool = False) -> None:
        clamped = max(self._min, min(self._max, float(val)))
        if abs(clamped - self._value) > 1e-6:
            self._value = clamped
            self.update()
            if emit:
                self.valueChanged.emit(self._value)

    def _value_from_x(self, x: float) -> float:
        w = max(1.0, float(self.width()))
        ratio = max(0.0, min(1.0, x / w))
        return self._min + ratio * (self._max - self._min)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self.setValue(self._value_from_x(event.position().x()), emit=True)
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self.setValue(self._value_from_x(event.position().x()), emit=True)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._dragging = False
            event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.setValue(self._default, emit=True)
            event.accept()

    def wheelEvent(self, event: QWheelEvent) -> None:
        step = (self._max - self._min) / 60.0
        ticks = event.angleDelta().y() / 120.0
        self.setValue(self._value + ticks * step, emit=True)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Left, Qt.Key_Right):
            step = (self._max - self._min) / 60.0
            if event.modifiers() & Qt.ShiftModifier:
                step *= 4.0
            delta = step if event.key() == Qt.Key_Right else -step
            self.setValue(self._value + delta, emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)

        w = float(self.width())
        h = float(self.height())
        p.fillRect(0, 0, int(w), int(h), QColor(WELL))
        p.setPen(_pen("#111111", 1.0))
        p.drawRect(0, 0, int(w) - 1, int(h) - 1)

        steps = 24
        gap = 1.0
        step_w = (w - gap * (steps - 1)) / steps
        span = max(1e-9, self._max - self._min)
        norm = (self._value - self._min) / span
        lit = int(round(norm * steps))

        for s in range(steps):
            x = s * (step_w + gap)
            frac = (s + 1) / steps
            if frac > 0.90:
                color = QColor(RED)
            elif frac > 0.72:
                color = QColor(AMBER)
            else:
                color = self._accent_color
            is_lit = s < lit
            p.fillRect(QRectF(x, 3, step_w, h - 6), color if is_lit else QColor("#1A1D21"))


class PhaseBar(QWidget):
    """Horizontal PLL phase ruler from -2 to +2 pulses, 0.25-pulse resolution."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._value = 0.0
        self.setMinimumHeight(24)
        self.setMaximumHeight(28)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def value(self) -> float:
        return self._value

    def set_value(self, value: float) -> None:
        clamped = max(-2.0, min(2.0, float(value)))
        if abs(clamped - self._value) > 1e-6:
            self._value = clamped
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)

        w = float(self.width())
        h = float(self.height())
        p.fillRect(0, 0, int(w), int(h), QColor(WELL))
        p.setPen(_pen("#111111", 1.0))
        p.drawRect(0, 0, int(w) - 1, int(h) - 1)

        steps = 17
        gap = 1.0
        step_w = (w - gap * (steps - 1)) / steps
        lit = int(round((self._value + 2.0) / 4.0 * steps))

        for s in range(steps):
            frac = (s + 1) / steps
            if frac > 0.875:
                color = QColor(RED)
            elif frac > 0.625:
                color = QColor(AMBER)
            else:
                color = QColor(GREEN)
            is_lit = s < lit
            p.fillRect(QRectF(s * (step_w + gap), 4, step_w, h - 8), color if is_lit else QColor("#1A1D21"))

        # Zero marker
        zero_x = int(w * 0.5)
        p.setPen(_pen(TEXT, 1.0))
        p.drawLine(QPointF(zero_x + 0.5, 2), QPointF(zero_x + 0.5, h - 3))


class BeatRuler(QWidget):
    """Flat beat ruler for the current bar, with a beat-1 top bar and group highlight."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._grouping: Sequence[int] = (1, 1, 1, 1)
        self._current_group = 0
        self._bar_number = 1
        self.setMinimumHeight(40)
        self.setMaximumHeight(44)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_state(
        self,
        grouping: Sequence[int],
        current_group: int,
        bar_number: int,
    ) -> None:
        self._grouping = tuple(int(g) for g in grouping)
        self._current_group = max(0, int(current_group))
        self._bar_number = max(1, int(bar_number))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)

        w = float(self.width())
        h = float(self.height())
        p.fillRect(0, 0, int(w), int(h), QColor("#1E2126"))
        p.setPen(_pen("#111111", 1.0))
        p.drawRect(0, 0, int(w) - 1, int(h) - 1)

        counts = [max(1, int(g)) for g in self._grouping]
        total = sum(counts)
        if total <= 0:
            return

        x = 2.0
        beat = 0
        for gi, count in enumerate(counts):
            cell_w = (w - 4.0) * count / total
            active = gi == self._current_group
            bg = QColor("#2B3038") if active else QColor("#22252A")
            p.fillRect(QRectF(x + 1, 10, cell_w - 2, h - 12), bg)

            # Beat-1 top bar
            if beat == 0:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(ORANGE))
                p.drawRect(QRectF(x + 1, 9, cell_w - 2, 2))

            # Group separator
            p.setPen(_pen("#141619", 1.0))
            p.drawLine(QPointF(x + cell_w - 0.5, 11), QPointF(x + cell_w - 0.5, h - 11))

            for b in range(count):
                beat_x = x + 1 + (cell_w - 2) * b / count
                cx = beat_x + (cell_w - 2) / count / 2.0
                p.setPen(QColor(TEXT if (gi == self._current_group and b == 0) else TEXT_DIM))
                p.setFont(QFont("Consolas", 8))
                p.drawText(QRectF(beat_x, 10, (cell_w - 2) / count, h - 12), Qt.AlignCenter, str(beat + 1))
                beat += 1

            x += cell_w

        # Beat-1 marker label
        p.setPen(QColor(ORANGE))
        p.setFont(QFont("Segoe UI", 7.5, QFont.Bold))
        p.drawText(QRectF(4, 1, w - 8, 9), Qt.AlignLeft | Qt.AlignVCenter, "BEAT 1")


class MidiClockActivityIndicator(QWidget):
    """Compact 62x80 header widget showing live 24-PPQN MIDI clock activity."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._is_connected = False
        self._is_simulated = False
        self._clock_interrupted = False
        self._pulse_count = 0
        self._clock_hz = 0.0
        self._last_age_ms = 9999.0
        self.setFixedSize(62, 80)
        self.setToolTip("Live 24-PPQN MIDI Clock Activity")

    def set_state(
        self,
        *,
        is_connected: bool,
        is_simulated: bool,
        clock_interrupted: bool,
        pulse_count: int,
        clock_hz: float,
        last_event_age_ms: float,
    ) -> None:
        self._is_connected = bool(is_connected)
        self._is_simulated = bool(is_simulated)
        self._clock_interrupted = bool(clock_interrupted)
        self._pulse_count = int(pulse_count)
        self._clock_hz = float(clock_hz)
        self._last_age_ms = float(last_event_age_ms)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())

        # Flat recessed well matching LcdWell
        p.setPen(_pen(BORDER, 1.0))
        p.setBrush(QColor(WELL))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 4.0, 4.0)

        active_source = self._is_connected or self._is_simulated
        pulsing = active_source and not self._clock_interrupted and (
            self._clock_hz > 0.5 or self._last_age_ms < 300.0
        )

        if self._clock_interrupted and active_source:
            accent = QColor(RED)
            status_txt = "LOST"
        elif pulsing:
            accent = QColor(ORANGE if self._is_simulated else CYAN)
            status_txt = f"{self._clock_hz:.0f}Hz" if self._clock_hz >= 1.0 else "SYNC"
        elif active_source:
            accent = QColor(GREEN if self._is_connected else AMBER)
            status_txt = "WAIT"
        else:
            accent = QColor(TEXT_DIM)
            status_txt = "OFF"

        # Top header + live pulse LED dot
        p.setPen(QColor("#C2C7CE"))
        p.setFont(QFont("Segoe UI", 7.5, QFont.Bold))
        p.drawText(QRectF(6, 5, w - 20, 12), Qt.AlignLeft | Qt.AlignVCenter, "CLK")

        led_active = pulsing and ((self._pulse_count // 3) % 2 == 0 or self._last_age_ms < 120.0)
        led_color = accent if led_active else (QColor(RED) if self._clock_interrupted and active_source else QColor("#2A2E35"))
        p.setPen(_pen("#0D0F12", 1.0))
        p.setBrush(led_color)
        p.drawEllipse(QPointF(w - 11.0, 11.0), 3.5, 3.5)

        # 4-step 24-PPQN quarter-beat pulse bars (each step = 6 MIDI clock pulses)
        active_step = (self._pulse_count // 6) % 4 if pulsing else -1
        bar_w = 9.0
        gap = 4.0
        total_bars_w = 4 * bar_w + 3 * gap
        start_x = (w - total_bars_w) / 2.0
        base_y = 56.0
        heights = (14.0, 20.0, 26.0, 32.0)

        p.setPen(Qt.NoPen)
        for idx, bh in enumerate(heights):
            bx = start_x + idx * (bar_w + gap)
            by = base_y - bh
            if idx == active_step:
                p.setBrush(accent)
            elif pulsing:
                dim_accent = QColor(accent)
                dim_accent.setAlpha(65)
                p.setBrush(dim_accent)
            elif active_source:
                p.setBrush(QColor("#282C33"))
            else:
                p.setBrush(QColor("#1E2126"))
            p.drawRoundedRect(QRectF(bx, by, bar_w, bh), 2.0, 2.0)

        # Bottom Hz / state readout
        p.setPen(accent if (pulsing or (self._clock_interrupted and active_source)) else QColor(TEXT_DIM))
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(4, 60, w - 8, 16), Qt.AlignCenter, status_txt)
