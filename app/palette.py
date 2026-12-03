"""Ableton-style session colours.

Sessions can be labelled with one of these colours. The palette order is the
order used by "sort by colour", with unlabelled sessions first.
"""

from __future__ import annotations

SESSION_COLORS = (
    ("", "Нету", ""),
    ("red", "Красный", "#ff5a5a"),
    ("orange", "Оранжевый", "#ff9d3d"),
    ("yellow", "Жёлтый", "#ffe066"),
    ("green", "Зелёный", "#54e08a"),
    ("cyan", "Голубой", "#4fd3e8"),
    ("blue", "Синий", "#5b87ff"),
    ("purple", "Фиолетовый", "#b07cff"),
    ("pink", "Розовый", "#ff7ac8"),
)

COLOR_NAMES = {key: label for key, label, _hex in SESSION_COLORS}
COLOR_HEX = {key: hexv for key, _label, hexv in SESSION_COLORS if key}
COLOR_RANK = {key: index for index, (key, _label, _hex) in enumerate(SESSION_COLORS)}


def normalize_color(value) -> str:
    """Return a known colour key or '' for "no colour"."""
    key = str(value or "").strip().lower()
    return key if key in COLOR_HEX else ""


def color_name(value) -> str:
    return COLOR_NAMES.get(normalize_color(value), COLOR_NAMES[""])
