"""New Year decoration: a garland above the window and falling snow.

The snow is painted on a transparent overlay that sits behind no text but
excludes the embedded browser, so the DeepSeek page stays untouched. Both
effects only live from 1 December until 31 January; on 1 February they (and
their settings switch) disappear on their own.
"""

from __future__ import annotations

import math
import random
import time
from datetime import datetime

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QWidget

# Warm New Year palette; every bulb keeps its own tint and glow.
BULBS = ("#ffb347", "#ff5c5c", "#59ff9c", "#64b5ff", "#ffe066")


def festive_season(now: datetime | None = None) -> bool:
    """True in December and January, False from 1 February."""
    today = now or datetime.now()
    return today.month in (12, 1)


class GarlandWidget(QWidget):
    """A hanging string of glowing bulbs along the very top of the window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self) -> None:
        self._phase += 0.16
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width = max(1, self.width())
        height = self.height()

        # Two sagging spans look like a real garland instead of a straight line.
        mid = width / 2.0
        path = QPainterPath(QPointF(0.0, 3.0))
        path.quadTo(QPointF(mid * 0.5, height + 4.0), QPointF(mid, 4.0))
        path.quadTo(QPointF(mid + mid * 0.5, height + 4.0), QPointF(width, 3.0))
        pen = QPen(QColor(90, 90, 90, 170))
        pen.setWidthF(1.1)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        step = 26
        count = max(6, int(width / step))
        for i in range(count + 1):
            t = i / count
            # Evaluate both halves of the quadratic spline.
            if t <= 0.5:
                u = t * 2.0
                x = (1 - u) ** 2 * 0.0 + 2 * (1 - u) * u * (mid * 0.5) + u * u * mid
                y = (1 - u) ** 2 * 3.0 + 2 * (1 - u) * u * (height + 4.0) + u * u * 4.0
            else:
                u = (t - 0.5) * 2.0
                x = (1 - u) ** 2 * mid + 2 * (1 - u) * u * (mid + mid * 0.5) + u * u * width
                y = (1 - u) ** 2 * 4.0 + 2 * (1 - u) * u * (height + 4.0) + u * u * 3.0
            color = QColor(BULBS[i % len(BULBS)])
            pulse = 0.62 + 0.38 * math.sin(self._phase + i * 0.72)
            glow = QRadialGradient(QPointF(x, y + 3.0), 7.5)
            glow.setColorAt(0.0, _alpha(color, int(120 * pulse)))
            glow.setColorAt(0.55, _alpha(color, int(46 * pulse)))
            glow.setColorAt(1.0, _alpha(color, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(x, y + 3.0), 7.5, 7.5)

            painter.setBrush(_alpha(color, int(150 + 105 * pulse)))
            painter.drawEllipse(QPointF(x, y + 3.0), 2.4, 2.7)


def _alpha(color: QColor, alpha: int) -> QColor:
    out = QColor(color)
    out.setAlpha(max(0, min(255, alpha)))
    return out


class _Flake:
    __slots__ = ("x", "y", "r", "speed", "drift", "phase", "tone")

    def __init__(self, width: int, height: int, rng: random.Random):
        self.reset(width, height, rng, first=True)

    def reset(self, width: int, height: int, rng: random.Random, first: bool = False) -> None:
        self.x = rng.uniform(0.0, max(1.0, float(width)))
        self.y = rng.uniform(0.0, max(1.0, float(height))) if first else -rng.uniform(4.0, 60.0)
        self.r = rng.uniform(0.9, 2.5)
        self.speed = rng.uniform(16.0, 52.0) * (1.0 if self.r > 1.4 else 0.75)
        self.drift = rng.uniform(6.0, 22.0)
        self.phase = rng.uniform(0.0, math.tau)
        self.tone = rng.choice((225, 235, 245, 255))


class SnowOverlay(QWidget):
    """Falling snow over the app chrome, never over the web page."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._rng = random.Random()
        self._flakes: list[_Flake] = []
        self._exclude: list[QRect] = []
        self._last = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------- geometry
    def set_exclusions(self, rects) -> None:
        self._exclude = [QRect(r) for r in rects if r is not None and not r.isEmpty()]
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._ensure_flakes()
        self._last = time.monotonic()
        self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._ensure_flakes()
        self.update()

    def _ensure_flakes(self) -> None:
        area = max(1, self.width() * self.height())
        target = max(34, min(96, int(area / 16000)))
        while len(self._flakes) < target:
            self._flakes.append(_Flake(max(1, self.width()), max(1, self.height()), self._rng))
        if len(self._flakes) > target:
            self._flakes = self._flakes[:target]

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, max(0.0, now - self._last))
        self._last = now
        height = max(1, self.height())
        for flake in self._flakes:
            flake.phase += dt * 1.4
            flake.y += flake.speed * dt
            flake.x += math.sin(flake.phase) * flake.drift * dt
            if flake.y - flake.r > height or flake.x < -12 or flake.x > self.width() + 12:
                flake.reset(max(1, self.width()), height, self._rng)
        self.update()

    # --------------------------------------------------------------- paint
    def paintEvent(self, _event) -> None:
        if not self._flakes:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        clip.addRect(QRectF(self.rect()))
        for rect in self._exclude:
            cut = QPainterPath()
            cut.addRect(QRectF(rect))
            clip = clip.subtracted(cut)
        painter.setClipPath(clip)
        painter.setPen(Qt.PenStyle.NoPen)

        for flake in self._flakes:
            base = QColor(flake.tone, flake.tone, 255)
            glow_radius = flake.r * 4.2
            glow = QRadialGradient(QPointF(flake.x, flake.y), glow_radius)
            glow.setColorAt(0.0, _alpha(base, 70))
            glow.setColorAt(0.45, _alpha(base, 26))
            glow.setColorAt(1.0, _alpha(base, 0))
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(flake.x, flake.y), glow_radius, glow_radius)

            painter.setBrush(_alpha(base, 150))
            painter.drawEllipse(QPointF(flake.x, flake.y), flake.r, flake.r)

            painter.setBrush(_alpha(QColor("#ffffff"), 200))
            painter.drawEllipse(
                QPointF(flake.x - flake.r * 0.15, flake.y - flake.r * 0.15),
                flake.r * 0.42,
                flake.r * 0.42,
            )
