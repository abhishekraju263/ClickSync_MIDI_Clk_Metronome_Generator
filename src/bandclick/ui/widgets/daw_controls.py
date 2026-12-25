"""
DAW controls painted with QPainter:
  - RotaryKnob: flat 1px rotary encoder with a single pointer tick, drag/wheel/double-click
  - DawFader: flat vertical channel fader with stepped dB readout and keyboard support
  - StereoLevelMeter: stepped LED peak meter (mono or stereo L/R) with peak-hold

Palette is a flat high-contrast Ableton/FL-style theme with no blur, shadows, or gradients.
"""

from __future__ import annotations

import math
from typing import Callable, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QWidget


# Flat low-CPU DAW palette
BG = "#181A1D"
PANEL = "#22252A"
SURFACE = "#22252A"
SURFACE_ALT = "#262A30"
WELL = "#141619"
BORDER = "#30343B"
BORDER_LIGHT = "#3E434B"
TEXT = "#E6E8EC"
TEXT_DIM = "#8B929E"
ORANGE = "#FF8C24"
AMBER = "#FFB020"
CYAN = "#2CC5C0"
BLUE = "#4C8DFF"
GREEN = "#3FD47A"
RED = "#FF4D4D"


def _pen(color: str, width: float = 1.0) -> QPen:
    p = QPen(QColor(color))
    p.setWidthF(width)
    p.setCapStyle(Qt.RoundCap)
    return p


class RotaryKnob(QWidget):
    """
    Flat rotary encoder: 1px track arc, 1px value arc, flat body, single pointer tick.
    Supported input: vertical drag, wheel, double-click reset, keyboard (when focused).
    """

    valueChanged = Signal(float)

    def __init__(
        self,
        label: str = "",
        minimum: float = -1.0,
        maximum: float = 1.0,
        default: float = 0.0,
        bipolar: bool = False,
        accent_color: str = CYAN,
        formatter: Optional[Callable[[float], str]] = None,
        size: Optional[tuple[int, int]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._label = label
        self._min = float(minimum)
        self._max = float(maximum)
        self._default = float(default)
        self._value = float(default)
        self._bipolar = bipolar
        self._accent_color = QColor(accent_color)
        self._formatter = formatter or (lambda v: f"{v:.2f}")

        self._dragging = False
        self._drag_start_y = 0.0
        self._drag_start_val = self._value

        knob_w, knob_h = size if size is not None else (76, 96)
        self.setFixedSize(knob_w, knob_h)
        self.setCursor(Qt.SizeVerCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip(f"{label} (Drag vertically, scroll wheel, double-click to reset)")
    def value(self) -> float:
        return self._value

    def setValue(self, val: float, emit: bool = False) -> None:
        clamped = max(self._min, min(self._max, float(val)))
        if abs(clamped - self._value) > 1e-6:
            self._value = clamped
            self.update()
            if emit:
                self.valueChanged.emit(self._value)

    def _norm(self) -> float:
        span = self._max - self._min
        return 0.0 if span <= 0.0 else (self._value - self._min) / span

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self._drag_start_y = event.position().y()
            self._drag_start_val = self._value
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            dy = self._drag_start_y - event.position().y()
            sensitivity = 140.0 if not (event.modifiers() & Qt.ShiftModifier) else 420.0
            delta = (dy / sensitivity) * (self._max - self._min)
            self.setValue(self._drag_start_val + delta, emit=True)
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
        step = (self._max - self._min) / (60.0 if event.modifiers() & Qt.ShiftModifier else 24.0)
        ticks = event.angleDelta().y() / 120.0
        self.setValue(self._value + ticks * step, emit=True)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            step = (self._max - self._min) / 60.0
            if event.modifiers() & Qt.ShiftModifier:
                step *= 4.0
            delta = step if event.key() == Qt.Key_Up else -step
            self.setValue(self._value + delta, emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        cx = w / 2.0
        cy = h / 2.0  # Center the dial strictly within the widget sub-rect.

        # Dial geometry: inset by stroke width + padding so the arc never touches
        # the widget edge (prevents top-stroke clipping on Windows DPI scaling).
        stroke = 2.2
        pad = 6.0
        inset = stroke / 2.0 + pad
        radius = min(w / 2.0, h / 2.0) - inset
        if radius < 6.0:
            radius = 6.0
        arc_rect = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)

        start_deg = 225.0
        span_deg = -270.0
        norm = self._norm()

        # Recessed track arc (flat, no gradient).
        p.setPen(_pen("#30343B", 1.5))
        p.drawArc(arc_rect, int(start_deg * 16), int(span_deg * 16))

        # Value arc: thicker, rounded caps, accent color.
        p.setPen(_pen(self._accent_color.name(), stroke))
        if self._bipolar:
            zero_norm = (0.0 - self._min) / max(1e-9, self._max - self._min)
            a0 = start_deg + zero_norm * span_deg
            a_span = (norm - zero_norm) * span_deg
            p.drawArc(arc_rect, int(a0 * 16), int(a_span * 16))
        else:
            p.drawArc(arc_rect, int(start_deg * 16), int(norm * span_deg * 16))

        # Flat body disc beneath the arcs.
        p.setPen(_pen("#30343B", 1.0))
        p.setBrush(QColor("#22252A"))
        p.drawEllipse(QPointF(cx, cy), radius - 3.0, radius - 3.0)

        # Pointer: line from center to the value position on the track.
        angle_rad = math.radians(start_deg + norm * span_deg)
        pointer_len = radius - 4.0
        nx = cx + pointer_len * math.cos(angle_rad)
        ny = cy - pointer_len * math.sin(angle_rad)
        p.setPen(_pen(TEXT, 2.0))
        p.drawLine(QPointF(cx, cy), QPointF(nx, ny))
        # Center dot.
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self._accent_color))
        p.drawEllipse(QPointF(cx, cy), 2.4, 2.4)


class DawFader(QWidget):
    """
    Flat vertical channel fader: recessed slot, level fill, flat cap, dB readout.
    Drag, wheel, double-click reset, and arrow keys (Shift = coarse) are supported.
    """

    valueChanged = Signal(float)

    def __init__(
        self,
        minimum: float = 0.0,
        maximum: float = 1.0,
        default: float = 0.8,
        accent_color: str = CYAN,
        formatter: Optional[Callable[[float], str]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._min = float(minimum)
        self._max = float(maximum)
        self._default = float(default)
        self._value = float(default)
        self._accent_color = QColor(accent_color)
        self._formatter = formatter or _linear_to_db_str
        self._dragging = False

        self.setMinimumSize(56, 150)
        self.setMaximumWidth(70)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip("Drag vertically or scroll wheel (double-click to reset)")

    def value(self) -> float:
        return self._value

    def setValue(self, val: float, emit: bool = False) -> None:
        clamped = max(self._min, min(self._max, float(val)))
        if abs(clamped - self._value) > 1e-6:
            self._value = clamped
            self.update()
            if emit:
                self.valueChanged.emit(self._value)

    def _track_bounds(self) -> tuple[float, float]:
        top = 14.0
        bottom = float(self.height()) - 32.0
        return top, max(top + 24.0, bottom)

    def _y_to_value(self, y: float) -> float:
        top, bottom = self._track_bounds()
        ratio = 1.0 - ((y - top) / (bottom - top))
        ratio = max(0.0, min(1.0, ratio))
        return self._min + ratio * (self._max - self._min)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self.setValue(self._y_to_value(event.position().y()), emit=True)
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self.setValue(self._y_to_value(event.position().y()), emit=True)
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
        step = (self._max - self._min) / 30.0
        ticks = event.angleDelta().y() / 120.0
        self.setValue(self._value + ticks * step, emit=True)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key_Up, Qt.Key_Down):
            shift = bool(event.modifiers() & Qt.ShiftModifier)
            step = (self._max - self._min) / 15.0 if shift else (self._max - self._min) / 60.0
            delta = step if key == Qt.Key_Up else -step
            self.setValue(self._value + delta, emit=True)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w = float(self.width())
        cx = w / 2.0
        top, bottom = self._track_bounds()
        track_h = bottom - top

        span = max(1e-9, self._max - self._min)
        norm = (self._value - self._min) / span
        thumb_y = bottom - norm * track_h

        # Side ticks
        p.setPen(_pen("#30343B", 1.0))
        for i in range(9):
            ty = top + (i / 8.0) * track_h
            tick_len = 6.0 if i % 2 == 0 else 3.0
            p.drawLine(QPointF(cx - 14.0, ty), QPointF(cx - 14.0 + tick_len, ty))
            p.drawLine(QPointF(cx + 14.0 - tick_len, ty), QPointF(cx + 14.0, ty))

        # Recessed slot
        slot_rect = QRectF(cx - 3.0, top, 6.0, track_h)
        p.setPen(_pen("#111111", 1.0))
        p.setBrush(QColor(WELL))
        p.drawRoundedRect(slot_rect, 2.0, 2.0)

        # Level fill
        fill_rect = QRectF(cx - 2.0, thumb_y, 4.0, bottom - thumb_y)
        p.setPen(Qt.NoPen)
        p.setBrush(self._accent_color)
        p.drawRoundedRect(fill_rect, 1.5, 1.5)

        # Flat cap
        cap_w = 28.0
        cap_h = 14.0
        cap_rect = QRectF(cx - cap_w / 2.0, thumb_y - cap_h / 2.0, cap_w, cap_h)
        p.setPen(_pen("#111111", 1.0))
        p.setBrush(QColor("#2A2E34"))
        p.drawRoundedRect(cap_rect, 3.0, 3.0)
        p.setPen(_pen("#FFFFFF", 1.0))
        p.drawLine(QPointF(cx - 10.0, thumb_y), QPointF(cx + 10.0, thumb_y))

        # Value readout below
        p.setPen(QColor(TEXT))
        p.setFont(QFont("Consolas", 8.5))
        p.drawText(QRectF(0, bottom + 6.0, w, 16.0), Qt.AlignCenter, self._formatter(self._value))


class StereoLevelMeter(QWidget):
    """
    Stepped LED peak meter (mono or stereo L/R) calibrated dBFS (-48 to 0),
    with peak-hold. Painted as discrete blocks, no gradients or glow.
    """

    def __init__(
        self,
        stereo: bool = True,
        segments: int = 20,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._stereo = stereo
        self._segments = segments
        self._level_l = 0.0
        self._level_r = 0.0
        self._hold_l = 0.0
        self._hold_r = 0.0
        self._hold_ticks_l = 0
        self._hold_ticks_r = 0

        width = 38 if stereo else 18
        self.setMinimumSize(width, 140)
        self.setMaximumWidth(width + 8)

    def set_levels(self, left: float, right: Optional[float] = None) -> None:
        l_val = max(0.0, min(1.0, float(left)))
        r_val = l_val if right is None else max(0.0, min(1.0, float(right)))

        self._level_l = l_val
        self._level_r = r_val

        if l_val >= self._hold_l:
            self._hold_l = l_val
            self._hold_ticks_l = 20
        elif self._hold_ticks_l > 0:
            self._hold_ticks_l -= 1
        else:
            self._hold_l *= 0.90

        if r_val >= self._hold_r:
            self._hold_r = r_val
            self._hold_ticks_r = 20
        elif self._hold_ticks_r > 0:
            self._hold_ticks_r -= 1
        else:
            self._hold_r *= 0.90

        self.update()

    @staticmethod
    def _linear_to_meter_ratio(amp: float) -> float:
        if amp <= 1e-4:
            return 0.0
        db = 20.0 * math.log10(amp)
        return max(0.0, min(1.0, (db + 48.0) / 48.0))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)

        w = self.width()
        h = self.height()
        p.fillRect(0, 0, w, h, QColor(WELL))
        p.setPen(_pen("#111111", 1.0))
        p.drawRect(0, 0, w - 1, h - 1)

        pad = 3
        inner_h = h - 2 * pad
        if self._stereo:
            bar_w = (w - 3 * pad) // 2
            self._draw_bar(p, pad, pad, bar_w, inner_h, self._level_l, self._hold_l)
            self._draw_bar(p, pad * 2 + bar_w, pad, bar_w, inner_h, self._level_r, self._hold_r)
        else:
            bar_w = w - 2 * pad
            self._draw_bar(p, pad, pad, bar_w, inner_h, self._level_l, self._hold_l)

    def _draw_bar(
        self,
        p: QPainter,
        x: int,
        y: int,
        w: int,
        h: int,
        level: float,
        hold: float,
    ) -> None:
        ratio = self._linear_to_meter_ratio(level)
        hold_ratio = self._linear_to_meter_ratio(hold)
        lit_segs = int(round(ratio * self._segments))
        hold_seg = int(round(hold_ratio * self._segments)) - 1

        gap = 2
        seg_h = max(2.0, (h - (self._segments - 1) * gap) / float(self._segments))

        for s in range(self._segments):
            frac = (s + 1) / float(self._segments)
            if frac > 0.90:
                on_color = QColor(RED)
                off_color = QColor("#2A1A1A")
            elif frac > 0.72:
                on_color = QColor(AMBER)
                off_color = QColor("#2A2212")
            else:
                on_color = QColor(GREEN)
                off_color = QColor("#162419")

            sy = y + h - (s + 1) * seg_h - s * gap
            is_lit = (s < lit_segs) or (s == hold_seg and hold_ratio > 0.02)

            p.fillRect(QRectF(x, sy, w, seg_h), on_color if is_lit else off_color)


def _linear_to_db_str(gain: float) -> str:
    if gain <= 0.001:
        return "-inf dB"
    db = 20.0 * math.log10(gain)
    return f"{db:+.1f} dB"