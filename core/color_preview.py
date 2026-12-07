"""
Fast CPU Lumetri Color & Vignette preview for the Qt widgets.

Uses the exact same canonical pipeline as `core/color_lut.py` (which generates
the `.cube` LUT for FFmpeg `lut3d`), keeping preview <-> export tightly matched
with zero third-party dependencies:
  1. Tonal transfer (1D LUT via `bytearray.translate`)
  2. Saturation (fast Qt C++ `Format_Grayscale8` + `QPainter` blend for 0..100%,
     or downscaled pixel boost for 101..200%)
  3. Temperature + RGB/Master Curves (combined 1D LUT via `bytearray.translate`)
  4. Vignette (Qt `QRadialGradient` overlay drawn in `paint_vignette`)
"""

from __future__ import annotations

import math

from PyQt6.QtCore import QPointF, QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QRadialGradient

from core.color_lut import (
    _safe_float,
    build_combined_1d_luts256,
    build_post_sat_luts256,
    build_tonal_lut256,
    color_grade_signature,
    vignette_angle_rad,
)

_IDENTITY_LUT = bytes(range(256))


def _apply_1d_luts_inplace(img: QImage, lut_b: bytes, lut_g: bytes, lut_r: bytes) -> None:
    if lut_b == _IDENTITY_LUT and lut_g == _IDENTITY_LUT and lut_r == _IDENTITY_LUT:
        return
    ptr = img.bits()
    ptr.setsize(img.sizeInBytes())
    buf = memoryview(ptr)
    try:
        raw = bytearray(buf)
        if lut_b != _IDENTITY_LUT:
            raw[0::4] = raw[0::4].translate(lut_b)
        if lut_g != _IDENTITY_LUT:
            raw[1::4] = raw[1::4].translate(lut_g)
        if lut_r != _IDENTITY_LUT:
            raw[2::4] = raw[2::4].translate(lut_r)
        buf[:] = raw
    finally:
        buf.release()


def _apply_oversat_inplace(img: QImage, sat: float) -> None:
    """Boost saturation (sat > 1.0) preserving alpha. Runs on preview-sized image."""
    ptr = img.bits()
    ptr.setsize(img.sizeInBytes())
    buf = memoryview(ptr)
    try:
        raw = bytearray(buf)
        n = len(raw)
        # Process ARGB32 little-endian bytes: B, G, R, A
        for i in range(0, n, 4):
            b = raw[i]
            g = raw[i + 1]
            r = raw[i + 2]
            luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
            nr = int(luma + (r - luma) * sat + 0.5)
            ng = int(luma + (g - luma) * sat + 0.5)
            nb = int(luma + (b - luma) * sat + 0.5)
            raw[i] = 0 if nb < 0 else (255 if nb > 255 else nb)
            raw[i + 1] = 0 if ng < 0 else (255 if ng > 255 else ng)
            raw[i + 2] = 0 if nr < 0 else (255 if nr > 255 else nr)
        buf[:] = raw
    finally:
        buf.release()


def grade_qimage(src: QImage, cg, *, max_dim: int = 0) -> QImage:
    """
    Return a NEW Lumetri-graded QImage (steps 1-4; vignette is painted via
    `paint_vignette`). Returns `src` unchanged if `cg` is inactive or only has
    vignette. If `max_dim > 0`, downscales large sources first for smooth
    interactive slider drags.
    """
    if src is None or src.isNull() or cg is None or not getattr(cg, "enabled", False):
        return src

    sat_pct = _safe_float(getattr(cg, "saturation", 100.0), 100.0, 0.0, 200.0)
    sat = sat_pct / 100.0
    sat_active = abs(sat - 1.0) > 1e-4

    if not sat_active:
        lut_b, lut_g, lut_r = build_combined_1d_luts256(cg)
        if lut_b == _IDENTITY_LUT and lut_g == _IDENTITY_LUT and lut_r == _IDENTITY_LUT:
            return src
        work = src
        if max_dim > 0 and max(work.width(), work.height()) > max_dim:
            work = work.scaled(
                max_dim,
                max_dim,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
        img = work.convertToFormat(QImage.Format.Format_ARGB32).copy()
        try:
            _apply_1d_luts_inplace(img, lut_b, lut_g, lut_r)
        except Exception:
            return src
        return img

    # Saturation active: detach & optionally downscale for interactive speed
    work = src
    if sat > 1.0:
        eff_max = min(max_dim, 640) if max_dim > 0 else 640
    else:
        eff_max = max_dim
    if eff_max > 0 and max(work.width(), work.height()) > eff_max:
        work = work.scaled(
            eff_max,
            eff_max,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
    img = work.convertToFormat(QImage.Format.Format_ARGB32).copy()

    try:
        # Step 1: Tonal LUT
        tonal = build_tonal_lut256(cg)
        if tonal != _IDENTITY_LUT:
            _apply_1d_luts_inplace(img, tonal, tonal, tonal)

        # Step 2: Saturation
        if sat <= 1.0:
            # Fast C++ SIMD path via Qt Grayscale8 + alpha-preserving blend.
            # Flatten alpha to 255 before SourceOver blend so translucent pixels
            # compute the exact (1 - sat) * gray + sat * orig mix, then restore alpha.
            has_alpha = src.hasAlphaChannel()
            saved_alpha = None
            if has_alpha:
                ptr = img.bits()
                ptr.setsize(img.sizeInBytes())
                mv = memoryview(ptr)
                try:
                    raw = bytearray(mv)
                    saved_alpha = bytes(raw[3::4])
                    raw[3::4] = b"\xff" * len(saved_alpha)
                    mv[:] = raw
                finally:
                    mv.release()

            gray = img.convertToFormat(QImage.Format.Format_Grayscale8).convertToFormat(
                QImage.Format.Format_ARGB32
            )
            if sat <= 1e-4:
                img = gray
            else:
                p = QPainter(img)
                p.setOpacity(1.0 - sat)
                p.drawImage(0, 0, gray)
                p.end()

            if has_alpha and saved_alpha is not None:
                ptr = img.bits()
                ptr.setsize(img.sizeInBytes())
                mv = memoryview(ptr)
                try:
                    raw = bytearray(mv)
                    raw[3::4] = saved_alpha
                    mv[:] = raw
                finally:
                    mv.release()
        else:
            _apply_oversat_inplace(img, sat)

        # Steps 3 & 4: Temperature + Curves
        pb, pg, pr = build_post_sat_luts256(cg)
        _apply_1d_luts_inplace(img, pb, pg, pr)
    except Exception:
        return src

    return img


def paint_vignette(painter: QPainter, rect: QRect | QRectF, cg) -> None:
    """Draw a smooth radial edge-darkening vignette inside `rect`."""
    if cg is None or not getattr(cg, "enabled", False):
        return
    amt = _safe_float(getattr(cg, "vignette_amount", 0.0), 0.0, 0.0, 100.0)
    if amt <= 0.01:
        return
    mid = _safe_float(getattr(cg, "vignette_midpoint", 50.0), 50.0, 15.0, 85.0)
    feather = _safe_float(getattr(cg, "vignette_feather", 75.0), 75.0, 15.0, 100.0)

    rf = QRectF(rect)
    if rf.width() <= 1 or rf.height() <= 1:
        return

    cx = rf.center().x()
    cy = rf.center().y()
    diag = (rf.width() ** 2 + rf.height() ** 2) ** 0.5 * 0.5
    inner_stop = max(0.05, min(0.88, (mid / 100.0) * 0.78))
    feather_span = max(0.12, (feather / 100.0) * (1.0 - inner_stop))
    outer_radius = diag * (1.0 + (1.0 - feather / 100.0) * 0.15)
    # Match FFmpeg's cos^4(angle) corner darkness
    angle = vignette_angle_rad(amt, mid, feather)
    corner_dark = 1.0 - (math.cos(angle) ** 4)
    alpha_max = max(0, min(250, int(round(corner_dark * 255.0))))

    grad = QRadialGradient(QPointF(cx, cy), outer_radius)
    grad.setColorAt(0.0, QColor(0, 0, 0, 0))
    grad.setColorAt(inner_stop, QColor(0, 0, 0, 0))
    mid_stop = min(0.98, inner_stop + feather_span * 0.55)
    grad.setColorAt(mid_stop, QColor(0, 0, 0, int(alpha_max * 0.45)))
    grad.setColorAt(1.0, QColor(0, 0, 0, alpha_max))

    painter.save()
    painter.setClipRect(rf, Qt.ClipOperation.IntersectClip)
    painter.fillRect(rf, grad)
    painter.restore()


def grade_cache_key(cg) -> tuple:
    """Cache key tuple for a `ColorGrade` (colour LUT part only)."""
    if cg is None or not getattr(cg, "enabled", False):
        return (False,)
    return (True, color_grade_signature(cg))
