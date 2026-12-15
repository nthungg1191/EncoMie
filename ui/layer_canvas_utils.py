"""Shared QImage layer effects and hit-testing utilities for preview canvases."""

from __future__ import annotations

from collections import OrderedDict

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene

_KEY_BASE_CACHE_MAX = 16
_key_base_cache: OrderedDict[int, QImage] = OrderedDict()

# Precomputed fixed-point BT.601 limited-range luma LUTs (scaled by 2^16):
# Y = 16 + int((65.481*R + 128.553*G + 24.966*B) / 255.0 + 0.5)
# Baking +16 and +0.5 rounding into _LUMA_YB removes two additions per pixel.
_LUMA_YR = tuple(int(round((65.481 / 255.0) * v * 65536)) for v in range(256))
_LUMA_YG = tuple(int(round((128.553 / 255.0) * v * 65536)) for v in range(256))
_LUMA_YB = tuple((16 << 16) + 32768 + int(round((24.966 / 255.0) * v * 65536)) for v in range(256))

_SQRT2 = 1.4142135623730951
_SQRT3 = 1.7320508075688772
_CHROMA_NORM_SCALE = 255.0 * _SQRT3
_INV_CHROMA_NORM = 1.0 / _CHROMA_NORM_SCALE
_CHROMA_UV_NORM_SCALE = 255.0 * _SQRT2
_INV_CHROMA_UV_NORM = 1.0 / _CHROMA_UV_NORM_SCALE

# Precomputed fixed-point BT.601 full-range Cb/Cr LUTs (scaled by 2^16) matching FFmpeg vf_chromakey.c:
# U = 128 + (-0.168736*R - 0.331264*G + 0.500000*B)
# V = 128 + ( 0.500000*R - 0.418688*G - 0.081312*B)
_UV_UR = tuple(int(round(-0.168736 * v * 65536)) for v in range(256))
_UV_UG = tuple(int(round(-0.331264 * v * 65536)) for v in range(256))
_UV_UB = tuple((128 << 16) + 32768 + int(round(0.500000 * v * 65536)) for v in range(256))
_UV_VR = tuple(int(round(0.500000 * v * 65536)) for v in range(256))
_UV_VG = tuple(int(round(-0.418688 * v * 65536)) for v in range(256))
_UV_VB = tuple((128 << 16) + 32768 + int(round(-0.081312 * v * 65536)) for v in range(256))


def _get_key_base_image(img: QImage) -> QImage:
    """Return a cached (<=400x400) Format_ARGB32 base image keyed by img.cacheKey()."""
    ck = img.cacheKey()
    cached = _key_base_cache.get(ck)
    if cached is not None:
        _key_base_cache.move_to_end(ck)
        return cached

    if img.width() > 400 or img.height() > 400:
        base = img.scaled(
            QSize(400, 400),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    else:
        base = img

    if base.format() != QImage.Format.Format_ARGB32:
        base = base.convertToFormat(QImage.Format.Format_ARGB32)
    elif base is img:
        base = base.copy()

    _key_base_cache[ck] = base
    while len(_key_base_cache) > _KEY_BASE_CACHE_MAX:
        _key_base_cache.popitem(last=False)
    return base


def hit_test_handle(pos: QPointF, handle_pos: QPointF, radius: float = 10.0) -> bool:
    """Return True if pointer `pos` is within `radius` pixels of `handle_pos`."""
    return (pos - handle_pos).manhattanLength() <= radius


def apply_blur(img: QImage, sigma: float) -> QImage:
    """Apply edge-clamped Gaussian blur matching FFmpeg gblur without enlarging bounds."""
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(QPixmap.fromImage(img))
    effect = QGraphicsBlurEffect()
    effect.setBlurRadius(sigma * 2.0)
    effect.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(effect)
    scene.addItem(item)
    target = QImage(img.width(), img.height(), QImage.Format.Format_ARGB32)
    target.fill(Qt.GlobalColor.transparent)
    painter = QPainter(target)
    scene.render(
        painter,
        QRectF(0, 0, img.width(), img.height()),
        QRectF(0, 0, img.width(), img.height()),
    )
    painter.end()
    return target


def apply_luma_key(img: QImage, threshold: float, tolerance: float, softness: float) -> QImage:
    """Approximate FFmpeg's lumakey filter for interactive layer previews."""
    if img.isNull():
        return img

    scaled_img = _get_key_base_image(img).copy()
    w, h = scaled_img.width(), scaled_img.height()
    bpl = scaled_img.bytesPerLine()
    try:
        ptr = scaled_img.bits()
        ptr.setsize(scaled_img.sizeInBytes())
        buf = memoryview(ptr)
    except Exception:
        return scaled_img

    # Match FFmpeg `vf_lumakey.c` on limited-range BT.601 YUV (yuva420p):
    # black/white/soft are integer thresholds in 0..255; Y = 16 + (65.481*R + 128.553*G + 24.966*B) / 255.
    white = int((threshold + tolerance) * 255.0)
    black = int((threshold - tolerance) * 255.0)
    soft = int(softness * 255.0)

    yr = _LUMA_YR
    yg = _LUMA_YG
    yb = _LUMA_YB
    row_bytes = w << 2
    data = bytearray(buf)

    if soft > 0:
        # Map each possible Y (0..255) -> 0 (keyed), d in 1..soft-1 (blend), or -1 (keep)
        alpha_lut = [-1] * 256
        for yv in range(256):
            if black <= yv <= white:
                alpha_lut[yv] = 0
            else:
                d = (black - yv) if yv < black else (yv - white)
                if d < soft:
                    alpha_lut[yv] = d

        if bpl == row_bytes:
            for i in range(0, h * bpl, 4):
                m = alpha_lut[(yr[data[i + 2]] + yg[data[i + 1]] + yb[data[i]]) >> 16]
                if m >= 0:
                    data[i + 3] = 0 if m == 0 else (data[i + 3] * m) // soft
        else:
            for row in range(0, h * bpl, bpl):
                for i in range(row, row + row_bytes, 4):
                    m = alpha_lut[(yr[data[i + 2]] + yg[data[i + 1]] + yb[data[i]]) >> 16]
                    if m >= 0:
                        data[i + 3] = 0 if m == 0 else (data[i + 3] * m) // soft
    else:
        if bpl == row_bytes:
            for i in range(0, h * bpl, 4):
                luma_y = (yr[data[i + 2]] + yg[data[i + 1]] + yb[data[i]]) >> 16
                if black <= luma_y <= white:
                    data[i + 3] = 0
        else:
            for row in range(0, h * bpl, bpl):
                for i in range(row, row + row_bytes, 4):
                    luma_y = (yr[data[i + 2]] + yg[data[i + 1]] + yb[data[i]]) >> 16
                    if black <= luma_y <= white:
                        data[i + 3] = 0

    buf[:] = data
    return scaled_img


def apply_chroma_key(
    img: QImage,
    similarity: float,
    blend: float,
    color: str,
    spill: float = 0.0,
) -> QImage:
    """Downscale and apply chroma-key + despill for interactive layer previews."""
    if img.isNull():
        return img

    scaled_img = _get_key_base_image(img).copy()
    width = scaled_img.width()
    height = scaled_img.height()
    bpl = scaled_img.bytesPerLine()
    try:
        ptr = scaled_img.bits()
        ptr.setsize(scaled_img.sizeInBytes())
        buf = memoryview(ptr)
    except Exception:
        return scaled_img

    from core.video_processor import (
        classify_chroma_key_color,
        map_chromakey_uv_params,
        parse_chroma_key_color,
    )

    tr_i, tg_i, tb_i, _ = parse_chroma_key_color(color)
    chroma_mode, spill_type = classify_chroma_key_color(color)
    sim_val = float(similarity)
    blend_val = float(blend)
    spill = max(0.0, min(1.0, float(spill or 0.0)))
    has_spill = (spill > 0.001) and (spill_type in ("green", "blue"))

    row_bytes = width << 2
    data = bytearray(buf)
    if bpl == row_bytes:
        row_ranges = ((0, height * bpl),)
    else:
        row_ranges = tuple((row, row + row_bytes) for row in range(0, height * bpl, bpl))

    # In Format_ARGB32: bytes are ordered B, G, R, A on little-endian
    if chroma_mode == "chromakey":
        # Match FFmpeg `chromakey` (BT.601 UV Euclidean distance normalized by 255*sqrt(2))
        uv_sim, uv_blend = map_chromakey_uv_params(sim_val, blend_val)
        has_blend = uv_blend > 0.001
        sim_scaled = uv_sim * _CHROMA_UV_NORM_SCALE
        sim_sq = sim_scaled * sim_scaled
        outer_scaled = (uv_sim + uv_blend) * _CHROMA_UV_NORM_SCALE
        outer_sq = outer_scaled * outer_scaled
        inv_norm = _INV_CHROMA_UV_NORM
        inv_blend = (1.0 / uv_blend) if has_blend else 0.0

        ku = (_UV_UR[tr_i] + _UV_UG[tg_i] + _UV_UB[tb_i]) >> 16
        kv = (_UV_VR[tr_i] + _UV_VG[tg_i] + _UV_VB[tb_i]) >> 16
        ur, ug, ub = _UV_UR, _UV_UG, _UV_UB
        vr, vg, vb = _UV_VR, _UV_VG, _UV_VB

        if not has_spill:
            if has_blend:
                for start, end in row_ranges:
                    for i in range(start, end, 4):
                        b = data[i]
                        g = data[i + 1]
                        r = data[i + 2]
                        du = ((ur[r] + ug[g] + ub[b]) >> 16) - ku
                        dv = ((vr[r] + vg[g] + vb[b]) >> 16) - kv
                        d2 = du * du + dv * dv
                        if d2 < sim_sq:
                            data[i + 3] = 0
                        elif d2 < outer_sq:
                            cd = (d2 ** 0.5) * inv_norm
                            alpha = int(data[i + 3] * (cd - uv_sim) * inv_blend)
                            data[i + 3] = 0 if alpha < 0 else (255 if alpha > 255 else alpha)
            else:
                for start, end in row_ranges:
                    for i in range(start, end, 4):
                        b = data[i]
                        g = data[i + 1]
                        r = data[i + 2]
                        du = ((ur[r] + ug[g] + ub[b]) >> 16) - ku
                        dv = ((vr[r] + vg[g] + vb[b]) >> 16) - kv
                        if du * du + dv * dv < sim_sq:
                            data[i + 3] = 0
        elif spill_type == "green":
            if has_blend:
                for start, end in row_ranges:
                    for i in range(start, end, 4):
                        b = data[i]
                        g = data[i + 1]
                        r = data[i + 2]
                        du = ((ur[r] + ug[g] + ub[b]) >> 16) - ku
                        dv = ((vr[r] + vg[g] + vb[b]) >> 16) - kv
                        d2 = du * du + dv * dv
                        if d2 < sim_sq:
                            data[i + 3] = 0
                            continue
                        if d2 < outer_sq:
                            cd = (d2 ** 0.5) * inv_norm
                            alpha = int(data[i + 3] * (cd - uv_sim) * inv_blend)
                            alpha = 0 if alpha < 0 else (255 if alpha > 255 else alpha)
                            data[i + 3] = alpha
                            if alpha == 0:
                                continue
                        elif data[i + 3] == 0:
                            continue
                        tg_spill = (r + b) >> 1
                        if g > tg_spill:
                            data[i + 1] = int(g - (g - tg_spill) * spill)
            else:
                for start, end in row_ranges:
                    for i in range(start, end, 4):
                        b = data[i]
                        g = data[i + 1]
                        r = data[i + 2]
                        du = ((ur[r] + ug[g] + ub[b]) >> 16) - ku
                        dv = ((vr[r] + vg[g] + vb[b]) >> 16) - kv
                        if du * du + dv * dv < sim_sq:
                            data[i + 3] = 0
                            continue
                        if data[i + 3] > 0:
                            tg_spill = (r + b) >> 1
                            if g > tg_spill:
                                data[i + 1] = int(g - (g - tg_spill) * spill)
        else:  # spill_type == "blue"
            if has_blend:
                for start, end in row_ranges:
                    for i in range(start, end, 4):
                        b = data[i]
                        g = data[i + 1]
                        r = data[i + 2]
                        du = ((ur[r] + ug[g] + ub[b]) >> 16) - ku
                        dv = ((vr[r] + vg[g] + vb[b]) >> 16) - kv
                        d2 = du * du + dv * dv
                        if d2 < sim_sq:
                            data[i + 3] = 0
                            continue
                        if d2 < outer_sq:
                            cd = (d2 ** 0.5) * inv_norm
                            alpha = int(data[i + 3] * (cd - uv_sim) * inv_blend)
                            alpha = 0 if alpha < 0 else (255 if alpha > 255 else alpha)
                            data[i + 3] = alpha
                            if alpha == 0:
                                continue
                        elif data[i + 3] == 0:
                            continue
                        tb_spill = (r + g) >> 1
                        if b > tb_spill:
                            data[i] = int(b - (b - tb_spill) * spill)
            else:
                for start, end in row_ranges:
                    for i in range(start, end, 4):
                        b = data[i]
                        g = data[i + 1]
                        r = data[i + 2]
                        du = ((ur[r] + ug[g] + ub[b]) >> 16) - ku
                        dv = ((vr[r] + vg[g] + vb[b]) >> 16) - kv
                        if du * du + dv * dv < sim_sq:
                            data[i + 3] = 0
                            continue
                        if data[i + 3] > 0:
                            tb_spill = (r + g) >> 1
                            if b > tb_spill:
                                data[i] = int(b - (b - tb_spill) * spill)
    else:
        # Match FFmpeg `colorkey` Euclidean RGB distance normalized by sqrt(3) into [0, 1]
        # (used for black/white/neutral/non-green-blue backgrounds; no green/blue despill)
        dr2 = tuple((v - tr_i) * (v - tr_i) for v in range(256))
        dg2 = tuple((v - tg_i) * (v - tg_i) for v in range(256))
        db2 = tuple((v - tb_i) * (v - tb_i) for v in range(256))
        has_blend = blend_val > 0.001
        sim_scaled = max(0.0, sim_val) * _CHROMA_NORM_SCALE
        sim_sq = sim_scaled * sim_scaled
        outer_scaled = max(0.0, sim_val + blend_val) * _CHROMA_NORM_SCALE
        outer_sq = outer_scaled * outer_scaled
        inv_norm = _INV_CHROMA_NORM
        inv_blend = (1.0 / blend_val) if has_blend else 0.0

        if has_blend:
            for start, end in row_ranges:
                for i in range(start, end, 4):
                    d2 = db2[data[i]] + dg2[data[i + 1]] + dr2[data[i + 2]]
                    if d2 < sim_sq:
                        data[i + 3] = 0
                    elif d2 < outer_sq:
                        cd = (d2 ** 0.5) * inv_norm
                        alpha = int(data[i + 3] * (cd - sim_val) * inv_blend)
                        data[i + 3] = 0 if alpha < 0 else (255 if alpha > 255 else alpha)
        else:
            for start, end in row_ranges:
                for i in range(start, end, 4):
                    d2 = db2[data[i]] + dg2[data[i + 1]] + dr2[data[i + 2]]
                    if d2 < sim_sq:
                        data[i + 3] = 0

    buf[:] = data
    return scaled_img
