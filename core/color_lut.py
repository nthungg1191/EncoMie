"""
Shared Lumetri Color (Lite) math, built-in presets, and Adobe .cube 3D LUT generator.

Single source of truth for both Qt CPU preview (`core/color_preview.py`) and
FFmpeg export (`core/video_processor.py` via `lut3d=file=...:interp=tetrahedral`
and `vignette=angle=...:eval=init`). Zero third-party dependencies.

Canonical colour pipeline order (identical in preview and .cube export):
  1. Tonal transfer (Exposure -> Shadows -> Highlights -> Contrast)
  2. Saturation (BT.709 luma mix)
  3. Temperature (per-channel R/G/B gain)
  4. RGB Curves (per-channel R/G/B PCHIP -> Master PCHIP)
  5. Vignette (radial edge darkening, applied separately after colour LUT)
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from core.curves import IDENTITY, is_identity, lut256

_IDENTITY_BYTES = bytes(range(256))


def _clamp01(v: float) -> float:
    if not math.isfinite(v):
        return 0.0
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _clamp255(v: float) -> int:
    if not math.isfinite(v):
        return 0
    iv = int(round(v))
    return 0 if iv < 0 else (255 if iv > 255 else iv)


def _safe_float(val: Any, default: float, lo: float, hi: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(fv):
        return default
    return lo if fv < lo else (hi if fv > hi else fv)


# ---------------------------------------------------------------------------
# Built-in 1-click presets
# ---------------------------------------------------------------------------

LUMETRI_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "default",
        "label": "Mặc định",
        "exposure": 0.0,
        "contrast": 0.0,
        "highlights": 0.0,
        "shadows": 0.0,
        "saturation": 100.0,
        "temperature": 0.0,
        "curve_m": [[0.0, 0.0], [1.0, 1.0]],
        "curve_r": [[0.0, 0.0], [1.0, 1.0]],
        "curve_g": [[0.0, 0.0], [1.0, 1.0]],
        "curve_b": [[0.0, 0.0], [1.0, 1.0]],
        "vignette_amount": 0.0,
        "vignette_midpoint": 50.0,
        "vignette_feather": 75.0,
    },
    {
        "id": "horror",
        "label": "U ám / Kinh dị",
        "exposure": -1.10,
        "contrast": 14.0,
        "highlights": -85.0,
        "shadows": -35.0,
        "saturation": 0.0,
        "temperature": 0.0,
        "curve_m": [[0.0, 0.0], [0.48, 0.28], [1.0, 0.52]],
        "curve_r": [[0.0, 0.0], [1.0, 1.0]],
        "curve_g": [[0.0, 0.0], [1.0, 1.0]],
        "curve_b": [[0.0, 0.0], [1.0, 1.0]],
        "vignette_amount": 72.0,
        "vignette_midpoint": 38.0,
        "vignette_feather": 75.0,
    },
    {
        "id": "noir",
        "label": "Noir B&W",
        "exposure": -0.65,
        "contrast": 38.0,
        "highlights": -45.0,
        "shadows": -45.0,
        "saturation": 0.0,
        "temperature": 0.0,
        "curve_m": [[0.0, 0.0], [0.25, 0.16], [0.75, 0.72], [1.0, 0.85]],
        "curve_r": [[0.0, 0.0], [1.0, 1.0]],
        "curve_g": [[0.0, 0.0], [1.0, 1.0]],
        "curve_b": [[0.0, 0.0], [1.0, 1.0]],
        "vignette_amount": 60.0,
        "vignette_midpoint": 45.0,
        "vignette_feather": 65.0,
    },
    {
        "id": "coldnight",
        "label": "Đêm xanh lạnh",
        "exposure": -1.25,
        "contrast": 18.0,
        "highlights": -75.0,
        "shadows": -30.0,
        "saturation": 35.0,
        "temperature": -65.0,
        "curve_m": [[0.0, 0.0], [0.50, 0.32], [1.0, 0.58]],
        "curve_r": [[0.0, 0.0], [1.0, 0.84]],
        "curve_g": [[0.0, 0.0], [1.0, 0.95]],
        "curve_b": [[0.0, 0.0], [1.0, 1.0]],
        "vignette_amount": 68.0,
        "vignette_midpoint": 40.0,
        "vignette_feather": 75.0,
    },
    {
        "id": "warmcine",
        "label": "Điện ảnh ấm",
        "exposure": -0.35,
        "contrast": 22.0,
        "highlights": -30.0,
        "shadows": -15.0,
        "saturation": 85.0,
        "temperature": 38.0,
        "curve_m": [[0.0, 0.04], [0.50, 0.48], [1.0, 0.94]],
        "curve_r": [[0.0, 0.0], [1.0, 1.0]],
        "curve_g": [[0.0, 0.0], [1.0, 0.96]],
        "curve_b": [[0.0, 0.0], [1.0, 0.86]],
        "vignette_amount": 42.0,
        "vignette_midpoint": 52.0,
        "vignette_feather": 80.0,
    },
]

LUMETRI_PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in LUMETRI_PRESETS}


# ---------------------------------------------------------------------------
# Core tonal & colour math
# ---------------------------------------------------------------------------

def eval_tonal_scalar(
    v_in: float,
    exposure: float = 0.0,
    contrast: float = 0.0,
    highlights: float = 0.0,
    shadows: float = 0.0,
) -> float:
    """Apply Exposure, Shadows, Highlights, and Contrast to a single 0..1 channel value."""
    exp = _safe_float(exposure, 0.0, -4.0, 4.0)
    con = _safe_float(contrast, 0.0, -100.0, 100.0)
    hl = _safe_float(highlights, 0.0, -100.0, 100.0)
    sh = _safe_float(shadows, 0.0, -100.0, 100.0)

    exp_gain = 2.0 ** (exp * 0.72)
    c_factor = 1.0 + (con / 100.0) * 0.9
    hl_amt = hl / 100.0
    sh_amt = sh / 100.0

    v = _clamp01(v_in) * exp_gain
    vc = _clamp01(v)
    if abs(sh_amt) > 1e-6:
        sh_w = (1.0 - vc) ** 2.2
        v += sh_amt * 0.24 * sh_w * (0.25 + vc)
    if abs(hl_amt) > 1e-6:
        hl_w = (_clamp01(v)) ** 1.6
        v += hl_amt * 0.36 * hl_w
    if abs(con) > 1e-6:
        v = (v - 0.5) * c_factor + 0.5
    return _clamp01(v)


def temp_rgb_gains(temperature: float) -> Tuple[float, float, float]:
    """Return (r_gain, g_gain, b_gain) for temperature in [-100, +100]."""
    t = _safe_float(temperature, 0.0, -100.0, 100.0) / 100.0
    return (1.0 + t * 0.22, 1.0 + t * 0.03, 1.0 - t * 0.24)


def build_tonal_lut256(cg) -> bytes:
    """Return a 256-byte LUT for step 1 (Exposure/Shadows/Highlights/Contrast)."""
    exp = _safe_float(getattr(cg, "exposure", 0.0), 0.0, -2.5, 2.0)
    con = _safe_float(getattr(cg, "contrast", 0.0), 0.0, -60.0, 80.0)
    hl = _safe_float(getattr(cg, "highlights", 0.0), 0.0, -100.0, 100.0)
    sh = _safe_float(getattr(cg, "shadows", 0.0), 0.0, -100.0, 100.0)
    if abs(exp) < 1e-4 and abs(con) < 1e-4 and abs(hl) < 1e-4 and abs(sh) < 1e-4:
        return _IDENTITY_BYTES
    return bytes(
        _clamp255(eval_tonal_scalar(i / 255.0, exp, con, hl, sh) * 255.0)
        for i in range(256)
    )


def build_post_sat_luts256(cg) -> Tuple[bytes, bytes, bytes]:
    """
    Return (lut_b, lut_g, lut_r) 256-byte tables combining:
      step 3 (Temperature) + step 4 (per-channel R/G/B curve -> Master curve).
    """
    rg, gg, bg = temp_rgb_gains(_safe_float(getattr(cg, "temperature", 0.0), 0.0, -100.0, 100.0))
    lm = lut256(getattr(cg, "curve_m", IDENTITY))
    lr = lut256(getattr(cg, "curve_r", IDENTITY))
    lg = lut256(getattr(cg, "curve_g", IDENTITY))
    lb = lut256(getattr(cg, "curve_b", IDENTITY))

    lut_r = bytes(lm[lr[_clamp255(i * rg)]] for i in range(256))
    lut_g = bytes(lm[lg[_clamp255(i * gg)]] for i in range(256))
    lut_b = bytes(lm[lb[_clamp255(i * bg)]] for i in range(256))
    return lut_b, lut_g, lut_r


def build_combined_1d_luts256(cg) -> Tuple[bytes, bytes, bytes]:
    """
    Return (lut_b, lut_g, lut_r) combining steps 1 + 3 + 4 (valid directly when
    saturation == 100%).
    """
    tonal = build_tonal_lut256(cg)
    pb, pg, pr = build_post_sat_luts256(cg)
    if tonal == _IDENTITY_BYTES:
        return pb, pg, pr
    return (
        bytes(pb[tonal[i]] for i in range(256)),
        bytes(pg[tonal[i]] for i in range(256)),
        bytes(pr[tonal[i]] for i in range(256)),
    )


def evaluate_rgb_float(
    r: float,
    g: float,
    b: float,
    cg,
    *,
    _post_luts: Tuple[bytes, bytes, bytes] | None = None,
) -> Tuple[float, float, float]:
    """Evaluate the full canonical Lumetri pipeline on a single (r, g, b) in [0, 1]."""
    exp = _safe_float(getattr(cg, "exposure", 0.0), 0.0, -2.5, 2.0)
    con = _safe_float(getattr(cg, "contrast", 0.0), 0.0, -60.0, 80.0)
    hl = _safe_float(getattr(cg, "highlights", 0.0), 0.0, -100.0, 100.0)
    sh = _safe_float(getattr(cg, "shadows", 0.0), 0.0, -100.0, 100.0)
    sat = _safe_float(getattr(cg, "saturation", 100.0), 100.0, 0.0, 200.0) / 100.0

    # 1. Tonal
    if abs(exp) > 1e-4 or abs(con) > 1e-4 or abs(hl) > 1e-4 or abs(sh) > 1e-4:
        r = eval_tonal_scalar(r, exp, con, hl, sh)
        g = eval_tonal_scalar(g, exp, con, hl, sh)
        b = eval_tonal_scalar(b, exp, con, hl, sh)

    # 2. Saturation (BT.709 luma)
    if abs(sat - 1.0) > 1e-4:
        luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
        r = _clamp01(luma + (r - luma) * sat)
        g = _clamp01(luma + (g - luma) * sat)
        b = _clamp01(luma + (b - luma) * sat)

    # 3 & 4. Temperature + Curves via interpolated 256-entry LUT (exact parity with preview)
    pb, pg, pr = _post_luts if _post_luts is not None else build_post_sat_luts256(cg)

    def _sample_lut(lut: bytes, x: float) -> float:
        pos = _clamp01(x) * 255.0
        lo = int(pos)
        hi = 255 if lo >= 255 else lo + 1
        frac = pos - lo
        return (lut[lo] * (1.0 - frac) + lut[hi] * frac) / 255.0

    return _sample_lut(pr, r), _sample_lut(pg, g), _sample_lut(pb, b)


# ---------------------------------------------------------------------------
# Adobe .cube 3D LUT generator for FFmpeg `lut3d`
# ---------------------------------------------------------------------------

def color_grade_signature(cg) -> str:
    """Stable hash signature of all colour-LUT parameters (excluding vignette)."""
    payload = {
        "exp": round(_safe_float(getattr(cg, "exposure", 0.0), 0.0, -2.5, 2.0), 4),
        "con": round(_safe_float(getattr(cg, "contrast", 0.0), 0.0, -60.0, 80.0), 3),
        "hl": round(_safe_float(getattr(cg, "highlights", 0.0), 0.0, -100.0, 100.0), 3),
        "sh": round(_safe_float(getattr(cg, "shadows", 0.0), 0.0, -100.0, 100.0), 3),
        "sat": round(_safe_float(getattr(cg, "saturation", 100.0), 100.0, 0.0, 200.0), 3),
        "tmp": round(_safe_float(getattr(cg, "temperature", 0.0), 0.0, -100.0, 100.0), 3),
        "m": [[round(_clamp01(float(x)), 4), round(_clamp01(float(y)), 4)] for x, y in getattr(cg, "curve_m", IDENTITY)],
        "r": [[round(_clamp01(float(x)), 4), round(_clamp01(float(y)), 4)] for x, y in getattr(cg, "curve_r", IDENTITY)],
        "g": [[round(_clamp01(float(x)), 4), round(_clamp01(float(y)), 4)] for x, y in getattr(cg, "curve_g", IDENTITY)],
        "b": [[round(_clamp01(float(x)), 4), round(_clamp01(float(y)), 4)] for x, y in getattr(cg, "curve_b", IDENTITY)],
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def write_cube_lut(cg, out_dir: Path, size: int = 17) -> Path:
    """
    Generate an Adobe `.cube` 3D LUT file (`size^3` entries, R fastest, then G,
    then B) in `out_dir`. Filename is pure ASCII hex (`encomie_lut_<hash>.cube`)
    so it is safe to embed into an FFmpeg filtergraph.
    """
    if not isinstance(size, int) or isinstance(size, bool) or not (2 <= size <= 65):
        raise ValueError(f"Invalid 3D LUT size: {size!r} (expected int in 2..65)")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sig = color_grade_signature(cg)
    cube_path = out_dir / f"encomie_lut_{sig}_{size}.cube"
    if cube_path.is_file() and cube_path.stat().st_size > 0:
        return cube_path

    post_luts = build_post_sat_luts256(cg)
    exp = _safe_float(getattr(cg, "exposure", 0.0), 0.0, -2.5, 2.0)
    con = _safe_float(getattr(cg, "contrast", 0.0), 0.0, -60.0, 80.0)
    hl = _safe_float(getattr(cg, "highlights", 0.0), 0.0, -100.0, 100.0)
    sh = _safe_float(getattr(cg, "shadows", 0.0), 0.0, -100.0, 100.0)
    sat = _safe_float(getattr(cg, "saturation", 100.0), 100.0, 0.0, 200.0) / 100.0

    # Pre-evaluate tonal transfer on the `size` grid coordinates
    denom = float(size - 1)
    grid = [i / denom for i in range(size)]
    has_tonal = abs(exp) > 1e-4 or abs(con) > 1e-4 or abs(hl) > 1e-4 or abs(sh) > 1e-4
    t_grid = [eval_tonal_scalar(v, exp, con, hl, sh) for v in grid] if has_tonal else grid

    pb, pg, pr = post_luts

    def _sample(lut: bytes, x: float) -> float:
        pos = _clamp01(x) * 255.0
        lo = int(pos)
        hi = 255 if lo >= 255 else lo + 1
        frac = pos - lo
        return (lut[lo] * (1.0 - frac) + lut[hi] * frac) / 255.0

    lines: List[str] = [
        "# EncoMie Lumetri Color LUT",
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    sat_active = abs(sat - 1.0) > 1e-4
    for bi in range(size):
        tb = t_grid[bi]
        for gi in range(size):
            tg = t_grid[gi]
            for ri in range(size):
                tr = t_grid[ri]
                if sat_active:
                    luma = 0.2126 * tr + 0.7152 * tg + 0.0722 * tb
                    r1 = _clamp01(luma + (tr - luma) * sat)
                    g1 = _clamp01(luma + (tg - luma) * sat)
                    b1 = _clamp01(luma + (tb - luma) * sat)
                else:
                    r1, g1, b1 = tr, tg, tb
                ro = _sample(pr, r1)
                go = _sample(pg, g1)
                bo = _sample(pb, b1)
                lines.append(f"{ro:.6f} {go:.6f} {bo:.6f}")

    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="ascii",
            dir=str(out_dir),
            prefix=f".{cube_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_name = f.name
            f.write("\n".join(lines) + "\n")
            f.flush()
        os.replace(tmp_name, cube_path)
        tmp_name = None
    except Exception:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise
    return cube_path


# ---------------------------------------------------------------------------
# Vignette mapping (FFmpeg `vignette=angle=...:eval=init` <-> Qt QRadialGradient)
# ---------------------------------------------------------------------------

def vignette_angle_rad(amount: float, midpoint: float = 50.0, feather: float = 75.0) -> float:
    """
    Map UI vignette controls (`amount` 0..100, `midpoint` 15..85, `feather` 15..100)
    to FFmpeg's `vignette=angle=<rad>` parameter (cos^4 falloff). Higher angle = darker corners.
    """
    amt = _safe_float(amount, 0.0, 0.0, 100.0) / 100.0
    if amt <= 1e-4:
        return 0.0
    mid = _safe_float(midpoint, 50.0, 15.0, 85.0)
    fth = _safe_float(feather, 75.0, 15.0, 100.0)
    mid_boost = (50.0 - mid) / 100.0 * 0.26
    fth_boost = (75.0 - fth) / 100.0 * 0.12
    angle = 0.22 + amt * 1.04 + mid_boost + fth_boost
    return max(0.15, min(math.pi / 2.0 - 0.05, angle))


def is_basic_default(cg) -> bool:
    """Return True when all Basic Correction sliders are at neutral defaults."""
    return (
        abs(_safe_float(getattr(cg, "exposure", 0.0), 0.0, -2.5, 2.0)) < 1e-4
        and abs(_safe_float(getattr(cg, "contrast", 0.0), 0.0, -60.0, 80.0)) < 1e-4
        and abs(_safe_float(getattr(cg, "highlights", 0.0), 0.0, -100.0, 100.0)) < 1e-4
        and abs(_safe_float(getattr(cg, "shadows", 0.0), 0.0, -100.0, 100.0)) < 1e-4
        and abs(_safe_float(getattr(cg, "saturation", 100.0), 100.0, 0.0, 200.0) - 100.0) < 1e-4
        and abs(_safe_float(getattr(cg, "temperature", 0.0), 0.0, -100.0, 100.0)) < 1e-4
    )


def has_any_curve(cg) -> bool:
    return any(
        not is_identity(getattr(cg, attr, IDENTITY))
        for attr in ("curve_m", "curve_r", "curve_g", "curve_b")
    )


def has_vignette(cg) -> bool:
    return _safe_float(getattr(cg, "vignette_amount", 0.0), 0.0, 0.0, 100.0) > 0.01
