"""Адаптивная цветовая система.

Пользователь выбирает один базовый цвет — цвет фона окна. Все остальные слои
интерфейса (шапка, кнопки, поля, карточки предметов, обводки, текст, акцент)
вычисляются из него по относительной яркости (WCAG) так, чтобы текст всегда
читался (контраст не ниже 4.5:1).

Правило слоёв:
  * тёмный фон  -> шапка, кнопки, поля и карточки чуть ТЕМНЕЕ фона;
  * светлый фон -> они чуть СВЕТЛЕЕ фона;
  * обводки идут в противоположную сторону, чтобы слои были видны;
  * если слой слился бы с фоном (например, чисто чёрный фон), он сдвигается
    в другую сторону.
"""
import colorsys
import os
import re

import config

_PATH = os.path.join(config.BASE_DIR, "theme.txt")

# (ключ, русское название, английское название, цвет фона)
PRESETS = [
    ("black", "Чёрный", "Black", "#0b0b0d"),
    ("purple", "Фиолетовый", "Purple", "#2a1d4a"),
    ("gray", "Серый", "Gray", "#2b2d31"),
    ("teal", "Бирюзовый", "Teal", "#0f3f42"),
    ("white", "Белый", "White", "#f3f4f6"),
]
DEFAULT_BASE = "#2b2d31"

_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
_BLACK, _WHITE = "#000000", "#ffffff"
_MIN_TEXT_CONTRAST = 4.5


# ------------------------------------------------------------------ цвет
def normalize(color, fallback=DEFAULT_BASE):
    """'#RRGGBB' в нижнем регистре или fallback, если цвет некорректный."""
    m = _HEX.match(str(color).strip())
    return "#" + m.group(1).lower() if m else fallback


def to_rgb(color):
    c = normalize(color)
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def to_hex(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(v))) for v in rgb)


def luminance(color):
    """Относительная яркость по WCAG (0 — чёрный, 1 — белый)."""
    def lin(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(v) for v in to_rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def mix(a, b, t):
    """Смешивание: t=0 -> a, t=1 -> b."""
    ra, rb = to_rgb(a), to_rgb(b)
    return to_hex(tuple(x + (y - x) * t for x, y in zip(ra, rb)))


def is_dark(color):
    return contrast(color, _WHITE) > contrast(color, _BLACK)


def readable_on(bg, *candidates):
    """Лучший по контрасту цвет текста из кандидатов (по умолчанию светлый/тёмный)."""
    cands = candidates or ("#f2f2f2", "#141414")
    return max(cands, key=lambda c: contrast(c, bg))


def ensure_contrast(fg, backgrounds, ratio=_MIN_TEXT_CONTRAST, toward=None):
    """Сдвигает fg (к белому или чёрному) пока контраст с каждым фоном не станет >= ratio."""
    bgs = [backgrounds] if isinstance(backgrounds, str) else list(backgrounds)
    if toward is None:
        toward = _WHITE if all(is_dark(b) for b in bgs) else _BLACK
    color = normalize(fg)
    for _ in range(20):
        if min(contrast(color, b) for b in bgs) >= ratio:
            return color
        color = mix(color, toward, 0.12)
    return toward


def _hsl(color):
    r, g, b = (v / 255 for v in to_rgb(color))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return h, s, l


def _from_hsl(h, s, l):
    return to_hex(tuple(v * 255 for v in colorsys.hls_to_rgb(h, l, s)))


def _layer(bg, amount, toward, opposite):
    """Слой, смещённый от фона к toward; если слился с фоном — слегка к opposite."""
    color = mix(bg, toward, amount)
    if contrast(color, bg) < 1.07:                       # заметной разницы нет
        color = mix(bg, opposite, 0.07 + 0.09 * amount)  # небольшой сдвиг в другую сторону
    return color


# --------------------------------------------------------------- палитра
def build_palette(base):
    """Все цвета интерфейса, вычисленные из базового цвета фона."""
    bg = normalize(base)
    dark = is_dark(bg)
    toward, opposite = (_BLACK, _WHITE) if dark else (_WHITE, _BLACK)

    card = _layer(bg, 0.28, toward, opposite)          # шапка
    button = _layer(bg, 0.20, toward, opposite)
    field = _layer(bg, 0.32, toward, opposite)         # поля ввода и вывода
    item_card = _layer(bg, 0.55, toward, opposite)     # карточки предметов
    border = mix(bg, opposite, 0.22)
    for step in range(8):                                  # обводка всегда заметна
        if contrast(border, bg) >= 1.25:
            break
        border = mix(bg, opposite, 0.22 + 0.06 * (step + 1))
    layers = [bg, card, button, field, item_card]

    # Текст читается на любом из слоёв
    text = readable_on(field)
    if min(contrast(text, c) for c in layers) < _MIN_TEXT_CONTRAST:
        text = ensure_contrast(text, layers)
    if min(contrast(text, c) for c in layers) < _MIN_TEXT_CONTRAST:
        text = _WHITE if dark else _BLACK
    muted = ensure_contrast(mix(text, field, 0.40), [field, item_card, card])

    # Акцент берёт оттенок фона; у серого/чёрного — спокойный синий
    h, s, _l = _hsl(bg)
    if s < 0.15:
        h, s = 0.58, 0.55
    else:
        s = min(0.75, max(0.45, s))
    lightness = 0.42 if dark else 0.62
    accent = _from_hsl(h, s, lightness)
    for _ in range(30):                                  # на акценте текст тоже читается
        if contrast(text, accent) >= _MIN_TEXT_CONTRAST:
            break
        lightness += -0.03 if dark else 0.03
        accent = _from_hsl(h, s, max(0.0, min(1.0, lightness)))
    accent_hover = mix(accent, opposite, 0.12)

    worst = [field, item_card, card]
    return {
        "dark": dark,
        "bg": bg, "card": card, "button": button,
        "button_hover": mix(button, opposite, 0.10),
        "button_border": mix(accent, bg, 0.45),
        "field": field, "item_card": item_card, "border": border,
        "text": text, "muted": muted,
        "accent": accent, "accent_hover": accent_hover,
        "track": mix(bg, opposite, 0.25),
        "knob": mix(text, bg, 0.20), "knob_hover": text,
        "head": text,
        "ok": ensure_contrast("#46c36b", worst),
        "warn": ensure_contrast("#f2a33a", worst),
        "err": ensure_contrast("#ef5350", worst),
        "link": ensure_contrast("#4da6ff", worst),
        "badge_bg": accent, "badge_fg": text,
    }


# ------------------------------------------------------------ сохранение
def load_base():
    try:
        with open(_PATH, encoding="utf-8") as f:
            return normalize(f.read())
    except OSError:
        return DEFAULT_BASE


def save_base(color):
    try:
        with open(_PATH, "w", encoding="utf-8") as f:
            f.write(normalize(color))
    except OSError:
        pass
