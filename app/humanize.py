"""Helpers that make automated page interaction look human.

Text is typed in small pieces with randomised delays, occasional short
"thinking" pauses and faster bursts. Short prompts are typed character by
character; huge transcripts are split into larger pieces so a request does not
take many minutes, but the timing is still irregular.

Mouse clicks follow a curved, randomly accelerated path (with optional
overshoot and a corrective submovement) and always finish exactly on the
requested point before the button is pressed.
"""

from __future__ import annotations

import math
import random


# --------------------------------------------------------------------- typing
def typing_chunks(text: str) -> list[str]:
    """Split text into pieces that are sent to the page one by one.

    Up to ~900 characters are typed one character at a time (a typical chat
    message). Longer prompts, such as a full transcript, start with a human
    prefix and then go in a bounded number of larger pieces so the request
    does not take many minutes.
    """
    length = len(text)
    if length <= 0:
        return []
    if length <= 900:
        return list(text)

    head = min(320, length)
    rest = text[head:]
    max_chunks = 45
    size = max(8, (len(rest) + max_chunks - 1) // max_chunks)
    chunks = list(text[:head])
    chunks.extend(rest[i : i + size] for i in range(0, len(rest), size))
    return chunks


def typing_delay(index: int, chunk: str = "", total: int = 0) -> int:
    """Delay before the next piece, in milliseconds.

    A human does not type at a constant speed: most keys are quick, some are
    noticeably slower, and occasionally there is a longer pause. Punctuation,
    spaces and line breaks add small extra pauses.
    """
    size = max(1, len(chunk))
    if size <= 2:
        delay = random.randint(10, 36)
        roll = random.random()
        if roll < 0.055:
            # Short hesitation between words/letters.
            delay += random.randint(55, 170)
        elif roll < 0.010:
            # Rare "thinking" pause.
            delay += random.randint(210, 520)
        if chunk:
            char = chunk[-1]
            if char in " \t":
                delay += random.randint(3, 20)
            elif char in ".,;:!?":
                delay += random.randint(25, 80)
            elif char in "\n":
                delay += random.randint(70, 200)
            if char.isupper():
                delay += random.randint(4, 18)
    else:
        # Larger pieces emulate a paste: still irregular, never a fixed tick.
        delay = random.randint(90, 380)
        if random.random() < 0.14:
            delay += random.randint(200, 620)
    return max(6, delay)


# ---------------------------------------------------------------------- mouse
def _ease(t: float, rng: random.Random, sharpness: float) -> float:
    """Sigmoid-like ease with a randomised acceleration profile.

    ``sharpness`` changes how abruptly the hand starts and stops. The curve is
    symmetric and always returns exactly 0 at ``t=0`` and 1 at ``t=1``.
    """
    t = min(1.0, max(0.0, t))
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    p = max(1.25, sharpness)
    a = t**p
    b = (1.0 - t) ** p
    return a / (a + b)


def _arc(
    start: tuple[float, float],
    end: tuple[float, float],
    rng: random.Random,
    bend: float = 1.0,
) -> list[tuple[float, float]]:
    """A curved hand path between two points with randomised acceleration."""
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return [end]

    # A hand rarely travels in a straight line: pick two control points with
    # random side/strength so the curve bends and sometimes wobbles.
    nx, ny = -dy / dist, dx / dist
    amp1 = min(85.0, dist * 0.20) * rng.uniform(0.10, 0.80) * bend
    amp2 = min(65.0, dist * 0.16) * rng.uniform(0.08, 0.65) * bend
    side1 = rng.choice((-1.0, 1.0))
    side2 = rng.choice((-1.0, 1.0))
    c1 = (ax + dx * rng.uniform(0.22, 0.36) + nx * amp1 * side1,
          ay + dy * rng.uniform(0.22, 0.36) + ny * amp1 * side1)
    c2 = (ax + dx * rng.uniform(0.64, 0.78) + nx * amp2 * side2,
          ay + dy * rng.uniform(0.64, 0.78) + ny * amp2 * side2)

    steps = max(6, min(46, int(dist / 7.0) + rng.randint(3, 9)))
    sharpness = rng.uniform(1.35, 2.9)
    tremor = rng.uniform(0.4, 1.5) * (1.0 if dist > 40 else 0.4)
    points: list[tuple[float, float]] = []

    for i in range(steps + 1):
        t = i / steps
        u = _ease(t, rng, sharpness)
        inv = 1.0 - u
        x = (
            inv**3 * ax
            + 3.0 * inv**2 * u * c1[0]
            + 3.0 * inv * u**2 * c2[0]
            + u**3 * bx
        )
        y = (
            inv**3 * ay
            + 3.0 * inv**2 * u * c1[1]
            + 3.0 * inv * u**2 * c2[1]
            + u**3 * by
        )
        if i < steps:
            # Tremor fades out near the target so the click always lands.
            wobble = math.sin(math.pi * u) * tremor
            x += nx * rng.uniform(-wobble, wobble)
            y += ny * rng.uniform(-wobble, wobble)
        points.append((x, y))

    points[-1] = end
    return points


def _trajectory(
    start: tuple[float, float],
    end: tuple[float, float],
    rng: random.Random,
) -> list[tuple[float, float]]:
    """Build a full pointing movement: approach, overshoot, correction."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    dist = math.hypot(dx, dy)
    if dist < 2.0:
        return [end]

    point = end
    if dist > 70.0 and rng.random() < 0.7:
        # Ballistic overshoot, then a small corrective submovement.
        angle = math.atan2(dy, dx) + rng.uniform(-0.55, 0.55)
        amount = min(24.0, max(4.0, dist * rng.uniform(0.008, 0.035)))
        point = (end[0] + math.cos(angle) * amount,
                 end[1] + math.sin(angle) * amount)

    path = _arc(start, point, rng)
    if point != end:
        path.extend(_arc(point, end, rng, bend=rng.uniform(0.15, 0.55)))
    # A few tiny settling moves, ending exactly on the target.
    for _ in range(rng.randint(1, 3)):
        path.append((end[0] + rng.uniform(-1.1, 1.1),
                     end[1] + rng.uniform(-1.1, 1.1)))
    path.append(end)
    return path


def human_click(widget, point, done=None, alive=None) -> None:
    """Move the cursor like a person, then click exactly on ``point``.

    ``alive`` is an optional callable checked before every step. ``done`` is
    called once the click is finished (or if the move was cancelled).
    """
    from PyQt6.QtCore import QPoint, QTimer, Qt
    from PyQt6.QtGui import QCursor
    from PyQt6.QtTest import QTest

    rng = random.Random()

    def ok() -> bool:
        try:
            return True if alive is None else bool(alive())
        except Exception:
            return False

    def finish() -> None:
        if done is not None:
            try:
                done()
            except Exception:
                pass

    if not ok():
        return finish()

    # Start where the real cursor is when it is plausibly over the page,
    # otherwise from a random nearby spot (as if the hand just arrived).
    start = None
    try:
        local = widget.mapFromGlobal(QCursor.pos())
        rect = widget.rect()
        if (
            rect.left() - 120 <= local.x() <= rect.right() + 120
            and rect.top() - 120 <= local.y() <= rect.bottom() + 120
        ):
            start = (float(local.x()), float(local.y()))
    except Exception:
        start = None
    if start is None:
        angle = rng.uniform(0.0, math.tau)
        radius = rng.uniform(90.0, 330.0)
        start = (
            point.x() + math.cos(angle) * radius,
            point.y() + math.sin(angle) * radius * 0.6,
        )
    # Keep the starting sample inside the widget so the browser receives it.
    try:
        rect = widget.rect()
        start = (
            min(max(start[0], rect.left() + 4.0), rect.right() - 4.0),
            min(max(start[1], rect.top() + 4.0), rect.bottom() - 4.0),
        )
    except Exception:
        pass

    target = (float(point.x()), float(point.y()))
    path = _trajectory(start, target, rng)

    def settle_and_finish() -> None:
        # Small post-click drift, always away from the button.
        if ok():
            try:
                QTest.mouseMove(
                    widget,
                    QPoint(
                        int(round(target[0] + rng.uniform(-6, 6))),
                        int(round(target[1] + rng.uniform(-14, -4))),
                    ),
                )
            except Exception:
                pass
        QTimer.singleShot(rng.randint(220, 520), finish)

    def release() -> None:
        if not ok():
            return finish()
        try:
            QTest.mouseRelease(
                widget,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(int(round(target[0])), int(round(target[1]))),
            )
        except Exception:
            pass
        QTimer.singleShot(rng.randint(90, 260), settle_and_finish)

    def press() -> None:
        if not ok():
            return finish()
        try:
            QTest.mousePress(
                widget,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(int(round(target[0])), int(round(target[1]))),
            )
        except Exception:
            return finish()
        # Humans hold a button for a short but non-zero time.
        QTimer.singleShot(rng.randint(55, 150), release)

    def move_step(index: int) -> None:
        if not ok():
            return finish()
        x, y = path[index]
        try:
            QTest.mouseMove(widget, QPoint(int(round(x)), int(round(y))))
        except Exception:
            pass

        if index + 1 >= len(path):
            QTimer.singleShot(rng.randint(70, 210), press)
            return

        # Randomised inter-event interval: fast bursts, occasional pauses.
        delay = rng.randint(9, 30)
        roll = rng.random()
        if roll < 0.10:
            delay += rng.randint(35, 130)
        elif roll < 0.015:
            delay += rng.randint(150, 380)
        QTimer.singleShot(delay, lambda: move_step(index + 1))

    # Reaction time before the hand starts moving.
    QTimer.singleShot(rng.randint(140, 430), lambda: move_step(0))


# ---------------------------------------------------------------------- keys
def human_key(widget, key, done=None, alive=None) -> None:
    """Press a key with a human reaction pause and a non-zero hold time."""
    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest

    rng = random.Random()

    def ok() -> bool:
        try:
            return True if alive is None else bool(alive())
        except Exception:
            return False

    def finish() -> None:
        if done is not None:
            try:
                done()
            except Exception:
                pass

    def release() -> None:
        try:
            QTest.keyRelease(widget, key)
        except Exception:
            pass
        QTimer.singleShot(rng.randint(120, 320), finish)

    def press() -> None:
        if not ok():
            return finish()
        try:
            QTest.keyPress(widget, key)
        except Exception:
            return finish()
        QTimer.singleShot(rng.randint(55, 145), release)

    if not ok():
        return finish()
    QTimer.singleShot(rng.randint(380, 1050), press)
