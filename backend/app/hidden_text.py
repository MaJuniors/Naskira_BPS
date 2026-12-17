"""Remove text that is in the PDF but cannot be seen on the page.

InDesign exports sometimes keep a second copy of a value set in white on a
white page (for example "Katalog: 5203029 5203029" where only one number is
visible). Both the AI and the rule checks read the text layer, so such
leftovers turned into findings ("nomor katalog tercantum dua kali") that a
reviewer cannot see. A span is treated as hidden when it is fully
transparent or drawn in a near-white colour, and nothing dark is painted
underneath it (no image, no filled shape). White text on a coloured banner,
cover photo, or table header therefore stays.
"""

from __future__ import annotations

import fitz

_LIGHT_LUMINANCE = 0.92
_DARK_FILL_LUMINANCE = 0.85


def _luminance_from_int(color: int) -> float:
    red = ((color >> 16) & 255) / 255
    green = ((color >> 8) & 255) / 255
    blue = (color & 255) / 255
    return 0.299 * red + 0.587 * green + 0.114 * blue


def _is_light_or_transparent(span: dict) -> bool:
    alpha = span.get("alpha")
    if alpha is not None and int(alpha) == 0:
        return True
    return _luminance_from_int(int(span.get("color") or 0)) >= _LIGHT_LUMINANCE


def _backdrops(page) -> list[fitz.Rect]:
    """Areas where light text can be legible: images and darker fills."""
    rects: list[fitz.Rect] = []
    try:
        rects.extend(fitz.Rect(info["bbox"]) for info in page.get_image_info())
    except Exception:
        pass
    try:
        for drawing in page.get_drawings():
            fill = drawing.get("fill")
            if fill is None or drawing.get("fill_opacity", 1) == 0:
                continue
            values = list(fill)[:3]
            if len(values) == 1:
                values = values * 3
            lum = 0.299 * values[0] + 0.587 * values[1] + 0.114 * values[2]
            if lum < _DARK_FILL_LUMINANCE:
                rects.append(fitz.Rect(drawing["rect"]))
    except Exception:
        pass
    return rects


def drop_hidden_spans(page, raw: dict) -> dict:
    """Strip invisible spans from a ``page.get_text("dict")`` result in place."""
    candidates = [
        span
        for block in raw.get("blocks", [])
        if block.get("type", 0) == 0
        for line in block.get("lines", [])
        for span in line.get("spans", [])
        if str(span.get("text") or "").strip() and _is_light_or_transparent(span)
    ]
    if not candidates:
        return raw
    backdrops = _backdrops(page)
    hidden_ids: set[int] = set()
    for span in candidates:
        rect = fitz.Rect(span.get("bbox") or (0, 0, 0, 0))
        if not any(rect.intersects(backdrop) for backdrop in backdrops):
            hidden_ids.add(id(span))
    if not hidden_ids:
        return raw
    for block in raw.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            line["spans"] = [
                span for span in line.get("spans", []) if id(span) not in hidden_ids
            ]
    return raw
