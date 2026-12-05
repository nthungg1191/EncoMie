"""
Approximate Curves preview for the Qt widgets.

FFmpeg's `curves` filter does the real thing at render time
(video_processor._build_color_filter). This applies the same monotone-cubic
curve LUTs to a QImage the caller has already scaled to preview size (and
should cache). Dependency-free: one pass over the pixel buffer.
"""
from PyQt6.QtGui import QImage

_IDENTITY_LUT = bytes(range(256))


def grade_qimage(src: QImage, cg) -> QImage:
    """Return a NEW curve-adjusted image. Returns `src` unchanged if inactive."""
    if src is None or src.isNull() or cg is None or not getattr(cg, "is_active", lambda: False)():
        return src

    from core.curves import lut256
    lm = lut256(cg.curve_m)
    lr = lut256(cg.curve_r)
    lg = lut256(cg.curve_g)
    lb = lut256(cg.curve_b)
    # Per-channel curve first, then master on top, matching ffmpeg `curves`.
    lut_b = bytes(lm[lb[v]] for v in range(256))
    lut_g = bytes(lm[lg[v]] for v in range(256))
    lut_r = bytes(lm[lr[v]] for v in range(256))
    if lut_b == _IDENTITY_LUT and lut_g == _IDENTITY_LUT and lut_r == _IDENTITY_LUT:
        return src

    # .copy() forces a detached, contiguous buffer we own outright: without it
    # convertToFormat can hand back a view that still shares memory with the
    # cached keyed/blurred layer image, and mutating it in place corrupts that
    # shared source (streaky colour garbage that compounds every repaint).
    img = src.convertToFormat(QImage.Format.Format_ARGB32).copy()

    try:
        ptr = img.bits()
        ptr.setsize(img.sizeInBytes())
        buf = memoryview(ptr)
    except Exception:
        return src

    # ARGB32 little-endian byte order per pixel: B, G, R, A (32-bit aligned rows).
    # C-speed channel-slice translate keeps alpha (raw[3::4]) untouched.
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

    return img
