"""
Shared PyQt6 Live Preview helpers for Premiere-style Layer Opacity Masks.

Used by both ``LiveFramePreview`` (Edit Sub) and ``VideoLayoutPreview`` (Scale Video)
so preview compositing, handle hit-testing, drag math, and overlay drawing have
zero duplication and stay 1:1 WYSIWYG with ``core.mask_renderer``.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Optional

import numpy as np
from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPen

from core.mask_renderer import render_mask_pil

_MASK_IMG_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_MASK_IMG_CACHE_MAX = 24


def apply_mask_to_qimage(
    qimg: QImage,
    mask,
    *,
    source_rect: Optional[QRect] = None,
    target_layer_h: float = 720.0,
) -> QImage:
    """Multiply ``mask`` (rendered by ``core.mask_renderer``) into ``qimg``'s alpha channel.

    Accepts an optional ``source_rect`` so callers avoid calling ``qimg.copy(source_rect)``
    before the cache lookup (keeping cache hits at ~100% during repaints/hovers).
    """
    if qimg is None or qimg.isNull() or mask is None or not mask.is_active():
        return qimg.copy(source_rect) if (qimg is not None and not qimg.isNull() and source_rect is not None) else qimg

    sr_key = (
        (source_rect.x(), source_rect.y(), source_rect.width(), source_rect.height())
        if source_rect is not None
        else (0, 0, qimg.width(), qimg.height())
    )
    w, h = sr_key[2], sr_key[3]
    if w < 2 or h < 2:
        return qimg.copy(source_rect) if source_rect is not None else qimg

    m_dict = mask.to_dict() if hasattr(mask, "to_dict") else {}
    cache_key = (
        int(qimg.cacheKey()),
        sr_key,
        round(float(target_layer_h), 1),
        m_dict.get("shape"),
        m_dict.get("cx"),
        m_dict.get("cy"),
        m_dict.get("rx"),
        m_dict.get("ry"),
        m_dict.get("feather"),
        m_dict.get("mask_opacity"),
        m_dict.get("expansion"),
        m_dict.get("inverted"),
    )
    cached = _MASK_IMG_CACHE.get(cache_key)
    if cached is not None:
        _MASK_IMG_CACHE.move_to_end(cache_key)
        return cached

    sub = qimg.copy(source_rect) if source_rect is not None else qimg
    rgba = sub.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    ref_scale = float(h) / max(1.0, float(target_layer_h))
    mask_pil = render_mask_pil(mask, w, h, ref_scale=ref_scale)
    mask_arr = np.asarray(mask_pil, dtype=np.uint16)

    ptr = rgba.bits()
    ptr.setsize(rgba.sizeInBytes())
    buf = np.frombuffer(ptr, dtype=np.uint8).reshape((h, rgba.bytesPerLine()))
    pixels = buf[:, : w * 4].reshape((h, w, 4)).copy()

    # Multiply existing alpha (preserves opacity & chroma/luma key!) by grayscale mask
    alpha = pixels[:, :, 3].astype(np.uint16)
    pixels[:, :, 3] = ((alpha * mask_arr + 127) // 255).astype(np.uint8)

    out = QImage(pixels.data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
    _MASK_IMG_CACHE[cache_key] = out
    while len(_MASK_IMG_CACHE) > _MASK_IMG_CACHE_MAX:
        _MASK_IMG_CACHE.popitem(last=False)
    return out


def mask_rect_in_widget(layer_rect: QRect, mask) -> QRectF:
    """Return the mask bounding rectangle in widget coordinates inside ``layer_rect``."""
    lw = max(1.0, float(layer_rect.width()))
    lh = max(1.0, float(layer_rect.height()))
    cx = layer_rect.left() + float(getattr(mask, "cx", 0.5)) * lw
    cy = layer_rect.top() + float(getattr(mask, "cy", 0.5)) * lh
    rx = float(getattr(mask, "rx", 0.42)) * lw
    ry = float(getattr(mask, "ry", 0.42)) * lh
    return QRectF(cx - rx, cy - ry, rx * 2.0, ry * 2.0)


def _handle_points(mr: QRectF) -> dict[str, QPointF]:
    mx = mr.center().x()
    my = mr.center().y()
    return {
        "nw": mr.topLeft(),
        "n": QPointF(mx, mr.top()),
        "ne": mr.topRight(),
        "e": QPointF(mr.right(), my),
        "se": mr.bottomRight(),
        "s": QPointF(mx, mr.bottom()),
        "sw": mr.bottomLeft(),
        "w": QPointF(mr.left(), my),
    }


def hit_test_mask_handle(pos: QPoint, layer_rect: QRect, mask, hit_radius: float = 9.0) -> Optional[str]:
    """Return handle key ('nw','n','ne','e','se','s','sw','w','move') or None."""
    if layer_rect is None or layer_rect.isEmpty() or mask is None or not mask.is_active():
        return None
    mr = mask_rect_in_widget(layer_rect, mask)
    p = QPointF(pos)
    for key, pt in _handle_points(mr).items():
        if abs(p.x() - pt.x()) <= hit_radius and abs(p.y() - pt.y()) <= hit_radius:
            return key
    if mr.contains(p):
        return "move"
    return None


def cursor_for_mask_handle(handle: Optional[str]) -> Qt.CursorShape:
    if handle in ("n", "s"):
        return Qt.CursorShape.SizeVerCursor
    if handle in ("e", "w"):
        return Qt.CursorShape.SizeHorCursor
    if handle in ("nw", "se"):
        return Qt.CursorShape.SizeFDiagCursor
    if handle in ("ne", "sw"):
        return Qt.CursorShape.SizeBDiagCursor
    if handle == "move":
        return Qt.CursorShape.SizeAllCursor
    return Qt.CursorShape.ArrowCursor


def compute_dragged_mask_geometry(
    handle: str,
    dx_px: float,
    dy_px: float,
    layer_rect: QRect,
    start_geom: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Compute new normalized ``(cx, cy, rx, ry)`` from drag delta in widget pixels."""
    cx0, cy0, rx0, ry0 = start_geom
    lw = max(1.0, float(layer_rect.width()))
    lh = max(1.0, float(layer_rect.height()))
    ndx = dx_px / lw
    ndy = dy_px / lh

    if handle == "move":
        cx = max(0.0, min(1.0, cx0 + ndx))
        cy = max(0.0, min(1.0, cy0 + ndy))
        return round(cx, 4), round(cy, 4), round(rx0, 4), round(ry0, 4)

    left = cx0 - rx0
    right = cx0 + rx0
    top = cy0 - ry0
    bottom = cy0 + ry0

    if "w" in handle:
        left = min(right - 0.04, left + ndx)
    if "e" in handle:
        right = max(left + 0.04, right + ndx)
    if "n" in handle:
        top = min(bottom - 0.04, top + ndy)
    if "s" in handle:
        bottom = max(top + 0.04, bottom + ndy)

    cx = max(0.0, min(1.0, (left + right) * 0.5))
    cy = max(0.0, min(1.0, (top + bottom) * 0.5))
    rx = max(0.02, min(1.0, (right - left) * 0.5))
    ry = max(0.02, min(1.0, (bottom - top) * 0.5))
    return round(cx, 4), round(cy, 4), round(rx, 4), round(ry, 4)


def draw_mask_overlay(painter: QPainter, layer_rect: QRect, mask) -> None:
    """Draw interactive Premiere-style mask outline and 8 resize handles on Preview."""
    if layer_rect is None or layer_rect.isEmpty() or mask is None or not mask.is_active():
        return
    mr = mask_rect_in_widget(layer_rect, mask)
    shape = str(getattr(mask, "shape", "ellipse") or "ellipse").lower()

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setOpacity(1.0)

    # Outer dark halo + inner cyan dashed outline for crisp contrast on any video
    halo_pen = QPen(QColor(0, 0, 0, 170), 3.0)
    outline_pen = QPen(QColor("#38bdf8"), 1.6, Qt.PenStyle.DashLine)
    for pen in (halo_pen, outline_pen):
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if shape == "rect":
            painter.drawRect(mr)
        else:
            painter.drawEllipse(mr)

    # Subtle bounding box for ellipse so corner handles feel grounded
    if shape != "rect":
        painter.setPen(QPen(QColor(56, 189, 248, 90), 1.0, Qt.PenStyle.DotLine))
        painter.drawRect(mr)

    # 8 resize handles
    painter.setPen(QPen(QColor("#0f172a"), 1.2))
    painter.setBrush(QColor("#38bdf8"))
    for pt in _handle_points(mr).values():
        painter.drawRect(QRectF(pt.x() - 4.0, pt.y() - 4.0, 8.0, 8.0))

    # Center crosshair
    c = mr.center()
    painter.setPen(QPen(QColor("#38bdf8"), 1.2))
    painter.drawLine(QPointF(c.x() - 5, c.y()), QPointF(c.x() + 5, c.y()))
    painter.drawLine(QPointF(c.x(), c.y() - 5), QPointF(c.x(), c.y() + 5))

    painter.restore()
