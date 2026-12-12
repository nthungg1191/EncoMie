"""
Single-source-of-truth static Opacity Mask renderer (pure Python + Pillow, zero Qt).

Generates identical grayscale L8 alpha masks for both:
  - Live Preview compositing (1:1 WYSIWYG parity)
  - FFmpeg ``alphamerge`` / alpha-multiply export pipeline (content-hashed PNG cache)

Supports Ellipse and Rectangle shapes (with 2x supersampled anti-aliasing,
Gaussian Feather, Expansion/Contraction, and Invert), and is designed so Step 2
(Free Draw Bezier polygons/splines) plugs straight into ``render_mask_pil``.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageOps

# Reference vertical resolution for feather/expansion pixel scaling so a 12px
# feather looks visually identical across preview, 720p, 1080p, and 4K.
MASK_REF_HEIGHT = 720.0


def _mask_signature(mask: Any, width: int, height: int) -> str:
    data = mask.to_dict() if hasattr(mask, "to_dict") else dict(mask)
    raw = json.dumps({"m": data, "w": int(width), "h": int(height)}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def render_mask_pil(mask: Any, width: int, height: int, *, ref_scale: float = 1.0) -> Image.Image:
    """Render ``mask`` to an L8 (0..255) Pillow Image of exact size ``(width, height)``.

    ``ref_scale`` scales ``feather`` and ``expansion`` proportionally when rendering
    at a preview thumbnail size different from the final output resolution (e.g.
    ``preview_layer_h / target_layer_h``). At full render resolution, ``ref_scale=1.0``.
    """
    w = max(2, int(width))
    h = max(2, int(height))

    if mask is None or (hasattr(mask, "is_active") and not mask.is_active()):
        return Image.new("L", (w, h), 255)

    shape = str(getattr(mask, "shape", "ellipse") or "ellipse").lower()
    cx = max(0.0, min(1.0, float(getattr(mask, "cx", 0.5))))
    cy = max(0.0, min(1.0, float(getattr(mask, "cy", 0.5))))
    rx = max(0.02, min(1.0, float(getattr(mask, "rx", 0.42))))
    ry = max(0.02, min(1.0, float(getattr(mask, "ry", 0.42))))
    feather = max(0.0, min(500.0, float(getattr(mask, "feather", 10.0)))) * max(0.05, float(ref_scale))
    mask_opacity = max(0.0, min(100.0, float(getattr(mask, "mask_opacity", 100.0)))) / 100.0
    expansion = max(-200.0, min(200.0, float(getattr(mask, "expansion", 0.0)))) * max(0.05, float(ref_scale))
    inverted = bool(getattr(mask, "inverted", False))

    # 2x supersampling for crisp anti-aliased edges (even when feather == 0)
    ss = 2
    sw, sh = w * ss, h * ss
    canvas = Image.new("L", (sw, sh), 0)
    draw = ImageDraw.Draw(canvas)

    cx_px = cx * sw
    cy_px = cy * sh
    rx_px = max(2.0, rx * sw + expansion * ss)
    ry_px = max(2.0, ry * sh + expansion * ss)
    bbox = [cx_px - rx_px, cy_px - ry_px, cx_px + rx_px, cy_px + ry_px]

    if shape == "rect":
        draw.rectangle(bbox, fill=255)
    else:
        # Default / "ellipse"
        draw.ellipse(bbox, fill=255)

    img = canvas.resize((w, h), Image.Resampling.BILINEAR)

    if feather > 0.1:
        img = img.filter(ImageFilter.GaussianBlur(radius=feather))

    if inverted:
        img = ImageOps.invert(img)

    if mask_opacity < 0.999:
        img = img.point(lambda v: int(round(v * mask_opacity)))

    return img


def write_mask_png(mask: Any, width: int, height: int, out_dir: Path) -> Path:
    """Write a content-hashed grayscale PNG mask into ``out_dir`` (idempotent cache)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sig = _mask_signature(mask, width, height)
    out_path = out_dir / f"encomie_mask_{sig}_{int(width)}x{int(height)}.png"
    if out_path.is_file() and out_path.stat().st_size > 0:
        return out_path

    img = render_mask_pil(mask, width, height, ref_scale=1.0)
    tmp_path = out_dir / f".tmp_{os.getpid()}_{threading.get_ident()}_{sig}.png"
    img.save(str(tmp_path), format="PNG", compress_level=1)
    os.replace(tmp_path, out_path)
    return out_path
