"""
Core video processing logic.
Handles:
  - Background video random selection & slow-down
  - Audio/SRT pairing
  - FFmpeg GPU-accelerated render pipeline
"""

import os
import re
import sys
import copy
import json
import time
import queue
import shutil
import struct
import random
import hashlib
import logging
import tempfile
import threading
import contextlib
import subprocess
import shlex
from collections import OrderedDict
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional


VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}

# Full internal render detail (the exact FFmpeg command: filter-graph formulas,
# thread tuning, etc.) is only useful to us during development. Showing it in
# the user-facing render log on every single render hands anyone running the
# packaged app the whole pipeline recipe for free, no reverse-engineering
# needed. So it's only emitted when running from source (an IDE, sys.frozen is
# unset) or when a support session explicitly opts in with ENCOMIE_DEBUG=1;
# the packaged app's default log stays to status/progress/error detail only.
from core.app_paths import is_frozen_build as _is_frozen_build

_DEV_MODE = bool(os.environ.get("ENCOMIE_DEBUG")) or not _is_frozen_build()

_dbg_log = logging.getLogger("encomie.video")
_dbg_log.propagate = False
if _DEV_MODE:
    _dbg_log.setLevel(logging.DEBUG)
    if not _dbg_log.handlers:
        _dbg_handler = logging.StreamHandler()
        _dbg_handler.setLevel(logging.DEBUG)
        _dbg_handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
        _dbg_log.addHandler(_dbg_handler)
else:
    _dbg_log.setLevel(logging.WARNING)


def _dbg(msg: str = "") -> None:
    if _dbg_log.isEnabledFor(logging.DEBUG):
        _dbg_log.debug(msg)


from core.app_paths import get_bin_dir, get_ffmpeg_path, get_ffprobe_path
from core.subtitle_model import SubtitleStyle

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".aac"}

LOCAL_BIN_DIR = get_bin_dir()
FFMPEG_PATH = get_ffmpeg_path()
FFPROBE_PATH = get_ffprobe_path()


@dataclass
class FilePair:
    index: str
    audio_path: str
    srt_path: str
    matched: bool = True
    error: str = ""


@dataclass
class LayerMaskConfig:
    """Premiere-style static Opacity Mask for an overlay layer (Ellipse / Rect; Bezier-ready).

    All spatial coordinates (cx, cy, rx, ry) are normalized [0.0 .. 1.0] relative
    to the cropped layer bounding box so masks scale identically across 720p/1080p/4K.
    """
    enabled: bool = False
    shape: str = "ellipse"      # "ellipse" | "rect" (future Step 2: "bezier")
    cx: float = 0.5             # normalized center X [0.0 .. 1.0]
    cy: float = 0.5             # normalized center Y [0.0 .. 1.0]
    rx: float = 0.42            # normalized half-width [0.02 .. 1.0]
    ry: float = 0.42            # normalized half-height [0.02 .. 1.0]
    feather: float = 10.0       # Mask Feather in px (0..500 at 720p ref, Premiere-style)
    mask_opacity: float = 100.0 # Mask Opacity in % (0..100, Premiere-style)
    expansion: float = 0.0      # Mask Expansion in px (-200..+200, Premiere-style)
    inverted: bool = False      # Inverted (cut hole inside, keep outside)
    points: list = field(default_factory=list)  # reserved for Step 2 Free Draw Bezier

    def is_active(self) -> bool:
        return bool(self.enabled and self.shape in ("ellipse", "rect", "bezier"))

    def to_dict(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "shape": str(self.shape or "ellipse"),
            "cx": round(float(self.cx), 4),
            "cy": round(float(self.cy), 4),
            "rx": round(float(self.rx), 4),
            "ry": round(float(self.ry), 4),
            "feather": round(float(self.feather), 2),
            "mask_opacity": round(float(self.mask_opacity), 2),
            "expansion": round(float(self.expansion), 2),
            "inverted": bool(self.inverted),
            "points": list(self.points or []),
        }

    @classmethod
    def from_dict(cls, data: object) -> "LayerMaskConfig":
        if isinstance(data, cls):
            return copy.deepcopy(data)
        if not isinstance(data, dict):
            return cls()
        shape = str(data.get("shape", "ellipse") or "ellipse").lower()
        if shape not in ("ellipse", "rect", "bezier"):
            shape = "ellipse"
        return cls(
            enabled=bool(data.get("enabled", False)),
            shape=shape,
            cx=max(0.0, min(1.0, float(data.get("cx", 0.5)))),
            cy=max(0.0, min(1.0, float(data.get("cy", 0.5)))),
            rx=max(0.02, min(1.0, float(data.get("rx", 0.42)))),
            ry=max(0.02, min(1.0, float(data.get("ry", 0.42)))),
            feather=max(0.0, min(500.0, float(data.get("feather", 10.0)))),
            mask_opacity=max(0.0, min(100.0, float(data.get("mask_opacity", 100.0)))),
            expansion=max(-200.0, min(200.0, float(data.get("expansion", 0.0)))),
            inverted=bool(data.get("inverted", False)),
            points=list(data.get("points", []) or []),
        )


@dataclass
class ImageLayerConfig:
    enabled: bool = False
    path: str = ""
    position: int = 0  # 0: BR, 1: BL, 2: TR, 3: TL, 4: TC
    size: int = 100
    opacity: float = 0.9
    margin_t: int = 20
    margin_b: int = 20
    margin_l: int = 20
    margin_r: int = 20
    crop_t: int = 0
    crop_b: int = 0
    crop_l: int = 0
    crop_r: int = 0
    crop_mode: bool = False   # UI-only: crop-edit tool active for this layer
    radius: int = 0
    speed: int = 100
    chroma_key_enabled: bool = False
    chroma_key_similarity: float = 0.38
    chroma_key_blend: float = 0.08
    chroma_key_color: str = "#00FF00"
    chroma_key_spill: float = 0.50
    # Luma Key: keys out a brightness band instead of a colour (Premiere-style
    # companion to chroma key above). Mutually exclusive with it in the UI;
    # threshold alone covers both ends (near 0 = key black, near 1 = key white).
    luma_key_enabled: bool = False
    luma_key_threshold: float = 0.10
    luma_key_tolerance: float = 0.05
    luma_key_softness: float = 0.05
    blur: float = 0.0
    color_grade: "Optional[ColorGrade]" = None
    mask: "Optional[LayerMaskConfig]" = None
    mask_mode: bool = False   # UI-only: mask-edit tool active on preview for this layer


def _identity_curve():
    return [[0.0, 0.0], [1.0, 1.0]]


@dataclass
class ColorGrade:
    """Lumetri Color (Lite) adjustment for background or overlay layers.

    Supports Basic Correction (Exposure, Contrast, Highlights, Shadows,
    Saturation, Temperature), PCHIP RGB/Master Curves, and radial Vignette.
    Backward-compatible with legacy curve-only dicts.
    """
    enabled: bool = False
    preset: str = ""
    exposure: float = 0.0
    contrast: float = 0.0
    highlights: float = 0.0
    shadows: float = 0.0
    saturation: float = 100.0
    temperature: float = 0.0
    curve_m: list = field(default_factory=_identity_curve)  # master (all channels)
    curve_r: list = field(default_factory=_identity_curve)
    curve_g: list = field(default_factory=_identity_curve)
    curve_b: list = field(default_factory=_identity_curve)
    vignette_amount: float = 0.0
    vignette_midpoint: float = 50.0
    vignette_feather: float = 75.0

    def _channels(self):
        return (("m", self.curve_m), ("r", self.curve_r), ("g", self.curve_g), ("b", self.curve_b))

    def is_active(self) -> bool:
        if not self.enabled:
            return False
        from core.color_lut import is_basic_default, has_any_curve, has_vignette
        return (not is_basic_default(self)) or has_any_curve(self) or has_vignette(self)

    def has_color_lut(self) -> bool:
        if not self.enabled:
            return False
        from core.color_lut import is_basic_default, has_any_curve
        return (not is_basic_default(self)) or has_any_curve(self)

    def to_dict(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "preset": str(self.preset or ""),
            "exposure": float(self.exposure),
            "contrast": float(self.contrast),
            "highlights": float(self.highlights),
            "shadows": float(self.shadows),
            "saturation": float(self.saturation),
            "temperature": float(self.temperature),
            "curve_m": [list(p) for p in self.curve_m],
            "curve_r": [list(p) for p in self.curve_r],
            "curve_g": [list(p) for p in self.curve_g],
            "curve_b": [list(p) for p in self.curve_b],
            "vignette_amount": float(self.vignette_amount),
            "vignette_midpoint": float(self.vignette_midpoint),
            "vignette_feather": float(self.vignette_feather),
        }

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "ColorGrade":
        import math as _math

        if not isinstance(d, dict):
            d = {}

        def _pts(key):
            raw = d.get(key)
            if not isinstance(raw, list) or len(raw) < 2:
                return _identity_curve()
            parsed: list[list[float]] = []
            for p in raw[:64]:
                if not isinstance(p, (list, tuple)) or len(p) < 2:
                    return _identity_curve()
                try:
                    x, y = float(p[0]), float(p[1])
                except (TypeError, ValueError):
                    return _identity_curve()
                if not (_math.isfinite(x) and _math.isfinite(y)):
                    return _identity_curve()
                parsed.append([max(0.0, min(1.0, x)), max(0.0, min(1.0, y))])
            return parsed if len(parsed) >= 2 else _identity_curve()

        def _flt(key, default, lo, hi):
            raw_v = d.get(key, default)
            if raw_v is None or isinstance(raw_v, bool):
                return default
            try:
                val = float(raw_v)
            except (TypeError, ValueError):
                return default
            if not _math.isfinite(val):
                return default
            return max(lo, min(hi, val))

        return cls(
            enabled=bool(d.get("enabled", False)),
            preset=str(d.get("preset", "") or ""),
            exposure=_flt("exposure", 0.0, -2.5, 2.0),
            contrast=_flt("contrast", 0.0, -60.0, 80.0),
            highlights=_flt("highlights", 0.0, -100.0, 100.0),
            shadows=_flt("shadows", 0.0, -100.0, 100.0),
            saturation=_flt("saturation", 100.0, 0.0, 200.0),
            temperature=_flt("temperature", 0.0, -100.0, 100.0),
            curve_m=_pts("curve_m"),
            curve_r=_pts("curve_r"),
            curve_g=_pts("curve_g"),
            curve_b=_pts("curve_b"),
            vignette_amount=_flt("vignette_amount", 0.0, 0.0, 100.0),
            vignette_midpoint=_flt("vignette_midpoint", 50.0, 15.0, 85.0),
            vignette_feather=_flt("vignette_feather", 75.0, 15.0, 100.0),
        )

    @classmethod
    def from_preset(cls, preset_id: str, *, enabled: bool = True) -> "ColorGrade":
        from core.color_lut import LUMETRI_PRESET_MAP
        p = LUMETRI_PRESET_MAP.get(preset_id) or LUMETRI_PRESET_MAP["default"]
        return cls.from_dict({**p, "preset": p["id"], "enabled": enabled})


def _build_color_filter(
    cg: Optional["ColorGrade"],
    *,
    temp_dir: Optional[Path] = None,
    allow_vignette: bool = False,
) -> str:
    """Translate a ColorGrade into an FFmpeg filter fragment (no in/out pads).

    - Curve-only configs keep the lightweight `curves=interp=pchip:...` path.
    - Basic Correction (or Basic + Curves) bakes a content-hashed 17^3 Adobe
      `.cube` LUT and emits `lut3d=file='...':interp=tetrahedral`.
    - When `allow_vignette=True` and `vignette_amount > 0`, appends
      `vignette=angle=<rad>:eval=init` (computed once at filter init).
    """
    if not cg or not cg.is_active():
        return ""
    from core.color_lut import (
        has_any_curve,
        has_vignette,
        is_basic_default,
        vignette_angle_rad,
        write_cube_lut,
    )
    from core.curves import is_identity, format_points, bake_points

    filters: list[str] = []
    if is_basic_default(cg):
        if has_any_curve(cg):
            parts = [
                f"{ch}='{format_points(bake_points(pts))}'"
                for ch, pts in cg._channels()
                if not is_identity(pts)
            ]
            if parts:
                filters.append("curves=interp=pchip:" + ":".join(parts))
    else:
        lut_dir = Path(temp_dir) if temp_dir is not None else (Path(tempfile.gettempdir()) / "encomie_luts")
        cube_path = write_cube_lut(cg, lut_dir, size=17)
        escaped_cube = _escape_ffmpeg_filter_path(str(cube_path))
        filters.append(f"lut3d=file='{escaped_cube}':interp=tetrahedral")

    if allow_vignette and has_vignette(cg):
        angle = vignette_angle_rad(
            cg.vignette_amount,
            cg.vignette_midpoint,
            getattr(cg, "vignette_feather", 75.0),
        )
        if angle > 0.001:
            if filters:
                # Convert gbrp -> yuv420p once so vignette runs natively in YUV (+10% FPS)
                filters.append("format=yuv420p")
            filters.append(f"vignette=angle={angle:.4f}:eval=init")

    return ",".join(filters)


@dataclass
class RenderConfig:
    bg_folder: str = ""
    bg_videos: list[str] | None = None
    audio_folder: str = ""
    srt_folder: str = ""
    output_folder: str = ""
    subtitle_style: SubtitleStyle = None
    slow_min: float = 35.0
    slow_max: float = 45.0
    bg_zoom: float = 100.0
    bg_blur: float = 0.0
    bg_color_grade: Optional[ColorGrade] = None
    codec: str = "hevc_nvenc"
    resolution: str = "1280x720"
    use_gpu: bool = True
    logo_path: Optional[str] = None
    logo_position: int = 0  # Legacy field
    logo_size: int = 100     # Legacy field
    logo_opacity: float = 0.8 # Legacy field
    layers: list[ImageLayerConfig] = field(default_factory=lambda: [ImageLayerConfig() for _ in range(5)])
    fps: str = "30"   # exact ffmpeg -r arg, e.g. "30" or "24000/1001"
    max_concurrent_renders: int = 2
    ultra_turbo: bool = False
    batch_cache_dir: Optional[str] = None  # runtime-only shared cache across batch/chunks

    def __post_init__(self):
        if self.subtitle_style is None:
            self.subtitle_style = SubtitleStyle()
        if self.bg_videos is None:
            self.bg_videos = []


# ---------------------------------------------------------------------------
# FFprobe helpers (cached by file path + mtime_ns + size to avoid spawning
# ffprobe subprocesses repeatedly on shared background/layer files in batches;
# only successful probes are cached so transient failures are retried cleanly)
# ---------------------------------------------------------------------------

_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE_MAXSIZE = 256
_PROBE_MEDIA_CACHE: OrderedDict[tuple[str, int, int], dict] = OrderedDict()


def _file_cache_key(file_path: str) -> tuple[str, int, int] | None:
    try:
        st = os.stat(file_path)
        return (os.path.abspath(file_path), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _parse_fps_str(val) -> float:
    """Safely parse FFmpeg FPS fraction/numeric values (e.g. '30000/1001', '60/1', '30', 30).
    Returns 0.0 for empty, '0/0', non-positive, invalid, or > 240.0 values.
    """
    if val is None or isinstance(val, bool):
        return 0.0
    try:
        if isinstance(val, (int, float)):
            fps = float(val)
        else:
            s = str(val).strip()
            if not s:
                return 0.0
            if "/" in s:
                num_s, den_s = s.split("/", 1)
                num = float(num_s.strip())
                den = float(den_s.strip())
                if den == 0.0:
                    return 0.0
                fps = num / den
            else:
                fps = float(s)
    except (ValueError, TypeError, ZeroDivisionError):
        return 0.0
    if not (0.0 < fps <= 240.0):
        return 0.0
    return fps


def _parse_target_fps(fps_val) -> float:
    """Parse target export FPS config value (string fraction or number) to float."""
    return _parse_fps_str(fps_val)


def _probe_media_raw(abs_path: str) -> dict:
    """Single ffprobe call returning parsed JSON with both format and streams.
    Raises RuntimeError on non-zero exit, empty output, or invalid JSON.
    """
    cmd = [
        FFPROBE_PATH, "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        abs_path,
    ]
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe returned non-zero code {result.returncode}. Stderr: {result.stderr}")
    if not result.stdout.strip():
        raise RuntimeError("ffprobe output is empty")
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise RuntimeError("ffprobe returned non-object JSON")
    return data


def _probe_media_cached(file_path: str) -> dict:
    """Probe media metadata via ffprobe, caching ONLY successful responses."""
    key = _file_cache_key(file_path)
    if key is not None:
        with _PROBE_CACHE_LOCK:
            cached = _PROBE_MEDIA_CACHE.get(key)
            if cached is not None:
                _PROBE_MEDIA_CACHE.move_to_end(key)
                return cached
        data = _probe_media_raw(key[0])
        with _PROBE_CACHE_LOCK:
            _PROBE_MEDIA_CACHE[key] = data
            _PROBE_MEDIA_CACHE.move_to_end(key)
            while len(_PROBE_MEDIA_CACHE) > _PROBE_CACHE_MAXSIZE:
                _PROBE_MEDIA_CACHE.popitem(last=False)
        return data
    return _probe_media_raw(file_path)


def _extract_video_stream_info(file_path: str) -> tuple[bool, int, int, float]:
    """Return (has_video, width, height, fps) from cached unified ffprobe data."""
    key = _file_cache_key(file_path)
    if key is None:
        return False, 1280, 720, 0.0
    try:
        data = _probe_media_cached(file_path)
    except Exception:
        return False, 1280, 720, 0.0
    streams = data.get("streams") or []
    st0 = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    if st0 is None:
        return False, 1280, 720, 0.0
    try:
        w = int(st0.get("width", 1280))
        h = int(st0.get("height", 720))
    except (TypeError, ValueError):
        w, h = 1280, 720
    if Path(key[0]).suffix.lower() in VIDEO_EXTENSIONS:
        fps = _parse_fps_str(st0.get("avg_frame_rate"))
        if fps <= 0.0:
            fps = _parse_fps_str(st0.get("r_frame_rate"))
    else:
        fps = 0.0
    return True, w, h, fps


def probe_duration(file_path: str) -> float:
    try:
        data = _probe_media_cached(file_path)
        return float(data["format"]["duration"])
    except Exception as e:
        raise RuntimeError(f"ffprobe failed on {file_path}: {e}")


def probe_resolution(file_path: str) -> tuple[int, int]:
    has_v, w, h, _fps = _extract_video_stream_info(file_path)
    return (w, h) if has_v else (1280, 720)


def has_video_stream(file_path: str) -> bool:
    has_v, _w, _h, _fps = _extract_video_stream_info(file_path)
    return has_v


def probe_fps(file_path: str) -> float:
    has_v, _w, _h, fps = _extract_video_stream_info(file_path)
    return fps if has_v else 0.0


def list_video_files(folder: str) -> list[str]:
    result = []
    for f in Path(folder).iterdir():
        if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS:
            result.append(str(f))
    return result


def list_valid_video_files(paths: list[str]) -> list[str]:
    return [path for path in paths if Path(path).is_file() and Path(path).suffix.lower() in VIDEO_EXTENSIONS]


# ---------------------------------------------------------------------------
# File pairing
# ---------------------------------------------------------------------------


def build_pairs(audio_sources: list[str], srt_sources: list[str]) -> list[FilePair]:
    audio_files = [Path(path) for path in audio_sources if Path(path).is_file()]
    srt_files = [Path(path) for path in srt_sources if Path(path).is_file()]

    pairs: list[FilePair] = []
    max_len = max(len(audio_files), len(srt_files))
    for idx in range(max_len):
        audio_path = str(audio_files[idx]) if idx < len(audio_files) else ""
        srt_path = str(srt_files[idx]) if idx < len(srt_files) else ""
        matched = bool(audio_path and srt_path)
        error = ""
        if not audio_path:
            error = "Thiếu file media"
            matched = False
        elif not srt_path:
            error = "Thiếu file SRT"
            matched = False
        else:
            # Check if file names / numbers match
            audio_stem = Path(audio_path).stem
            srt_stem = Path(srt_path).stem
            
            audio_nums = re.findall(r'\d+', audio_stem)
            srt_nums = re.findall(r'\d+', srt_stem)
            
            if audio_nums and srt_nums:
                if int(audio_nums[0]) != int(srt_nums[0]):
                    error = "Lệch file"
            else:
                clean_audio = re.sub(r'[^\w]', '', audio_stem).lower()
                clean_srt = re.sub(r'[^\w]', '', srt_stem).lower()
                if clean_audio != clean_srt:
                    error = "Lệch file"

        pairs.append(FilePair(
            index=str(idx + 1),
            audio_path=audio_path,
            srt_path=srt_path,
            matched=matched,
            error=error,
        ))

    return pairs


# ---------------------------------------------------------------------------
# Background video selection
# ---------------------------------------------------------------------------

def select_bg_segment(
    bg_folder: str,
    audio_duration: float,
    slow_min: float,
    slow_max: float,
    bg_videos: list[str] | None = None,
) -> tuple[str, float, float, float]:
    videos = list_valid_video_files(bg_videos or [])
    if not videos and bg_folder:
        videos = list_video_files(bg_folder)
    if not videos:
        raise RuntimeError("Không tìm thấy video nền nào đã chọn")

    random.shuffle(videos)

    slow_pct = random.uniform(slow_min, slow_max)
    speed_factor = slow_pct / 100.0
    needed_original = audio_duration * speed_factor

    for video_path in videos:
        try:
            vid_duration = probe_duration(video_path)
        except Exception:
            continue

        if vid_duration < needed_original + 1:
            continue

        # Reserve up to a 3s tail buffer so chunked parallel's +1.5s read margin never hits EOF early.
        tail_margin = min(3.0, max(0.0, vid_duration - needed_original))
        max_start = max(0.0, vid_duration - needed_original - tail_margin)
        start = random.uniform(0, max_start)
        return video_path, start, needed_original, slow_pct

    raise RuntimeError(
        f"Không có video nền nào đủ dài cho audio {audio_duration:.0f}s "
        f"(cần {needed_original:.0f}s gốc ở tốc độ {slow_pct:.1f}%). "
        "Thêm video dài hơn vào thư mục nền."
    )


# ---------------------------------------------------------------------------
# SRT to ASS Conversion with Vector Box Drawing (Rounded Corners)
# ---------------------------------------------------------------------------

def srt_time_to_ass(srt_time: str) -> str:
    parts = srt_time.split(",")
    hms = parts[0]
    ms = parts[1]
    cs = int(round(int(ms) / 10.0))
    if cs >= 100:
        cs = 99
    if hms.startswith("0"):
        hms = hms[1:]
    return f"{hms}.{cs:02d}"

def draw_rounded_rect_path(w: float, h: float, r: float) -> str:
    if r <= 0:
        return f"m 0 0 l {int(w)} 0 l {int(w)} {int(h)} l 0 {int(h)}"
    r = min(r, w / 2.0, h / 2.0)
    r = float(r)
    w = float(w)
    h = float(h)
    
    tr = [
        f"{int(w - r + r * 0.5)} {int(r - r * 0.866)}",
        f"{int(w - r + r * 0.866)} {int(r - r * 0.5)}",
        f"{int(w)} {int(r)}"
    ]
    br = [
        f"{int(w - r + r * 0.866)} {int(h - r + r * 0.5)}",
        f"{int(w - r + r * 0.5)} {int(h - r + r * 0.866)}",
        f"{int(w - r)} {int(h)}"
    ]
    bl = [
        f"{int(r - r * 0.5)} {int(h - r + r * 0.866)}",
        f"{int(r - r * 0.866)} {int(h - r + r * 0.5)}",
        f"0 {int(h - r)}"
    ]
    tl = [
        f"{int(r - r * 0.866)} {int(r - r * 0.5)}",
        f"{int(r - r * 0.5)} {int(r - r * 0.866)}",
        f"{int(r)} 0"
    ]
    
    path = []
    path.append(f"m {int(r)} 0")
    path.append(f"l {int(w - r)} 0")
    for pt in tr:
        path.append(f"l {pt}")
    path.append(f"l {int(w)} {int(h - r)}")
    for pt in br:
        path.append(f"l {pt}")
    path.append(f"l {int(r)} {int(h)}")
    for pt in bl:
        path.append(f"l {pt}")
    path.append(f"l 0 {int(r)}")
    for pt in tl:
        path.append(f"l {pt}")
        
    return " ".join(path)

_ASS_HEX_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")


def _safe_ass_font_name(font_name: str) -> str:
    clean = str(font_name or "Arial").replace(",", " ").replace("\r", " ").replace("\n", " ").strip()
    return clean or "Arial"


def color_to_ass(hex_color: str, opacity: float = 1.0, fallback: str = "#FFFFFF") -> str:
    import math as _math
    col = str(hex_color or "").strip()
    if not _ASS_HEX_COLOR_RE.fullmatch(col):
        col = fallback
    r = col[1:3].upper()
    g = col[3:5].upper()
    b = col[5:7].upper()
    try:
        op = float(opacity)
        if not _math.isfinite(op):
            op = 1.0
    except (TypeError, ValueError):
        op = 1.0
    op = max(0.0, min(1.0, op))
    a = int((1.0 - op) * 255)
    return f"&H{a:02X}{b}{g}{r}"

_QFONT_METRICS_LOCK = threading.Lock()


class _FallbackFontMetrics:
    """Proportional character-width fallback when no QGuiApplication is active."""

    def __init__(self, pixel_size: int, bold: bool = False):
        self._px = max(6, int(pixel_size))
        self._bold_mult = 1.06 if bold else 1.0

    def horizontalAdvance(self, text: str) -> int:
        if not text:
            return 0
        width = 0.0
        for ch in text:
            if ch == " ":
                width += 0.30
            elif ch in "ilI1.,;:'|!":
                width += 0.32
            elif ch in "mwMW@":
                width += 0.85
            elif ord(ch) > 0x2E7F:
                width += 1.0
            else:
                width += 0.56
        return int(round(width * self._px * self._bold_mult))

    def height(self) -> int:
        return int(round(self._px * 1.25))


def _ms_to_ass(ms: int) -> str:
    """Convert milliseconds to ASS timestamp 'H:MM:SS.cc'."""
    ms = max(0, int(ms))
    cs = (ms + 5) // 10
    h = cs // 360000
    cs %= 360000
    m = cs // 6000
    cs %= 6000
    s = cs // 100
    c = cs % 100
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def _ass_inline_bgr(hex_color: str, fallback: str = "#FFFFFF") -> str:
    """Convert `#RRGGBB` to inline ASS color `&HBBGGRR&` (for `\\1c`)."""
    col = str(hex_color or "").strip()
    if not _ASS_HEX_COLOR_RE.fullmatch(col):
        col = fallback
    r = int(col[1:3], 16)
    g = int(col[3:5], 16)
    b = int(col[5:7], 16)
    return f"&H{b:02X}{g:02X}{r:02X}&"


def _get_word_caption_mode(style: SubtitleStyle) -> str:
    """Return active word caption mode: '', 'one_word', 'highlight', or 'accumulate'."""
    if not getattr(style, "one_word_enabled", False):
        return ""
    mode = str(getattr(style, "word_caption_mode", "one_word") or "one_word").strip().lower()
    return mode if mode in ("one_word", "highlight", "accumulate") else "one_word"


def _format_ass_word_line(
    line_words: list[tuple[int, str]],
    active_idx: int,
    *,
    mode: str,
    base_bgr: str,
    hl_bgr: str,
    dim_unspoken: bool,
    hl_latest: bool,
    fixed_pos: bool,
    for_shadow: bool = False,
    shadow_opacity: float = 0.8,
) -> str:
    """Format a line of `(word_index, word_text)` with channel-safe inline ASS override tags.

    Uses channel-specific `\\1a` / `\\3a` (instead of global `\\alpha`) so shadow
    alpha (`4a`) and background boxes are never clobbered.
    """
    # 0x8C (~140/255 transparent -> 45% opacity) matches Qt preview's 0.45 dim alpha.
    dim_alpha_hex = "&H8C&"
    sh_base_a = max(0, min(255, int((1.0 - max(0.0, min(1.0, shadow_opacity))) * 255)))
    sh_dim_a = max(0, min(255, int((1.0 - max(0.0, min(1.0, shadow_opacity)) * 0.45) * 255)))
    sh_base_tag = f"&H{sh_base_a:02X}&"
    sh_dim_tag = f"&H{sh_dim_a:02X}&"

    out_parts: list[str] = []
    for idx, raw_w in line_words:
        esc = _ass_escape_text(raw_w)
        if not esc:
            continue
        if mode == "highlight":
            if idx == active_idx:
                if for_shadow:
                    out_parts.append(esc)
                else:
                    out_parts.append(f"{{\\1c{hl_bgr}\\1a&H00&\\3a&H00&}}{esc}{{\\1c{base_bgr}}}")
            elif dim_unspoken and idx > active_idx:
                if for_shadow:
                    out_parts.append(f"{{\\1a{sh_dim_tag}}}{esc}{{\\1a{sh_base_tag}}}")
                else:
                    out_parts.append(f"{{\\1a{dim_alpha_hex}\\3a{dim_alpha_hex}}}{esc}{{\\1a&H00&\\3a&H00&}}")
            else:
                out_parts.append(esc)
        elif mode == "accumulate":
            if idx > active_idx:
                if fixed_pos:
                    if for_shadow:
                        out_parts.append(f"{{\\1a&HFF&}}{esc}{{\\1a{sh_base_tag}}}")
                    else:
                        out_parts.append(f"{{\\1a&HFF&\\3a&HFF&\\4a&HFF&}}{esc}{{\\1a&H00&\\3a&H00&\\4a&H00&}}")
            elif idx == active_idx and hl_latest and not for_shadow:
                out_parts.append(f"{{\\1c{hl_bgr}}}{esc}{{\\1c{base_bgr}}}")
            else:
                out_parts.append(esc)
        else:
            out_parts.append(esc)
    return " ".join(out_parts)


def _wrap_indexed_words(
    words: list[tuple[int, str]],
    fm,
    max_allowed_w: int,
) -> list[list[tuple[int, str]]]:
    """Wrap `(word_index, word_text)` items into lines using `fm.horizontalAdvance`."""
    wrapped: list[list[tuple[int, str]]] = []
    curr: list[tuple[int, str]] = []
    for idx, w in words:
        test = " ".join([tw for _, tw in curr] + [w])
        if fm.horizontalAdvance(test) > max_allowed_w and curr:
            wrapped.append(curr)
            curr = [(idx, w)]
        else:
            curr.append((idx, w))
    if curr:
        wrapped.append(curr)
    return wrapped


def convert_srt_to_ass(
    srt_path: str,
    ass_path: str,
    style: SubtitleStyle,
    audio_path: Optional[str] = None,
    video_w: int = 1280,
    video_h: int = 720,
):
    import math
    from core.srt_service import SrtService

    entries = SrtService.parse(srt_path)
    wbw_mode = _get_word_caption_mode(style)
    word_groups = None
    if entries and wbw_mode == "one_word":
        from core.word_aligner import align_entries_to_words
        entries = align_entries_to_words(
            entries,
            audio_path=audio_path,
            max_words=getattr(style, "one_word_max_words", 1),
            uppercase=getattr(style, "one_word_uppercase", True),
            strip_punct=getattr(style, "one_word_strip_punct", True),
            audio_sync=getattr(style, "one_word_audio_sync", True),
        )
    elif entries and wbw_mode in ("highlight", "accumulate"):
        from core.word_aligner import align_entries_to_word_groups
        word_groups = align_entries_to_word_groups(
            entries,
            audio_path=audio_path,
            max_words_per_group=getattr(style, "word_group_max_words", 0),
            uppercase=getattr(style, "one_word_uppercase", False),
            strip_punct=getattr(style, "one_word_strip_punct", False),
            audio_sync=getattr(style, "one_word_audio_sync", True),
        )
    if (word_groups is not None and not word_groups) or (word_groups is None and not entries):
        with open(ass_path, "w", encoding="utf-8") as f:
            f.write("")
        return

    canvas_w, canvas_h = compute_subtitle_ref_res(video_w, video_h)

    px_size = max(6, int(style.font_size))
    is_bold = bool(getattr(style, "font_bold", False))
    is_italic = bool(getattr(style, "font_italic", False))

    margin_l = style.margin_l
    margin_r = style.margin_r
    margin_v = style.margin_v
    bg_pad_x = style.bg_padding_x
    bg_pad_y = style.bg_padding_y
    bg_radius = style.bg_corner_radius

    max_allowed_w = max(50, canvas_w - margin_l - margin_r - 2 * bg_pad_x)

    lines_out = []
    lines_out.append("[Script Info]")
    lines_out.append("ScriptType: v4.00+")
    lines_out.append(f"PlayResX: {canvas_w}")
    lines_out.append(f"PlayResY: {canvas_h}")
    lines_out.append("WrapStyle: 0")
    lines_out.append("ScaledBorderAndShadow: yes")
    lines_out.append("")
    
    lines_out.append("[V4+ Styles]")
    lines_out.append("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding")
    
    text_color = color_to_ass(style.font_color, 1.0)
    stroke_color = color_to_ass(style.stroke_color, 1.0)
    outline_val = int(style.stroke_width) if style.stroke_enabled else 0
    
    shadow_val = 0
    shadow_color_ass = "&H00000000"
    if style.shadow_enabled and not style.bg_enabled:
        shadow_val = int(style.shadow_distance)
        shadow_color_ass = color_to_ass(style.shadow_color, style.shadow_opacity)

    bold_flag = -1 if is_bold else 0
    italic_flag = -1 if is_italic else 0
    safe_font_name = _safe_ass_font_name(style.font_name)
    ass_font_size = _format_ass_font_size(style.font_size, style.font_name, bold=is_bold, italic=is_italic)
    lines_out.append(
        f"Style: Default,{safe_font_name},{ass_font_size},{text_color},&H000000FF,{stroke_color},{shadow_color_ass},"
        f"{bold_flag},{italic_flag},0,0,100,100,0,0,1,{outline_val},{shadow_val},7,0,0,0,1"
    )
    
    bg_color_ass = color_to_ass(style.bg_color, style.bg_opacity)
    lines_out.append(
        f"Style: SubBG,Arial,8,{bg_color_ass},&H000000FF,&H00000000,&H00000000,"
        f"0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1"
    )
    
    if style.shadow_enabled and style.bg_enabled:
        shadow_color_ass = color_to_ass(style.shadow_color, style.shadow_opacity)
        lines_out.append(
            f"Style: SubShadow,Arial,8,{shadow_color_ass},&H000000FF,&H00000000,&H00000000,"
            f"0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1"
        )

    lines_out.append("")
    lines_out.append("[Events]")
    lines_out.append("Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text")

    align_map = {
        7: (0.0, 0.0), 8: (0.5, 0.0), 9: (1.0, 0.0),
        4: (0.0, 0.5), 5: (0.5, 0.5), 6: (1.0, 0.5),
        1: (0.0, 1.0), 2: (0.5, 1.0), 3: (1.0, 1.0),
        10: (0.5, 1.0),
    }
    h_a, v_a = align_map.get(style.alignment, (0.5, 1.0))

    y_baseline_corr = 0

    def _line_anchor_pos(
        bx_i: int,
        by_i: int,
        txt_w_i: int,
        line_h_i: int,
        spacing_i: int,
        li: int,
    ) -> tuple[int, int, int]:
        """Return (ass_an, lx, ly) using Middle-aligned ASS anchors (4/5/6).

        Avoids top-left Alignment=7 downward shift on high-winAscent fonts (Anton,
        Oswald) and horizontal kerning asymmetry between Qt QFontMetrics and libass.
        Also compensates `y_baseline_corr` so libass's OS/2 `(winAscent - winDescent)/2`
        baseline matches Qt's `(fm.ascent() - fm.descent())/2` baseline 1:1.
        """
        if h_a == 0.0:
            an = 4
            lx_i = bx_i + bg_pad_x
        elif h_a == 0.5:
            an = 5
            lx_i = bx_i + bg_pad_x + int(round(txt_w_i / 2.0))
        else:
            an = 6
            lx_i = bx_i + bg_pad_x + txt_w_i
        ly_i = by_i + bg_pad_y + li * (line_h_i + spacing_i) + int(round(line_h_i / 2.0)) - y_baseline_corr
        return an, lx_i, ly_i

    active_intervals = []

    use_qt_metrics = False
    try:
        from PyQt6.QtGui import QFont, QFontMetrics, QGuiApplication
        app_inst = QGuiApplication.instance()
        use_qt_metrics = isinstance(app_inst, QGuiApplication)
    except Exception:
        use_qt_metrics = False

    lock_ctx = _QFONT_METRICS_LOCK if use_qt_metrics else contextlib.nullcontext()
    with lock_ctx:
        font = None
        fm = None
        try:
            if use_qt_metrics:
                font = QFont(style.font_name)
                font.setPixelSize(px_size)
                font.setBold(is_bold)
                font.setItalic(is_italic)
                fm = QFontMetrics(font)
                # Compensate vertical baseline shift between libass \an5
                # (centered on OS/2 winAscent+winDescent) and Qt drawText
                # (baseline at line_top + fm.ascent()). Skip when fm.descent()<=0
                # (e.g. Qt offscreen plugin without system font database).
                try:
                    qt_asc = fm.ascent()
                    qt_desc = fm.descent()
                    if qt_desc > 0:
                        _scale_r, mid_r = get_ass_font_metrics(
                            style.font_name, bold=is_bold, italic=is_italic
                        )
                        if mid_r is not None:
                            lib_mid_to_base = float(px_size) * mid_r
                            qt_mid_to_base = (qt_asc - qt_desc) / 2.0
                            y_baseline_corr = int(round(lib_mid_to_base - qt_mid_to_base))
                except Exception:
                    y_baseline_corr = 0
            else:
                fm = _FallbackFontMetrics(px_size, bold=is_bold)

            if word_groups is not None:
                base_bgr = _ass_inline_bgr(style.font_color, "#FFFFFF")
                hl_bgr = _ass_inline_bgr(getattr(style, "word_highlight_color", "#FFE600"), "#FFE600")
                dim_unspoken = bool(getattr(style, "word_dim_unspoken", False))
                hl_latest = bool(getattr(style, "word_highlight_latest", True))
                fixed_pos = bool(getattr(style, "word_accumulate_fixed_pos", False))

                def _emit_box_and_pos(w_lines, s_ms_box, e_ms_box, emit_box=True):
                    plain_lines = [" ".join(w for _, w in ln) for ln in w_lines]
                    max_lw = max(fm.horizontalAdvance(ln) for ln in plain_lines)
                    line_h = fm.height()
                    spacing = int(line_h * 0.15)
                    n_ln = len(plain_lines)
                    txt_h = n_ln * line_h + (n_ln - 1) * spacing
                    txt_w = max_lw
                    box_w = txt_w + 2 * bg_pad_x
                    box_h = txt_h + 2 * bg_pad_y
                    if h_a == 0.0:
                        bx_l = margin_l
                    elif h_a == 0.5:
                        bx_l = int((canvas_w - box_w) / 2)
                    else:
                        bx_l = canvas_w - margin_r - box_w
                    if v_a == 0.0:
                        by_l = margin_v
                    elif v_a == 0.5:
                        by_l = int((canvas_h - box_h) / 2)
                    else:
                        by_l = canvas_h - margin_v - box_h
                    if emit_box:
                        s_ass_b = _ms_to_ass(s_ms_box)
                        e_ass_b = _ms_to_ass(e_ms_box)
                        if style.shadow_enabled and style.bg_enabled and style.shadow_distance > 0:
                            rad = math.radians(style.shadow_angle)
                            dx = int(style.shadow_distance * math.cos(rad))
                            dy = int(style.shadow_distance * math.sin(rad))
                            path = draw_rounded_rect_path(box_w, box_h, bg_radius)
                            blur_tag = f"\\blur{style.shadow_blur:.2f}" if style.shadow_blur > 0 else ""
                            lines_out.append(
                                f"Dialogue: 0,{s_ass_b},{e_ass_b},SubShadow,,0,0,0,,{{\\pos({bx_l + dx},{by_l + dy}){blur_tag}\\p1}}{path}"
                            )
                        if style.bg_enabled:
                            path = draw_rounded_rect_path(box_w, box_h, bg_radius)
                            lines_out.append(
                                f"Dialogue: 1,{s_ass_b},{e_ass_b},SubBG,,0,0,0,,{{\\pos({bx_l},{by_l})\\p1}}{path}"
                            )
                    return plain_lines, txt_w, line_h, spacing, bx_l, by_l

                for grp in word_groups:
                    indexed = [(i, w.text) for i, w in enumerate(grp.words)]
                    if not indexed:
                        continue
                    if wbw_mode == "highlight" or fixed_pos:
                        w_lines = _wrap_indexed_words(indexed, fm, max_allowed_w)
                        if not w_lines:
                            continue
                        plain_lines, txt_w, line_h, spacing, bx, by = _emit_box_and_pos(
                            w_lines, grp.start_ms, grp.end_ms, emit_box=True
                        )
                        for j, w_span in enumerate(grp.words):
                            we_ms = grp.end_ms if j == len(grp.words) - 1 else grp.words[j + 1].start_ms
                            if we_ms <= w_span.start_ms:
                                continue
                            ws_ass = _ms_to_ass(w_span.start_ms)
                            we_ass = _ms_to_ass(we_ms)
                            for li, (w_ln, _p_ln) in enumerate(zip(w_lines, plain_lines)):
                                an, lx, ly = _line_anchor_pos(bx, by, txt_w, line_h, spacing, li)

                                fmt_line = _format_ass_word_line(
                                    w_ln,
                                    j,
                                    mode=wbw_mode,
                                    base_bgr=base_bgr,
                                    hl_bgr=hl_bgr,
                                    dim_unspoken=dim_unspoken,
                                    hl_latest=hl_latest,
                                    fixed_pos=fixed_pos,
                                )
                                lines_out.append(
                                    f"Dialogue: 3,{ws_ass},{we_ass},Default,,0,0,0,,{{\\an{an}\\pos({lx},{ly})}}{fmt_line}"
                                )
                    else:
                        for j, w_span in enumerate(grp.words):
                            sub_indexed = indexed[: j + 1]
                            w_lines = _wrap_indexed_words(sub_indexed, fm, max_allowed_w)
                            if not w_lines:
                                continue
                            we_ms = grp.end_ms if j == len(grp.words) - 1 else grp.words[j + 1].start_ms
                            if we_ms <= w_span.start_ms:
                                continue
                            plain_lines, txt_w, line_h, spacing, bx, by = _emit_box_and_pos(
                                w_lines, w_span.start_ms, we_ms, emit_box=True
                            )
                            ws_ass = _ms_to_ass(w_span.start_ms)
                            we_ass = _ms_to_ass(we_ms)
                            for li, (w_ln, _p_ln) in enumerate(zip(w_lines, plain_lines)):
                                an, lx, ly = _line_anchor_pos(bx, by, txt_w, line_h, spacing, li)
                                fmt_line = _format_ass_word_line(
                                    w_ln,
                                    j,
                                    mode="accumulate",
                                    base_bgr=base_bgr,
                                    hl_bgr=hl_bgr,
                                    dim_unspoken=False,
                                    hl_latest=hl_latest,
                                    fixed_pos=False,
                                )
                                lines_out.append(
                                    f"Dialogue: 3,{ws_ass},{we_ass},Default,,0,0,0,,{{\\an{an}\\pos({lx},{ly})}}{fmt_line}"
                                )
                entries = []

            for entry in entries:
                start_ms = entry.start_ms()
                end_ms = entry.end_ms()
                start_ass = srt_time_to_ass(entry.start_time)
                end_ass = srt_time_to_ass(entry.end_time)
                raw_text = entry.text.replace("\r\n", "\n").replace("\r", "\n")

                wrapped_lines = []
                raw_lines = raw_text.split("\n")
                for line in raw_lines:
                    words = line.split(" ")
                    curr = []
                    for w in words:
                        test = " ".join(curr + [w])
                        if fm.horizontalAdvance(test) > max_allowed_w and curr:
                            wrapped_lines.append(" ".join(curr))
                            curr = [w]
                        else:
                            curr.append(w)
                    if curr:
                        wrapped_lines.append(" ".join(curr))

                if not wrapped_lines:
                    continue

                max_lw = max(fm.horizontalAdvance(ln) for ln in wrapped_lines)
                line_h = fm.height()
                spacing = int(line_h * 0.15)
                n = len(wrapped_lines)
                txt_h = n * line_h + (n - 1) * spacing
                txt_w = max_lw

                box_w = txt_w + 2 * bg_pad_x
                box_h = txt_h + 2 * bg_pad_y

                # Determine lane assignment to prevent overlap
                occupied_lanes = set()
                for act in active_intervals:
                    if act["start"] < end_ms and start_ms < act["end"]:
                        occupied_lanes.add(act["lane"])

                lane = 0
                while lane in occupied_lanes:
                    lane += 1

                # Calculate shift_y based on occupied lanes below
                shift_y = 0
                for k in range(lane):
                    overlapping_active = None
                    for act in active_intervals:
                        if act["lane"] == k and act["start"] < end_ms and start_ms < act["end"]:
                            overlapping_active = act
                            break
                    if overlapping_active:
                        shift_y += overlapping_active["box_h"] + 10
                    else:
                        shift_y += int(line_h * 1.5)

                if h_a == 0.0:
                    bx = margin_l
                elif h_a == 0.5:
                    bx = int((canvas_w - box_w) / 2)
                else:
                    bx = canvas_w - margin_r - box_w

                if v_a == 0.0:
                    by = margin_v + shift_y
                elif v_a == 0.5:
                    by = int((canvas_h - box_h) / 2) - shift_y
                else:
                    by = canvas_h - margin_v - box_h - shift_y

                active_intervals.append({
                    "start": start_ms,
                    "end": end_ms,
                    "lane": lane,
                    "box_h": box_h
                })

                # 1. Shadow Box
                if style.shadow_enabled and style.bg_enabled and style.shadow_distance > 0:
                    rad = math.radians(style.shadow_angle)
                    dx = int(style.shadow_distance * math.cos(rad))
                    dy = int(style.shadow_distance * math.sin(rad))
                    path = draw_rounded_rect_path(box_w, box_h, bg_radius)
                    # \blur applies libass's gaussian blur to this vector shape, matching
                    # the soft/feathered shadow the Edit Sub preview already draws
                    # (_draw_shadow in subtitle_preview_widget.py) — previously this shape
                    # was always hard-edged and shadow_blur had no effect on the render.
                    blur_tag = f"\\blur{style.shadow_blur:.2f}" if style.shadow_blur > 0 else ""
                    lines_out.append(
                        f"Dialogue: 0,{start_ass},{end_ass},SubShadow,,0,0,0,,{{\\pos({bx + dx},{by + dy}){blur_tag}\\p1}}{path}"
                    )

                # 2. Background Box
                if style.bg_enabled:
                    path = draw_rounded_rect_path(box_w, box_h, bg_radius)
                    lines_out.append(
                        f"Dialogue: 1,{start_ass},{end_ass},SubBG,,0,0,0,,{{\\pos({bx},{by})\\p1}}{path}"
                    )

                # 3. Text Lines
                for i, line in enumerate(wrapped_lines):
                    an, lx, ly = _line_anchor_pos(bx, by, txt_w, line_h, spacing, i)
                    esc_line = _ass_escape_text(line)
                    lines_out.append(
                        f"Dialogue: 2,{start_ass},{end_ass},Default,,0,0,0,,{{\\an{an}\\pos({lx},{ly})}}{esc_line}"
                    )
        finally:
            fm = None
            font = None

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines_out))


# ---------------------------------------------------------------------------
# Subtitle rendering — SRT -> ASS pinned to a fixed 1280x720 authoring space
# ---------------------------------------------------------------------------

# Every subtitle path — convert_srt_to_ass_simple(), the rounded-box generator
# convert_srt_to_ass(), and the Edit Sub preview widget — works in the same
# height-normalized authoring space (height = 720, width matched to output
# aspect ratio) so preview and exported video share one exact scale across
# 720p, 1080p, and 9:16 vertical outputs.
SUB_REF_W, SUB_REF_H = 1280, 720

_ASS_FONT_RATIO_LOCK = threading.Lock()
_ASS_FONT_RATIO_CACHE: dict[tuple[str, bool, bool], tuple[float, Optional[float]]] = {}
_WIN_FONT_REGISTRY_INDEX: Optional[dict[str, str]] = None
_CUSTOM_FONT_SIGNATURE: Optional[tuple] = None
_CUSTOM_FONT_RATIO_INDEX: dict[str, tuple[float, Optional[float]]] = {}


def compute_subtitle_ref_res(video_w: int, video_h: int) -> tuple[int, int]:
    """Return normalized subtitle authoring (PlayResX, PlayResY).

    Normalizes height to SUB_REF_H (720) while preserving output aspect ratio:
      - 1280x720 and 1920x1080 (16:9) -> (1280, 720)
      - 720x1280 and 1080x1920 (9:16) -> (405, 720)
    """
    if video_w <= 0 or video_h <= 0:
        return SUB_REF_W, SUB_REF_H
    ref_h = SUB_REF_H
    ref_w = max(128, int(round(ref_h * (float(video_w) / float(video_h)))))
    return ref_w, ref_h


def _norm_font_key(name: str) -> str:
    return " ".join((name or "").strip().lower().split())


def _parse_sfnt_face(
    data: bytes, offset: int
) -> tuple[Optional[float], Optional[float], set[str], set[str]]:
    """Parse one SFNT (TTF/OTF) face at `offset` and return
    (win_cell_ratio, mid_offset_ratio, full_names, family_names).

    `win_cell_ratio` = `(usWinAscent + usWinDescent) / unitsPerEm`.
    `mid_offset_ratio` = `(usWinAscent - usWinDescent) / (2 * unitsPerEm)` —
    the distance from libass's \\an5 vertical anchor to the text baseline in EM units.
    """
    n_bytes = len(data)
    if offset < 0 or offset + 12 > n_bytes:
        return None, None, set(), set()
    sfnt_ver = data[offset : offset + 4]
    if sfnt_ver not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"typ1"):
        return None, None, set(), set()
    num_tables = struct.unpack_from(">H", data, offset + 4)[0]
    if num_tables <= 0 or num_tables > 256 or offset + 12 + num_tables * 16 > n_bytes:
        return None, None, set(), set()

    tables: dict[bytes, tuple[int, int]] = {}
    for i in range(num_tables):
        e_off = offset + 12 + i * 16
        tag = data[e_off : e_off + 4]
        t_off, t_len = struct.unpack_from(">II", data, e_off + 8)
        if t_off + t_len <= n_bytes:
            tables[tag] = (t_off, t_len)

    upem = 0
    if b"head" in tables:
        h_off, h_len = tables[b"head"]
        if h_len >= 20:
            upem = struct.unpack_from(">H", data, h_off + 18)[0]

    cell_h = 0
    asc_minus_desc: Optional[int] = None
    if b"OS/2" in tables:
        o_off, o_len = tables[b"OS/2"]
        if o_len >= 78:
            win_asc, win_desc = struct.unpack_from(">HH", data, o_off + 74)
            if win_asc + win_desc > 0:
                cell_h = win_asc + win_desc
                asc_minus_desc = int(win_asc) - int(win_desc)
    if cell_h <= 0 and b"hhea" in tables:
        hh_off, hh_len = tables[b"hhea"]
        if hh_len >= 10:
            h_asc, h_desc = struct.unpack_from(">hh", data, hh_off + 4)
            if h_asc - h_desc > 0:
                cell_h = h_asc - h_desc
                # h_desc is negative in hhea, so ascent - |descent| = h_asc + h_desc
                asc_minus_desc = int(h_asc) + int(h_desc)

    ratio: Optional[float] = None
    mid_offset_ratio: Optional[float] = None
    if upem > 0 and cell_h > 0:
        ratio = max(1.0, min(2.2, cell_h / float(upem)))
        if asc_minus_desc is not None:
            mid_offset_ratio = max(-0.5, min(1.0, asc_minus_desc / (2.0 * float(upem))))

    full_names: set[str] = set()
    family_names: set[str] = set()
    if b"name" in tables:
        nm_off, nm_len = tables[b"name"]
        if nm_len >= 6:
            count, str_off = struct.unpack_from(">HH", data, nm_off + 2)
            str_base = nm_off + str_off
            for j in range(min(count, 512)):
                rec_pos = nm_off + 6 + j * 12
                if rec_pos + 12 > nm_off + nm_len:
                    break
                plat_id, _enc_id, _lang_id, name_id, length, rel_off = struct.unpack_from(
                    ">HHHHHH", data, rec_pos
                )
                if name_id not in (1, 4, 16) or length <= 0:
                    continue
                s_start = str_base + rel_off
                s_end = s_start + length
                if s_end > nm_off + nm_len:
                    continue
                raw = data[s_start:s_end]
                try:
                    if plat_id in (0, 3):
                        decoded = raw.decode("utf-16-be", errors="ignore")
                    elif plat_id == 1:
                        decoded = raw.decode("latin-1", errors="ignore")
                    else:
                        continue
                except Exception:
                    continue
                norm = _norm_font_key(decoded)
                if norm:
                    if name_id == 4:
                        full_names.add(norm)
                    else:
                        family_names.add(norm)
    return ratio, mid_offset_ratio, full_names, family_names


def _read_font_file_faces(
    path: str,
) -> list[tuple[Optional[float], Optional[float], set[str], set[str]]]:
    """Read (win_cell_ratio, mid_offset_ratio, full_names, family_names) for all faces in a .ttf/.otf/.ttc file."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return []
    if len(data) < 12:
        return []
    magic = data[:4]
    if magic == b"ttcf":
        num_fonts = struct.unpack_from(">I", data, 8)[0]
        faces = []
        for k in range(min(num_fonts, 64)):
            if 12 + (k + 1) * 4 > len(data):
                break
            face_off = struct.unpack_from(">I", data, 12 + k * 4)[0]
            faces.append(_parse_sfnt_face(data, face_off))
        return faces
    return [_parse_sfnt_face(data, 0)]


def _get_custom_font_ratio_index() -> dict[str, tuple[float, Optional[float]]]:
    """Build/refresh {normalized_name: (ratio, mid_offset_ratio)} from bundled & user-imported fonts.
    Must be called while holding `_ASS_FONT_RATIO_LOCK`.
    """
    global _CUSTOM_FONT_SIGNATURE, _CUSTOM_FONT_RATIO_INDEX
    try:
        from core.app_paths import list_custom_font_files
        files = list_custom_font_files()
    except Exception:
        return {}

    sig_items = []
    valid_files = []
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        sig_items.append((str(p), st.st_size, st.st_mtime_ns))
        valid_files.append(p)
    sig = tuple(sig_items)
    if sig == _CUSTOM_FONT_SIGNATURE:
        return _CUSTOM_FONT_RATIO_INDEX

    # Populate full names (name_id=4) first so multi-weight files (e.g. Foo-Bold.ttf
    # vs Foo-Regular.ttf) don't let Bold steal the bare family key before Regular.
    full_idx: dict[str, tuple[float, Optional[float]]] = {}
    family_idx: dict[str, tuple[float, Optional[float]]] = {}
    for p in valid_files:
        for ratio, mid_r, full_names, family_names in _read_font_file_faces(str(p)):
            if ratio is None:
                continue
            val = (ratio, mid_r)
            for nm in full_names:
                full_idx.setdefault(nm, val)
            for nm in family_names:
                family_idx.setdefault(nm, val)

    idx = dict(family_idx)
    idx.update(full_idx)
    _CUSTOM_FONT_SIGNATURE = sig
    _CUSTOM_FONT_RATIO_INDEX = idx
    _ASS_FONT_RATIO_CACHE.clear()
    return idx


def _get_windows_font_registry_index() -> dict[str, str]:
    """Read Windows Fonts registry once into {normalized_name: absolute_font_path}."""
    global _WIN_FONT_REGISTRY_INDEX
    if _WIN_FONT_REGISTRY_INDEX is not None:
        return _WIN_FONT_REGISTRY_INDEX

    idx: dict[str, str] = {}
    if sys.platform != "win32":
        _WIN_FONT_REGISTRY_INDEX = idx
        return idx

    try:
        import winreg
    except ImportError:
        _WIN_FONT_REGISTRY_INDEX = idx
        return idx

    win_fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    user_fonts_dir = os.path.join(
        os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts"
    )
    subkey = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                count = winreg.QueryInfoKey(key)[1]
                for i in range(count):
                    val_name, val_data, _vtype = winreg.EnumValue(key, i)
                    if not isinstance(val_data, str) or not val_data.strip():
                        continue
                    fpath = os.path.expandvars(val_data.strip())
                    if not os.path.isabs(fpath):
                        cand_dirs = (
                            (user_fonts_dir, win_fonts_dir)
                            if hive == winreg.HKEY_CURRENT_USER
                            else (win_fonts_dir,)
                        )
                        resolved = None
                        for d in cand_dirs:
                            if d:
                                test_p = os.path.join(d, fpath)
                                if os.path.isfile(test_p):
                                    resolved = test_p
                                    break
                        if not resolved:
                            continue
                        fpath = resolved
                    elif not os.path.isfile(fpath):
                        continue
                    cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", str(val_name)).strip()
                    for part in cleaned.split("&"):
                        key_norm = _norm_font_key(part)
                        if key_norm and key_norm not in idx:
                            idx[key_norm] = fpath
        except OSError:
            continue

    _WIN_FONT_REGISTRY_INDEX = idx
    return idx


def get_ass_font_metrics(
    font_name: str, bold: bool = False, italic: bool = False
) -> tuple[float, Optional[float]]:
    """Return `(win_cell_ratio, mid_offset_ratio)` for `font_name`.

    - `win_cell_ratio`: `(usWinAscent + usWinDescent) / unitsPerEm`
    - `mid_offset_ratio`: `(usWinAscent - usWinDescent) / (2 * unitsPerEm)` (or None on fallback)
    """
    norm = _norm_font_key(font_name)
    if not norm:
        return 1.15, None

    cache_key = (norm, bool(bold), bool(italic))
    with _ASS_FONT_RATIO_LOCK:
        # Refresh custom-font index BEFORE checking cache so newly imported or
        # replaced fonts invalidate stale cached/fallback entries immediately.
        custom_idx = _get_custom_font_ratio_index()
        if cache_key in _ASS_FONT_RATIO_CACHE:
            return _ASS_FONT_RATIO_CACHE[cache_key]

        candidates: list[str] = []
        if bold and italic:
            candidates.extend([
                f"{norm} bold italic",
                f"{norm} bold oblique",
                f"{norm} bold",
                f"{norm} italic",
                norm,
                f"{norm} regular",
            ])
        elif bold:
            candidates.extend([f"{norm} bold", norm, f"{norm} regular"])
        elif italic:
            candidates.extend([f"{norm} italic", f"{norm} oblique", norm, f"{norm} regular"])
        else:
            candidates.extend([f"{norm} regular", norm])

        # 1. Bundled Reddit fonts & user-imported fonts
        for cand in candidates:
            if cand in custom_idx:
                metrics = custom_idx[cand]
                _ASS_FONT_RATIO_CACHE[cache_key] = metrics
                return metrics

        # 2. Windows system fonts
        reg_idx = _get_windows_font_registry_index()
        matched_path = None
        for cand in candidates:
            if cand in reg_idx:
                matched_path = reg_idx[cand]
                break
        if matched_path:
            faces = _read_font_file_faces(matched_path)
            chosen: Optional[tuple[float, Optional[float]]] = None
            # Outer loop over priority-ordered `candidates` so `.ttc` collections
            # pick the exact Bold/Italic face before falling back to Regular.
            for cand in candidates:
                for r, mid_r, full_names, family_names in faces:
                    if r is not None and (cand in full_names or cand in family_names):
                        chosen = (r, mid_r)
                        break
                if chosen is not None:
                    break
            if chosen is None:
                for r, mid_r, _fn, _fam in faces:
                    if r is not None:
                        chosen = (r, mid_r)
                        break
            if chosen is not None:
                _ASS_FONT_RATIO_CACHE[cache_key] = chosen
                return chosen

        # Fallback average for sans-serif fonts if font file cannot be located
        fallback = (1.15, None)
        _ASS_FONT_RATIO_CACHE[cache_key] = fallback
        return fallback


def get_ass_font_scale_ratio(font_name: str, bold: bool = False, italic: bool = False) -> float:
    """Return `(OS/2 usWinAscent + usWinDescent) / unitsPerEm` for `font_name`.

    Qt's `QFont.setPixelSize(S)` sets EM height = S, whereas ASS/libass sets
    Win32 cell height (`usWinAscent + usWinDescent`) = Fontsize. Multiplying
    `style.font_size` by this ratio makes libass match Qt Preview 1:1.
    """
    return get_ass_font_metrics(font_name, bold=bold, italic=italic)[0]


def _format_ass_font_size(
    font_size: float | int,
    font_name: str,
    bold: bool = False,
    italic: bool = False,
) -> str:
    """Compute libass Fontsize that matches Qt `setPixelSize(font_size)` 1:1."""
    ratio = get_ass_font_scale_ratio(font_name, bold=bold, italic=italic)
    scaled = max(1.0, float(font_size) * ratio)
    return f"{scaled:.2f}".rstrip("0").rstrip(".")


def _ass_escape_text(text: str) -> str:
    """Escape a plain subtitle line for use in an ASS Dialogue Text field."""
    text = text.replace("\\", "").replace("{", r"\{").replace("}", r"\}")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", r"\N")


_SHADOW_LEFT_ALIGN = {1, 4, 7}
_SHADOW_RIGHT_ALIGN = {3, 6, 9}
_SHADOW_BOTTOM_ALIGN = {1, 2, 3}
_SHADOW_TOP_ALIGN = {7, 8, 9}


def _shadow_layer_margins(alignment: int, margin_l: int, margin_r: int, margin_v: int,
                           dx: float, dy: float) -> tuple[int, int, int]:
    """
    Margins for a *second* style that shares the same Alignment as the main
    text but should render offset by (dx, dy) screen pixels (dx>0=right,
    dy>0=down) without using \\pos — so libass still auto-wraps/positions it
    identically to the main line (same font/width => same wrap points), and
    the shadow layer just lands shifted by the shadow angle/distance.
    Vertical offset is skipped for middle-anchored alignments (4/5/6): MarginV
    has no reliable effect on vertical centering in libass.
    """
    l, r, v = margin_l, margin_r, margin_v
    if alignment in _SHADOW_LEFT_ALIGN:
        l = max(0, int(margin_l + dx))
    elif alignment in _SHADOW_RIGHT_ALIGN:
        r = max(0, int(margin_r - dx))
    else:
        l = max(0, int(margin_l + dx))
        r = max(0, int(margin_r - dx))
    if alignment in _SHADOW_BOTTOM_ALIGN:
        v = max(0, int(margin_v - dy))
    elif alignment in _SHADOW_TOP_ALIGN:
        v = max(0, int(margin_v + dy))
    return l, r, v


def convert_srt_to_ass_simple(
    srt_path: str,
    ass_path: str,
    style: SubtitleStyle,
    audio_path: Optional[str] = None,
    video_w: int = SUB_REF_W,
    video_h: int = SUB_REF_H,
) -> None:
    """
    Wrap an SRT into an ASS whose PlayRes is the fixed 1280x720 authoring space,
    with a single Default style derived from `style`. Used for every subtitle
    style except rounded-corner backgrounds (those go through convert_srt_to_ass).

    Why this exists: handing a raw .srt straight to FFmpeg's `subtitles` filter
    makes libass invent a ~384x288 script. FontSize / Outline / MarginV are then
    interpreted in that tiny space and render ~2.5x larger than the preview.

    Text drop-shadow (shadow_enabled, no background box) is rendered as a
    *separate* styled dialogue line underneath the main text, offset via
    margins and blurred with libass's \\blur tag — matching the soft, angled
    shadow the Edit Sub preview already draws (_draw_shadow). The old
    approach (ASS's built-in Shadow=1/2/3 style field) was always a hard,
    fixed-diagonal copy with no blur and no angle control.
    """
    import math
    from core.srt_service import SrtService

    entries = SrtService.parse(srt_path)
    wbw_mode = _get_word_caption_mode(style)
    word_groups = None
    if entries and wbw_mode == "one_word":
        from core.word_aligner import align_entries_to_words
        entries = align_entries_to_words(
            entries,
            audio_path=audio_path,
            max_words=getattr(style, "one_word_max_words", 1),
            uppercase=getattr(style, "one_word_uppercase", True),
            strip_punct=getattr(style, "one_word_strip_punct", True),
            audio_sync=getattr(style, "one_word_audio_sync", True),
        )
    elif entries and wbw_mode in ("highlight", "accumulate"):
        from core.word_aligner import align_entries_to_word_groups
        word_groups = align_entries_to_word_groups(
            entries,
            audio_path=audio_path,
            max_words_per_group=getattr(style, "word_group_max_words", 0),
            uppercase=getattr(style, "one_word_uppercase", False),
            strip_punct=getattr(style, "one_word_strip_punct", False),
            audio_sync=getattr(style, "one_word_audio_sync", True),
        )

    primary = color_to_ass(style.font_color, 1.0)
    outline_col = color_to_ass(style.stroke_color, 1.0)
    outline_w = int(style.stroke_width) if style.stroke_enabled else 0
    border_style = 3 if style.bg_enabled else 1  # 3 = opaque box, 1 = outline only

    # Real shadow (this function's scope) only applies to plain text, matching
    # what the preview does: a background box gets its own shadow treatment in
    # convert_srt_to_ass instead (square boxes here stay shadow-less, as before,
    # to avoid the hard box-coloured "tail" artefact fixed earlier).
    use_shadow_layer = style.shadow_enabled and not style.bg_enabled and style.shadow_distance >= 0

    if style.bg_enabled:
        back_col = color_to_ass(style.bg_color, style.bg_opacity)
    else:
        back_col = "&H00000000"
    shadow_val = 0  # the real shadow, if any, is the separate ShadowFX layer below

    # v4.00+ ASS uses numpad alignment (1-9) directly — the same convention as
    # style.alignment, so there is no remap (the old keypad->SSA-legacy map was
    # wrong for this context and broke top/middle alignment).
    alignment = style.alignment if style.alignment in range(1, 10) else 2

    margin_l = style.margin_l + style.bg_padding_x
    margin_r = style.margin_r + style.bg_padding_x
    margin_v = style.margin_v + style.bg_padding_y

    play_res_x, play_res_y = compute_subtitle_ref_res(video_w, video_h)
    is_bold = bool(getattr(style, "font_bold", False))
    is_italic = bool(getattr(style, "font_italic", False))
    bold_flag = -1 if is_bold else 0
    italic_flag = -1 if is_italic else 0
    safe_font_name = _safe_ass_font_name(style.font_name)
    ass_font_size = _format_ass_font_size(style.font_size, style.font_name, bold=is_bold, italic=is_italic)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{safe_font_name},{ass_font_size},{primary},&H000000FF,{outline_col},{back_col},"
        f"{bold_flag},{italic_flag},0,0,100,100,0,0,{border_style},{outline_w},{shadow_val},{alignment},"
        f"{margin_l},{margin_r},{margin_v},1",
    ]

    blur_tag = ""
    if use_shadow_layer:
        shadow_col = color_to_ass(style.shadow_color, style.shadow_opacity)
        rad = math.radians(style.shadow_angle)
        dx = style.shadow_distance * math.cos(rad)
        dy = style.shadow_distance * math.sin(rad)
        sh_l, sh_r, sh_v = _shadow_layer_margins(alignment, margin_l, margin_r, margin_v, dx, dy)
        lines.append(
            f"Style: ShadowFX,{safe_font_name},{ass_font_size},{shadow_col},&H000000FF,&H00000000,&H00000000,"
            f"{bold_flag},{italic_flag},0,0,100,100,0,0,1,0,0,{alignment},{sh_l},{sh_r},{sh_v},1"
        )
        if style.shadow_blur > 0:
            blur_tag = f"{{\\blur{style.shadow_blur:.2f}}}"

    lines += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]

    if word_groups is not None:
        base_bgr = _ass_inline_bgr(style.font_color, "#FFFFFF")
        hl_bgr = _ass_inline_bgr(getattr(style, "word_highlight_color", "#FFE600"), "#FFE600")
        dim_unspoken = bool(getattr(style, "word_dim_unspoken", False))
        hl_latest = bool(getattr(style, "word_highlight_latest", True))
        fixed_pos = bool(getattr(style, "word_accumulate_fixed_pos", False))
        for grp in word_groups:
            indexed = [(i, w.text) for i, w in enumerate(grp.words)]
            if not indexed:
                continue
            for j, w_span in enumerate(grp.words):
                we_ms = grp.end_ms if j == len(grp.words) - 1 else grp.words[j + 1].start_ms
                if we_ms <= w_span.start_ms:
                    continue
                ws_ass = _ms_to_ass(w_span.start_ms)
                we_ass = _ms_to_ass(we_ms)
                sub_words = indexed if (wbw_mode == "highlight" or fixed_pos) else indexed[: j + 1]
                text = _format_ass_word_line(
                    sub_words,
                    j,
                    mode=wbw_mode,
                    base_bgr=base_bgr,
                    hl_bgr=hl_bgr,
                    dim_unspoken=dim_unspoken,
                    hl_latest=hl_latest,
                    fixed_pos=fixed_pos,
                )
                if not text:
                    continue
                if use_shadow_layer:
                    sh_text = _format_ass_word_line(
                        sub_words,
                        j,
                        mode=wbw_mode,
                        base_bgr=base_bgr,
                        hl_bgr=hl_bgr,
                        dim_unspoken=dim_unspoken,
                        hl_latest=hl_latest,
                        fixed_pos=fixed_pos,
                        for_shadow=True,
                        shadow_opacity=float(getattr(style, "shadow_opacity", 0.8)),
                    )
                    lines.append(f"Dialogue: 0,{ws_ass},{we_ass},ShadowFX,,0,0,0,,{blur_tag}{sh_text}")
                    lines.append(f"Dialogue: 1,{ws_ass},{we_ass},Default,,0,0,0,,{text}")
                else:
                    lines.append(f"Dialogue: 0,{ws_ass},{we_ass},Default,,0,0,0,,{text}")
    else:
        for e in entries:
            text = _ass_escape_text(e.text)
            if not text:
                continue
            start_ass, end_ass = srt_time_to_ass(e.start_time), srt_time_to_ass(e.end_time)
            if use_shadow_layer:
                # Layer 0 draws first (underneath); Default below is bumped to Layer 1.
                lines.append(f"Dialogue: 0,{start_ass},{end_ass},ShadowFX,,0,0,0,,{blur_tag}{text}")
                lines.append(f"Dialogue: 1,{start_ass},{end_ass},Default,,0,0,0,,{text}")
            else:
                lines.append(f"Dialogue: 0,{start_ass},{end_ass},Default,,0,0,0,,{text}")

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def _escape_ffmpeg_filter_path(path: str) -> str:
    """Escape a filesystem path for FFmpeg single-quoted filter options."""
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "'\\\\\\''")


def _build_subtitle_filter(srt_path: str, style: SubtitleStyle, video_w: int = 1280, video_h: int = 720) -> str:
    """Build FFmpeg `subtitles=...` filter using height-normalized PlayRes matching Preview."""
    if not srt_path or not os.path.exists(srt_path):
        return ""

    from core.app_paths import get_custom_fonts_dir, list_custom_font_files

    fontsdir_opt = ""
    try:
        if list_custom_font_files():
            fdir = _escape_ffmpeg_filter_path(str(get_custom_fonts_dir()))
            fontsdir_opt = f":fontsdir='{fdir}'"
    except Exception:
        fontsdir_opt = ""

    if srt_path.lower().endswith(".ass"):
        safe = _escape_ffmpeg_filter_path(srt_path)
        return f"subtitles='{safe}'{fontsdir_opt}"

    # Convert the SRT to an ASS pinned to the normalized authoring space
    # (height=720, width matched to aspect ratio) so export matches Preview 1:1.
    ass_path = os.path.splitext(srt_path)[0] + ".auto.ass"
    try:
        convert_srt_to_ass_simple(srt_path, ass_path, style, video_w=video_w, video_h=video_h)
        target = ass_path
    except Exception as exc:
        _dbg(f"[subtitle] SRT->ASS conversion failed ({exc}); using raw SRT")
        target = srt_path

    safe = _escape_ffmpeg_filter_path(target)
    return f"subtitles='{safe}'{fontsdir_opt}"


# ---------------------------------------------------------------------------
# FFmpeg render command builder
# ---------------------------------------------------------------------------

_STALE_TEMP_CLEANED = False
_STALE_TEMP_LOCK = threading.Lock()


def cleanup_stale_temp_dirs(max_age_sec: float = 86400.0) -> int:
    """Remove orphaned encomie_sub_* / encomie_batch_cache_* temp directories older than max_age_sec."""
    removed = 0
    try:
        tmp_root = Path(tempfile.gettempdir())
        cutoff = time.time() - max_age_sec
        for entry in tmp_root.iterdir():
            if not (entry.name.startswith("encomie_sub_") or entry.name.startswith("encomie_batch_cache_")):
                continue
            try:
                if entry.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(entry)):
                    continue
                st = entry.lstat()
                if not entry.is_dir():
                    continue
                if st.st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


def _can_stream_copy_audio(audio_path: str) -> bool:
    """Return True if audio_path is an ISO-BMFF .m4a AAC file safe for -c:a copy into MP4."""
    if not audio_path or not os.path.exists(audio_path):
        return False
    if Path(audio_path).suffix.lower() != ".m4a":
        return False
    try:
        data = _probe_media_cached(audio_path)
    except Exception:
        return False
    if not data:
        return False
    for st in data.get("streams", []):
        if st.get("codec_type") == "audio":
            return str(st.get("codec_name", "")).lower() == "aac"
    return False


def _build_video_encoder_flags(vcodec: str, use_gpu: bool, cpu: dict) -> tuple[list[str], list[str]]:
    """Return (quality_flags, preset_flags) tuned for NVENC, Intel QSV, AMD AMF, or CPU."""
    vc = str(vcodec or "").lower()
    if use_gpu and "nvenc" in vc:
        if cpu.get("surfaces_override"):
            surfaces = str(cpu["surfaces_override"])
        else:
            surfaces = "24" if cpu.get("mode") in ("ultra_turbo", "turbo") else "12"
        # Calibrated CQ so VBR output size stays lean (~same as legacy -qp 23)
        # while keeping the higher NVENC throughput: AV1 uses a wider 0-63 CQ scale.
        cq_val = "30" if "av1" in vc else "26"
        quality_flags = ["-rc", "vbr", "-cq", cq_val, "-b:v", "0", "-surfaces", surfaces]
        preset_flags = ["-preset", "p4"]
    elif use_gpu and "_qsv" in vc:
        quality_flags = ["-global_quality", "23"]
        preset_flags = ["-preset", "veryfast"]
    elif use_gpu and "_amf" in vc:
        quality_flags = ["-rc", "cqp", "-qp_i", "23", "-qp_p", "23"]
        preset_flags = ["-quality", "speed"]
    else:
        quality_flags = ["-crf", "23"]
        preset_flags = ["-preset", "veryfast" if vc == "libx264" else "fast"]
    return quality_flags, preset_flags


def _is_video_path(path: str) -> bool:
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


_CHROMA_UV_SCALE = 0.62
_CHROMA_DOMINANCE_MIN = 25


def parse_chroma_key_color(color_val: Optional[str]) -> tuple[int, int, int, str]:
    """Normalize a chroma-key hex color into ``(r, g, b, '0xRRGGBB')``.

    Accepts ``#RRGGBB``, ``0xRRGGBB``, or bare ``RRGGBB`` (with optional whitespace).
    Falls back to pure green ``(0, 255, 0, '0x00FF00')`` on ``None`` or malformed input.
    """
    raw = str(color_val or "").strip()
    if raw.startswith("#"):
        hex_val = raw[1:]
    elif raw.lower().startswith("0x"):
        hex_val = raw[2:]
    else:
        hex_val = raw
    if len(hex_val) == 6:
        try:
            r_val = int(hex_val[0:2], 16)
            g_val = int(hex_val[2:4], 16)
            b_val = int(hex_val[4:6], 16)
            return r_val, g_val, b_val, f"0x{hex_val.upper()}"
        except ValueError:
            pass
    return 0, 255, 0, "0x00FF00"


def classify_chroma_key_color(color_val: Optional[str]) -> tuple[str, Optional[str]]:
    """Classify a key color into ``(filter_mode, spill_type)``.

    - Saturated green (``G >= max(R, B) + 25``) -> ``('chromakey', 'green')``
    - Saturated blue  (``B >= max(R, G) + 25``) -> ``('chromakey', 'blue')``
    - Neutral / dark / other colors (e.g. ``#000000``, ``#FFFFFF``, red)
      -> ``('colorkey', None)`` so black/white screens stay RGB-keyed and
      never receive accidental green despill.
    """
    r_val, g_val, b_val, _ = parse_chroma_key_color(color_val)
    if g_val >= max(r_val, b_val) + _CHROMA_DOMINANCE_MIN:
        return "chromakey", "green"
    if b_val >= max(r_val, g_val) + _CHROMA_DOMINANCE_MIN:
        return "chromakey", "blue"
    return "colorkey", None


def map_chromakey_uv_params(similarity: float, blend: float) -> tuple[float, float]:
    """Map UI similarity/blend (0..1 RGB scale) to calibrated FFmpeg YUV chromakey params."""
    uv_sim = max(0.01, min(1.0, float(similarity) * _CHROMA_UV_SCALE))
    uv_blend = max(0.0, min(1.0, float(blend) * _CHROMA_UV_SCALE))
    return uv_sim, uv_blend


def _build_layer_filter_spec(
    layer,
    resolved_path: str,
    *,
    target_w: int,
    target_h: int,
    is_edit_sub: bool,
    fps_str: str,
    target_fps_num: float,
    temp_dir: Optional[Path],
) -> tuple[str, str, bool]:
    """Compute (filter_chain_without_input_pad, overlay_pos_expr, needs_alpha) for a layer."""
    speed_val = getattr(layer, "speed", 100)
    layer_speed_factor = (speed_val / 100.0) if (speed_val != 100 and speed_val > 0) else 1.0
    if speed_val != 100 and speed_val > 0:
        pts_filter = f"setpts=(PTS-STARTPTS)/{layer_speed_factor:.3f},"
    else:
        pts_filter = "setpts=PTS-STARTPTS,"

    layer_fps_filter = ""
    if _is_video_path(resolved_path):
        layer_src_fps = probe_fps(resolved_path)
        layer_eff_fps = layer_src_fps * layer_speed_factor
        if target_fps_num > 0 and fps_str and layer_eff_fps > target_fps_num * 1.05:
            layer_fps_filter = f"fps={fps_str},"

    chroma_filter = ""
    chroma_key_only = ""
    despill_filter = ""
    chroma_mode = ""
    if getattr(layer, "chroma_key_enabled", False):
        sim = max(0.01, min(1.0, float(getattr(layer, "chroma_key_similarity", 0.38))))
        blend = max(0.0, min(1.0, float(getattr(layer, "chroma_key_blend", 0.08))))
        color_val = getattr(layer, "chroma_key_color", "#00FF00")
        _r, _g, _b, color_hex = parse_chroma_key_color(color_val)
        chroma_mode, spill_type = classify_chroma_key_color(color_val)
        if chroma_mode == "chromakey":
            uv_sim, uv_blend = map_chromakey_uv_params(sim, blend)
            chroma_key_only = f"chromakey={color_hex}:{uv_sim:.2f}:{uv_blend:.2f},"
        else:
            chroma_key_only = f"colorkey={color_hex}:{sim:.2f}:{blend:.2f},"

        spill = max(0.0, min(1.0, float(getattr(layer, "chroma_key_spill", 0.0) or 0.0)))
        if spill > 0.001 and spill_type == "green":
            despill_filter = f"despill=type=green:mix=0.5:green=-{spill:.2f}:blue=0,"
        elif spill > 0.001 and spill_type == "blue":
            despill_filter = f"despill=type=blue:mix=0.5:green=0:blue=-{spill:.2f},"
        chroma_filter = f"{chroma_key_only}{despill_filter}"

    luma_filter = ""
    if not chroma_filter and getattr(layer, "luma_key_enabled", False):
        lt = max(0.0, min(1.0, getattr(layer, "luma_key_threshold", 0.10)))
        lo = max(0.0, min(1.0, getattr(layer, "luma_key_tolerance", 0.05)))
        ls = max(0.0, min(1.0, getattr(layer, "luma_key_softness", 0.05)))
        luma_filter = f"lumakey=threshold={lt:.3f}:tolerance={lo:.3f}:softness={ls:.3f},"

    lw_orig, lh_orig = probe_resolution(resolved_path)

    if is_edit_sub:
        ws_w_virt = float(target_w)
        ws_h_virt = float(target_h)
    else:
        ws_w_virt = 400.0
        ws_h_virt = (400.0 * target_h / target_w) if target_w else 225.0

    crop_t = getattr(layer, "crop_t", 0)
    crop_b = getattr(layer, "crop_b", 0)
    crop_l = getattr(layer, "crop_l", 0)
    crop_r = getattr(layer, "crop_r", 0)

    if layer.size <= 150:
        max_w_virt = ws_w_virt * (layer.size / 100.0)
        max_h_virt = ws_h_virt * (layer.size / 100.0)
        scale_factor_virt = min(max_w_virt / float(lw_orig), max_h_virt / float(lh_orig)) if lw_orig > 0 and lh_orig > 0 else 1.0
        layer_w_virt = lw_orig * scale_factor_virt
        layer_h_virt = lh_orig * scale_factor_virt
    else:
        layer_w_virt = float(layer.size)
        layer_h_virt = layer_w_virt * lh_orig / float(lw_orig) if lw_orig > 0 else float(layer.size)

    actual_crop_l = max(0, min(lw_orig - 10, int(lw_orig * (crop_l / float(layer_w_virt))))) if layer_w_virt > 0 else 0
    actual_crop_r = max(0, min(lw_orig - actual_crop_l - 10, int(lw_orig * (crop_r / float(layer_w_virt))))) if layer_w_virt > 0 else 0
    actual_crop_t = max(0, min(lh_orig - 10, int(lh_orig * (crop_t / float(layer_h_virt))))) if layer_h_virt > 0 else 0
    actual_crop_b = max(0, min(lh_orig - actual_crop_t - 10, int(lh_orig * (crop_b / float(layer_h_virt))))) if layer_h_virt > 0 else 0

    crop_filter = ""
    if actual_crop_t > 0 or actual_crop_b > 0 or actual_crop_l > 0 or actual_crop_r > 0:
        crop_filter = f"crop=iw-{actual_crop_l}-{actual_crop_r}:ih-{actual_crop_t}-{actual_crop_b}:{actual_crop_l}:{actual_crop_t},"

    cropped_w_virt = max(10.0, layer_w_virt - crop_l - crop_r)
    pixel_w = int(target_w * (cropped_w_virt / ws_w_virt))
    pixel_w = max(4, (pixel_w // 2) * 2)

    blur_sigma = getattr(layer, "blur", 0.0)
    blur_filter = f"gblur=sigma={blur_sigma:.2f}:steps=2," if blur_sigma > 0.001 else ""

    _cg = _build_color_filter(
        getattr(layer, "color_grade", None),
        temp_dir=temp_dir,
        allow_vignette=False,
    )
    grade_filter = f"{_cg}," if _cg else ""

    needs_rgba = (
        bool(despill_filter)
        or bool(grade_filter)
        or (bool(chroma_filter) and chroma_mode == "colorkey")
    )
    _mask_obj = getattr(layer, "mask", None)
    _has_mask = bool(_mask_obj and hasattr(_mask_obj, "is_active") and _mask_obj.is_active())
    needs_alpha = needs_rgba or bool(chroma_filter) or bool(luma_filter) or bool(blur_filter) or (layer.opacity < 0.999) or _has_mask
    if needs_rgba:
        layer_fmt = "rgba"
    elif needs_alpha:
        layer_fmt = "yuva420p"
    else:
        layer_fmt = "yuv420p"

    if layer.opacity >= 0.999:
        opacity_filter = ""
    elif needs_rgba:
        opacity_filter = f"colorchannelmixer=aa={layer.opacity:.2f},"
    else:
        opacity_filter = f"lut=a='val*{layer.opacity:.2f}',"

    cropped_src_w = max(0, lw_orig - actual_crop_l - actual_crop_r) if lw_orig > 0 else 0
    if chroma_filter:
        # Quality-first order for Chroma Key:
        # Key (+ despill) at full cropped resolution BEFORE scaling so downscaling
        # never blends green/blue background pixels into foreground edges (eliminates
        # green halo / fringe). Short loops are cached via FFV1 Alpha-Loop Pre-bake.
        scale_after_key = f"scale={pixel_w}:-2:flags=bilinear,"
        if chroma_mode == "chromakey":
            post_key_fmt = f"format={layer_fmt}," if needs_rgba else ""
            chain = (
                f"{crop_filter}{pts_filter}{layer_fps_filter}"
                f"{chroma_key_only}{post_key_fmt}{despill_filter}"
                f"{scale_after_key}{blur_filter}{grade_filter}{opacity_filter}setsar=1"
            )
        else:
            chain = (
                f"{crop_filter}{pts_filter}{layer_fps_filter}"
                f"format={layer_fmt},{chroma_filter}"
                f"{scale_after_key}{blur_filter}{grade_filter}{opacity_filter}setsar=1"
            )
    else:
        if needs_alpha and cropped_src_w > 0 and pixel_w <= cropped_src_w:
            fmt_scale_filter = f"scale={pixel_w}:-2:flags=fast_bilinear,format={layer_fmt},"
        else:
            fmt_scale_filter = f"format={layer_fmt},scale={pixel_w}:-2:flags=fast_bilinear,"

        chain = (
            f"{crop_filter}{pts_filter}{layer_fps_filter}{fmt_scale_filter}"
            f"{luma_filter}{blur_filter}{grade_filter}{opacity_filter}setsar=1"
        )

    scale_x = target_w / ws_w_virt
    scale_y = target_h / ws_h_virt
    ml = int(layer.margin_l * scale_x)
    mr = int(layer.margin_r * scale_x)
    mt = int(layer.margin_t * scale_y)
    mb = int(layer.margin_b * scale_y)

    layer_w_pixel = int(layer_w_virt * scale_x)
    layer_h_pixel = int(layer_h_virt * scale_y)
    crop_l_pixel = int(crop_l * scale_x)
    crop_t_pixel = int(crop_t * scale_y)

    if layer.position == 4:
        overlay_pos = f"x=trunc((W-{layer_w_pixel})/2)+trunc(({ml}-({mr}))/2)+{crop_l_pixel}:y=trunc((H-{layer_h_pixel})/2)+trunc(({mt}-({mb}))/2)+{crop_t_pixel}"
    elif layer.position == 0:
        overlay_pos = f"x=W-{layer_w_pixel}-({mr})+{crop_l_pixel}:y=H-{layer_h_pixel}-({mb})+{crop_t_pixel}"
    elif layer.position == 1:
        overlay_pos = f"x=({ml})+{crop_l_pixel}:y=H-{layer_h_pixel}-({mb})+{crop_t_pixel}"
    elif layer.position == 2:
        overlay_pos = f"x=W-{layer_w_pixel}-({mr})+{crop_l_pixel}:y=({mt})+{crop_t_pixel}"
    else:
        overlay_pos = f"x=({ml})+{crop_l_pixel}:y=({mt})+{crop_t_pixel}"

    return chain, overlay_pos, needs_alpha


def _prebake_static_image_run(
    run_items: list[tuple[object, str]],
    *,
    target_w: int,
    target_h: int,
    is_edit_sub: bool,
    temp_dir: Path,
    run_idx: int,
) -> Optional[str]:
    """Composite >=2 contiguous static image layers into 1 full-frame transparent PNG via 1-frame FFmpeg.

    Returns the baked PNG path on success, or None to fall back to per-layer live overlays.
    """
    if len(run_items) < 2:
        return None
    out_png = temp_dir / f"baked_static_{run_idx}.png"
    cmd = [
        FFMPEG_PATH, "-y",
        "-f", "lavfi", "-i", f"color=c=black@0.0:s={target_w}x{target_h}:d=1,format=rgba",
    ]
    filter_parts: list[str] = ["[0:v]format=rgba[sb_0]"]
    cur = "sb_0"
    for i, (layer, resolved_path) in enumerate(run_items):
        if not os.path.exists(resolved_path):
            return None
        cmd.extend(["-i", resolved_path])
        in_idx = i + 1
        chain, overlay_pos, _ = _build_layer_filter_spec(
            layer,
            resolved_path,
            target_w=target_w,
            target_h=target_h,
            is_edit_sub=is_edit_sub,
            fps_str="",
            target_fps_num=0.0,
            temp_dir=temp_dir,
        )
        l_out = f"sl_{i}"
        nxt = f"sb_{i + 1}"
        filter_parts.append(f"[{in_idx}:v]{chain},format=rgba[{l_out}]")
        filter_parts.append(f"[{cur}][{l_out}]overlay={overlay_pos}:format=auto[{nxt}]")
        cur = nxt

    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", f"[{cur}]",
        "-frames:v", "1",
        "-pix_fmt", "rgba",
        str(out_png),
    ])
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if res.returncode == 0 and out_png.is_file() and out_png.stat().st_size > 0:
            return str(out_png)
    except Exception as exc:
        _dbg(f"[prebake] Static image merge failed (falling back): {exc}")
    return None


def _has_disk_headroom(directory: Path, min_free_bytes: int = 1500 * 1024 * 1024) -> bool:
    """Return True if the filesystem hosting `directory` has at least min_free_bytes free."""
    try:
        probe = directory
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        return shutil.disk_usage(str(probe)).free >= min_free_bytes
    except OSError:
        return False


_PREBAKE_KEY_LOCKS_GUARD = threading.Lock()
_PREBAKE_KEY_LOCKS: dict[str, threading.Lock] = {}


def _get_prebake_key_lock(cache_key: str) -> threading.Lock:
    with _PREBAKE_KEY_LOCKS_GUARD:
        lk = _PREBAKE_KEY_LOCKS.get(cache_key)
        if lk is None:
            lk = threading.Lock()
            _PREBAKE_KEY_LOCKS[cache_key] = lk
        return lk


def _normalize_chain_for_cache_key(chain: str, layer) -> str:
    """Strip dynamic temp .cube paths from chain and replace with stable color_grade signature."""
    cg = getattr(layer, "color_grade", None)
    cg_sig = ""
    if cg is not None:
        try:
            cg_sig = json.dumps(
                cg.to_dict() if hasattr(cg, "to_dict") else vars(cg),
                sort_keys=True,
                default=str,
            )
        except Exception:
            cg_sig = repr(cg)
    # Replace lut3d=file='...' with stable token so different temp_dir paths hit the same cache
    norm = re.sub(r"lut3d=file='[^']*'", f"lut3d=<{cg_sig}>", chain)
    return norm


def _prebake_short_loop_layer(
    layer,
    resolved_path: str,
    *,
    chain: str,
    needs_alpha: bool,
    target_fps_num: float,
    fps_str: str,
    expected_out_duration: float,
    use_gpu: bool,
    vcodec: str,
    cache_dir: Path,
    layer_idx: int,
) -> Optional[str]:
    """Pre-bake 1 loop cycle of a short filtered video overlay (opaque OR alpha) into a cached clip.

    Only activates when:
      - source duration is between 0.5s and 45s (alpha) / 60s (opaque),
      - expected output duration loops the clip >= 3x,
      - cache_dir has >= 1.5 GB free headroom.
    Uses lossless FFV1 yuva420p (.mkv, -level 3 -slices 4) for alpha loops so FFmpeg
    decodes multi-threaded straight into YUVA420P without per-frame colorkey/despill/scale.
    Thread-safe & atomic so parallel chunks and batch jobs share the exact same cached file.
    """
    if expected_out_duration <= 0 or not _has_disk_headroom(cache_dir):
        return None
    try:
        src_dur = probe_duration(resolved_path)
    except Exception:
        return None
    max_src_dur = 45.0 if needs_alpha else 60.0
    if not (0.5 <= src_dur <= max_src_dur):
        return None
    speed_val = getattr(layer, "speed", 100)
    speed_factor = (speed_val / 100.0) if (speed_val != 100 and speed_val > 0) else 1.0
    eff_loop_dur = src_dur / speed_factor
    if eff_loop_dur <= 0 or expected_out_duration < eff_loop_dur * 3.0:
        return None

    try:
        st = os.stat(resolved_path)
        file_sig = f"{os.path.abspath(resolved_path)}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        file_sig = os.path.abspath(resolved_path)

    use_nvenc = (not needs_alpha) and use_gpu and "nvenc" in str(vcodec or "").lower()
    norm_chain = _normalize_chain_for_cache_key(chain, layer)
    key_raw = f"{file_sig}|{norm_chain}|{fps_str}|{int(needs_alpha)}|{int(use_nvenc)}"
    cache_key = hashlib.sha256(key_raw.encode("utf-8", errors="ignore")).hexdigest()[:16]

    cache_dir.mkdir(parents=True, exist_ok=True)
    if needs_alpha:
        out_path = cache_dir / f"baked_alpha_{cache_key}.mkv"
        enc_flags = ["-c:v", "ffv1", "-level", "3", "-slices", "4", "-pix_fmt", "yuva420p"]
    else:
        out_path = cache_dir / f"baked_opaque_{cache_key}.mp4"
        enc_flags = (
            ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "vbr", "-cq", "18", "-b:v", "0", "-pix_fmt", "yuv420p"]
            if use_nvenc
            else ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p"]
        )

    # Fast path: already baked by another chunk or earlier batch job
    if out_path.is_file() and out_path.stat().st_size > 0:
        return str(out_path)

    key_lock = _get_prebake_key_lock(cache_key)
    with key_lock:
        if out_path.is_file() and out_path.stat().st_size > 0:
            return str(out_path)
        tmp_path = cache_dir / f".tmp_{os.getpid()}_{threading.get_ident()}_{out_path.name}"
        cmd = [
            FFMPEG_PATH, "-y",
            "-i", resolved_path,
            "-vf", chain,
            "-an",
            *enc_flags,
        ]
        if target_fps_num > 0 and fps_str:
            cmd.extend(["-r", fps_str])
        cmd.append(str(tmp_path))
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, out_path)
                return str(out_path)
        except Exception as exc:
            _dbg(f"[prebake] Short loop pre-bake failed (falling back): {exc}")
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
    return None


def _probe_video_codec(path: str) -> str:
    """Return lowercase video codec name (e.g. 'h264', 'hevc', 'av1') via cached ffprobe."""
    if not path or not os.path.exists(path):
        return ""
    data = _probe_media_cached(path)
    if not data:
        return ""
    for st in data.get("streams", []):
        if st.get("codec_type") == "video":
            return str(st.get("codec_name") or "").lower()
    return ""


def _try_build_vulkan_bg_pipeline(
    bg_video: str,
    *,
    config: RenderConfig,
    target_w: int,
    target_h: int,
    bg_w: int,
    bg_h: int,
    zoom_factor: float,
    speed_factor: float,
    pts_expr: str,
    fps_str: str,
    target_fps_num: float,
    bg_eff_fps: float,
    bg_blur: float,
    temp_dir: Optional[Path],
) -> Optional[tuple[list[str], list[str], list[str]]]:
    """Return (pre_cmd_args, bg_hw_input_args, vf_parts) for Vulkan GPU BG pipeline, or None.

    Automatically enables hardware Vulkan decode + libplacebo (scale/contain + 3D LUT) +
    gblur_vulkan on supported GPUs when config.use_gpu is True and a GPU-heavy BG op is active.
    Falls back cleanly to None (CPU pipeline) on unsupported GPUs, Free CPU mode, or exotic codecs.
    """
    if not config.use_gpu:
        return None
    if abs(zoom_factor - 1.0) >= 0.001:
        return None

    from utils.gpu_detect import has_vulkan_libplacebo
    if not has_vulkan_libplacebo(FFMPEG_PATH):
        return None

    vcodec_in = _probe_video_codec(bg_video)
    if vcodec_in not in ("h264", "hevc", "av1"):
        return None

    cg = getattr(config, "bg_color_grade", None)
    has_cg = bool(cg and cg.is_active())
    cube_path_esc = ""
    curve_frag = ""
    vignette_frag = ""
    if has_cg:
        from core.color_lut import has_any_curve, has_vignette, is_basic_default, vignette_angle_rad, write_cube_lut
        from core.curves import bake_points, format_points, is_identity
        if is_basic_default(cg):
            if has_any_curve(cg):
                parts = [
                    f"{ch}='{format_points(bake_points(pts))}'"
                    for ch, pts in cg._channels()
                    if not is_identity(pts)
                ]
                if parts:
                    curve_frag = "curves=interp=pchip:" + ":".join(parts)
        else:
            lut_dir = Path(temp_dir) if temp_dir is not None else (Path(tempfile.gettempdir()) / "encomie_luts")
            cube_path = write_cube_lut(cg, lut_dir, size=17)
            cube_path_esc = _escape_ffmpeg_filter_path(str(cube_path))
        if has_vignette(cg):
            angle = vignette_angle_rad(
                cg.vignette_amount,
                cg.vignette_midpoint,
                getattr(cg, "vignette_feather", 75.0),
            )
            if angle > 0.001:
                vignette_frag = f"vignette=angle={angle:.4f}:eval=init"

    is_highres = (bg_w > target_w) or (bg_h > target_h)
    needs_gpu_op = bool(cube_path_esc) or (bg_blur > 0.001) or is_highres
    if not needs_gpu_op:
        return None

    lp_opts = [f"w={target_w}", f"h={target_h}", "fit_mode=contain"]
    if cube_path_esc:
        lp_opts.append(f"lut='{cube_path_esc}'")
        lp_opts.append("lut_type=normalized")
    lp_opts.append("format=yuv420p")

    vf_parts = [f"libplacebo={':'.join(lp_opts)}"]
    if bg_blur > 0.001:
        vf_parts.append(f"gblur_vulkan=sigma={bg_blur:.2f}")
    vf_parts.extend(["hwdownload", "format=yuv420p"])

    if abs(speed_factor - 1.0) >= 0.001 and pts_expr:
        vf_parts.append(f"setpts={pts_expr}")
    else:
        vf_parts.append("setpts=PTS-STARTPTS")
    if target_fps_num > 0 and fps_str and bg_eff_fps > target_fps_num * 1.05:
        vf_parts.append(f"fps={fps_str}")
    if curve_frag:
        vf_parts.append(curve_frag)
    if vignette_frag:
        vf_parts.append(vignette_frag)

    pre_args = ["-init_hw_device", "vulkan=vk:0", "-filter_hw_device", "vk"]
    bg_hw_args = ["-hwaccel", "vulkan", "-hwaccel_output_format", "vulkan"]
    return pre_args, bg_hw_args, vf_parts


def _prebake_short_opaque_loop_layer(
    layer,
    resolved_path: str,
    *,
    chain: str,
    target_fps_num: float,
    fps_str: str,
    expected_out_duration: float,
    use_gpu: bool,
    vcodec: str,
    temp_dir: Path,
    layer_idx: int,
) -> Optional[str]:
    """Backwards-compatible wrapper for opaque short-loop pre-bake."""
    return _prebake_short_loop_layer(
        layer,
        resolved_path,
        chain=chain,
        needs_alpha=False,
        target_fps_num=target_fps_num,
        fps_str=fps_str,
        expected_out_duration=expected_out_duration,
        use_gpu=use_gpu,
        vcodec=vcodec,
        cache_dir=temp_dir,
        layer_idx=layer_idx,
    )


def _optimize_active_layers_with_prebake(
    active_layers: list[tuple[object, str]],
    *,
    target_w: int,
    target_h: int,
    is_edit_sub: bool,
    temp_dir: Optional[Path],
) -> list[tuple[object, str, bool]]:
    """Collapse contiguous runs of >=2 static image layers into 1 pre-baked fullscreen PNG.

    Returns list of (layer, resolved_path, is_prebaked_fullscreen_png).
    """
    if temp_dir is None or len(active_layers) < 2:
        return [(layer, path, False) for layer, path in active_layers]

    result: list[tuple[object, str, bool]] = []
    i = 0
    run_idx = 0
    n = len(active_layers)
    while i < n:
        layer, path = active_layers[i]
        _m = getattr(layer, "mask", None)
        if _is_video_path(path) or (_m and hasattr(_m, "is_active") and _m.is_active()):
            result.append((layer, path, False))
            i += 1
            continue
        # Gather contiguous static image layers (without masks) to preserve z-order
        j = i
        while j < n:
            _lj, _pj = active_layers[j]
            _mj = getattr(_lj, "mask", None)
            if _is_video_path(_pj) or (_mj and hasattr(_mj, "is_active") and _mj.is_active()):
                break
            j += 1
        run = active_layers[i:j]
        if len(run) >= 2:
            baked = _prebake_static_image_run(
                run,
                target_w=target_w,
                target_h=target_h,
                is_edit_sub=is_edit_sub,
                temp_dir=temp_dir,
                run_idx=run_idx,
            )
            run_idx += 1
            if baked is not None:
                result.append((ImageLayerConfig(enabled=True, path=baked, position=3, size=100, opacity=1.0), baked, True))
                i = j
                continue
        for item_layer, item_path in run:
            result.append((item_layer, item_path, False))
        i = j
    return result


def build_ffmpeg_cmd(
    bg_video: str,
    bg_start: float,
    bg_segment_duration: float,
    slow_pct: float,
    audio_path: str,
    srt_path: str,
    output_path: str,
    config: RenderConfig,
    cpu: Optional[dict] = None,
    use_hwaccel_decode: Optional[bool] = None,
    temp_dir: Optional[Path] = None,
    faststart: bool = True,
    video_only: bool = False,
    chunk_start_offset: float = 0.0,
    chunk_frame_count: int = 0,
) -> list[str]:
    speed_factor = slow_pct / 100.0
    pts_expr = f"(PTS-STARTPTS)/{speed_factor:.4f}"
    w, h = config.resolution.split("x")

    sub_filter = _build_subtitle_filter(srt_path, config.subtitle_style, int(w), int(h))

    # ============================================================
    # DEBUG LOG: Layer Resolution
    # ============================================================
    _dbg(f"\n{'='*60}")
    _dbg(f"[DEBUG] build_ffmpeg_cmd() called")
    _dbg(f"  - bg_video: {bg_video}")
    _dbg(f"  - audio_path: {audio_path}")
    _dbg(f"  - srt_path: {srt_path}")
    _dbg(f"  - config.resolution: {config.resolution}")
    _dbg(f"  - config.use_gpu: {config.use_gpu}")
    _dbg(f"  - config.codec: {config.codec}")
    _dbg(f"  - is_edit_sub (has srt_folder): {bool(config.srt_folder)}")
    _dbg(f"{'='*60}")

    # Resolve active layers locally as (layer, resolved_path) tuples so
    # concurrent renders never mutate shared ImageLayerConfig instances.
    active_layers: list[tuple[ImageLayerConfig, str]] = []
    if hasattr(config, "layers") and config.layers:
        for idx, layer in enumerate(config.layers):
            _dbg(f"\n[DEBUG] Layer {idx+1} config:")
            _dbg(f"  - enabled: {layer.enabled}")
            _dbg(f"  - path: '{layer.path}'")
            _dbg(f"  - position: {layer.position}")
            _dbg(f"  - size: {layer.size}")
            _dbg(f"  - opacity: {layer.opacity}")
            _dbg(f"  - margin_t/b/l/r: {layer.margin_t}/{layer.margin_b}/{layer.margin_l}/{layer.margin_r}")
            
            if not layer.enabled:
                _dbg(f"  -> SKIPPED: Layer is disabled")
                continue
                
            if not layer.path:
                _dbg(f"  -> SKIPPED: Layer path is empty")
                continue
                
            # Resolve source type path dynamically
            if layer.path == "Video nền":
                layer_resolved_path = bg_video
                _dbg(f"  -> Source: 'Video nền' -> resolved to bg_video")
            elif layer.path == "Theo danh sách chạy":
                layer_resolved_path = audio_path
                _dbg(f"  -> Source: 'Theo danh sách chạy' -> resolved to audio_path")
            else:
                layer_resolved_path = layer.path
                _dbg(f"  -> Source: 'File cố định' -> path = '{layer_resolved_path}'")
            
            # Check file exists
            exists = os.path.exists(layer_resolved_path)
            _dbg(f"  -> os.path.exists(): {exists}")
            if not exists:
                _dbg(f"  -> SKIPPED: Resolved path does not exist!")
                continue
                
            # Check video stream
            has_video = has_video_stream(layer_resolved_path)
            _dbg(f"  -> has_video_stream(): {has_video}")
            
            if has_video:
                active_layers.append((layer, layer_resolved_path))
                _dbg(f"  -> ACCEPTED: Layer added to active_layers")
            else:
                _dbg(f"  -> SKIPPED: File has no video/image stream")
    else:
        _dbg(f"\n[DEBUG] config.layers is None or empty!")
        
    _dbg(f"\n[DEBUG] Total active_layers: {len(active_layers)}")
                    
    # Fallback to legacy logo config if no active layers set
    if not active_layers and config.logo_path and os.path.exists(config.logo_path) and has_video_stream(config.logo_path):
        fallback_layer = ImageLayerConfig(
            enabled=True,
            path=config.logo_path,
            position=config.logo_position,
            size=config.logo_size,
            opacity=config.logo_opacity,
            margin_t=20,
            margin_b=20,
            margin_l=20,
            margin_r=20
        )
        active_layers.append((fallback_layer, config.logo_path))

    cmd = [
        FFMPEG_PATH, "-y",
        # Keep ffmpeg's own stderr down to warnings/errors + the periodic
        # progress line (-stats forces that even at a quiet loglevel) instead
        # of its default banner/build-config/stream-mapping dump, which is
        # just noise for the user-facing render log.
        "-hide_banner", "-loglevel", "warning", "-stats",
    ]

    fps_val = getattr(config, "fps", 30)

    # Thread budget: render_coord.cpu_plan is the single source of truth (it
    # keeps total render CPU near ~50% across every EncoMie instance). Derive
    # one here if the caller didn't pass it.
    if cpu is None:
        from core.render_coord import cpu_plan
        ut = bool(getattr(config, "ultra_turbo", False))
        cpu = cpu_plan(1 if ut else getattr(config, "max_concurrent_renders", 2), ultra_turbo=ut)
    filter_threads = cpu["filter_threads"]
    encoder_threads = cpu["encoder_threads"]
    base_decoder_threads = cpu.get("decoder_threads", encoder_threads)

    if config.use_gpu:
        vcodec = config.codec
    else:
        vcodec = "libx265" if "hevc" in config.codec else "libx264"

    # Keep decode on CPU with the dynamic per-input thread cap computed by
    # render_coord.cpu_plan (turbo: up to 4, balanced: up to 3, eco: up to 2).
    hw_decode = False if use_hwaccel_decode is None else bool(use_hwaccel_decode)
    video_decoder_threads = 1 if hw_decode else max(1, int(base_decoder_threads))

    is_edit_sub = bool(config.srt_folder)
    fps_str = "".join(str(fps_val).split()) if fps_val not in (None, "") else ""
    target_fps_num = _parse_target_fps(fps_str)
    expected_out_duration = bg_segment_duration / speed_factor if speed_factor > 0 else bg_segment_duration

    # Phase 2: collapse contiguous runs of >=2 static image layers into 1 pre-baked fullscreen PNG
    optimized_layers = _optimize_active_layers_with_prebake(
        active_layers,
        target_w=int(w),
        target_h=int(h),
        is_edit_sub=is_edit_sub,
        temp_dir=temp_dir,
    )

    # Pre-compute layer filter specs (and optionally pre-bake short looped video overlays: opaque OR alpha)
    batch_cache_raw = getattr(config, "batch_cache_dir", None)
    loop_cache_dir = Path(batch_cache_raw) if batch_cache_raw else temp_dir
    # Tuple: (layer, resolved_path, is_baked_png, chain, overlay_pos, is_baked_loop, is_alpha_baked)
    layer_specs: list[tuple[object, str, bool, str, str, bool, bool]] = []
    for idx, (layer, resolved_path, is_baked_png) in enumerate(optimized_layers):
        if is_baked_png:
            layer_specs.append((layer, resolved_path, True, "format=yuva420p,setsar=1", "x=0:y=0", False, False))
            continue
        chain, overlay_pos, needs_alpha = _build_layer_filter_spec(
            layer,
            resolved_path,
            target_w=int(w),
            target_h=int(h),
            is_edit_sub=is_edit_sub,
            fps_str=fps_str,
            target_fps_num=target_fps_num,
            temp_dir=temp_dir,
        )
        _layer_mask = getattr(layer, "mask", None)
        _has_mask = bool(_layer_mask and hasattr(_layer_mask, "is_active") and _layer_mask.is_active())
        if loop_cache_dir is not None and _is_video_path(resolved_path) and not _has_mask:
            baked_loop = _prebake_short_loop_layer(
                layer,
                resolved_path,
                chain=chain,
                needs_alpha=needs_alpha,
                target_fps_num=target_fps_num,
                fps_str=fps_str,
                expected_out_duration=expected_out_duration,
                use_gpu=config.use_gpu,
                vcodec=vcodec,
                cache_dir=loop_cache_dir,
                layer_idx=idx,
            )
            if baked_loop is not None:
                layer_specs.append((layer, baked_loop, False, "setpts=PTS-STARTPTS,setsar=1", overlay_pos, True, needs_alpha))
                continue
        layer_specs.append((layer, resolved_path, False, chain, overlay_pos, False, False))

    # Pre-check if Vulkan GPU BG pipeline (libplacebo + gblur_vulkan) can accelerate the BG stream
    bg_zoom = getattr(config, "bg_zoom", 100.0)
    zoom_factor = max(0.2, bg_zoom / 100.0)
    bg_src_fps = probe_fps(bg_video) if os.path.exists(bg_video) else 0.0
    bg_eff_fps = bg_src_fps * speed_factor
    bg_w_orig, bg_h_orig = probe_resolution(bg_video) if os.path.exists(bg_video) else (0, 0)
    target_w_int, target_h_int = int(w), int(h)
    bg_blur = float(getattr(config, "bg_blur", 0.0) or 0.0)

    vk_bg = (
        None
        if use_hwaccel_decode is False
        else _try_build_vulkan_bg_pipeline(
            bg_video,
            config=config,
            target_w=target_w_int,
            target_h=target_h_int,
            bg_w=bg_w_orig,
            bg_h=bg_h_orig,
            zoom_factor=zoom_factor,
            speed_factor=speed_factor,
            pts_expr=pts_expr,
            fps_str=fps_str,
            target_fps_num=target_fps_num,
            bg_eff_fps=bg_eff_fps,
            bg_blur=bg_blur,
            temp_dir=temp_dir,
        )
    )

    if vk_bg is not None:
        vk_pre_args, vk_bg_hw_args, vk_vf_parts = vk_bg
        cmd.extend(vk_pre_args)
        cmd.extend(vk_bg_hw_args)
    elif hw_decode:
        cmd.extend(["-hwaccel", "cuda"])
    cmd.extend([
        "-fflags", "+genpts",
        "-threads", str(video_decoder_threads),
        "-ss", f"{bg_start:.3f}",
        "-t", f"{bg_segment_duration:.3f}",
        "-i", bg_video,
    ])
    if not video_only:
        cmd.extend([
            "-threads", "1",
            "-i", audio_path,
        ])
    for _layer, resolved_path, _is_baked_png, _chain, _opos, _is_baked_loop, _is_alpha_baked in layer_specs:
        is_video = _is_video_path(resolved_path)
        if is_video:
            if hw_decode and not _is_alpha_baked:
                cmd.extend(["-hwaccel", "cuda"])
            layer_seek_args: list[str] = []
            need_loop = True
            try:
                l_dur = probe_duration(resolved_path)
            except Exception:
                l_dur = 0.0
            if _is_baked_loop:
                l_spd = 1.0
            else:
                l_spd_val = getattr(_layer, "speed", 100)
                l_spd = (l_spd_val / 100.0) if (l_spd_val != 100 and l_spd_val > 0) else 1.0
            needed_layer_src = (chunk_start_offset + expected_out_duration) * l_spd
            if l_dur > 0.1 and l_dur >= needed_layer_src:
                # Source video is already long enough (e.g. 1-hour main clip):
                # omit -stream_loop -1 so -ss before -i performs instant O(1) keyframe seek!
                need_loop = False
                if chunk_start_offset > 0.001:
                    layer_seek_args = [
                        "-ss", f"{chunk_start_offset * l_spd:.3f}",
                        "-t", f"{expected_out_duration * l_spd + 1.5:.3f}",
                    ]
            elif chunk_start_offset > 0.001 and l_dur > 0.1:
                l_off = (chunk_start_offset * l_spd) % l_dur
                if l_off > 0.05:
                    # Place -ss BEFORE -stream_loop -1 so FFmpeg fast-seeks cleanly
                    layer_seek_args = ["-ss", f"{l_off:.3f}"]
            cmd.extend([
                "-threads", str(video_decoder_threads),
                *layer_seek_args,
                *(["-stream_loop", "-1"] if need_loop else []),
                "-i", resolved_path,
            ])
        else:
            cmd.extend([
                "-threads", "1",
                "-i", resolved_path,
            ])

    quality_flags, preset_flags = _build_video_encoder_flags(vcodec, config.use_gpu, cpu)

    if vk_bg is not None:
        vf_parts = list(vk_vf_parts)
    else:
        # Sử dụng filter graph CPU tối ưu (bỏ qua setpts / scale / pad khi không cần)
        vf_parts = []
        if abs(speed_factor - 1.0) >= 0.001:
            vf_parts.append(f"setpts={pts_expr}")
        else:
            vf_parts.append("setpts=PTS-STARTPTS")

        if target_fps_num > 0 and fps_str and bg_eff_fps > target_fps_num * 1.05:
            vf_parts.append(f"fps={fps_str}")

        if abs(zoom_factor - 1.0) < 0.001:
            if bg_w_orig != target_w_int or bg_h_orig != target_h_int:
                vf_parts.extend([
                    f"scale={w}:{h}:flags=fast_bilinear:force_original_aspect_ratio=decrease",
                    f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
                ])
        else:
            sw = max(2, (int(target_w_int * zoom_factor) // 2) * 2)
            sh = max(2, (int(target_h_int * zoom_factor) // 2) * 2)
            vf_parts.extend([
                f"scale={sw}:{sh}:flags=fast_bilinear:force_original_aspect_ratio=decrease",
                f"crop=w='min(iw,{w})':h='min(ih,{h})':x='(iw-out_w)/2':y='(ih-out_h)/2'",
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
            ])

        bg_cg_filter = _build_color_filter(
            getattr(config, "bg_color_grade", None),
            temp_dir=temp_dir,
            allow_vignette=True,
        )
        if bg_cg_filter:
            vf_parts.append(bg_cg_filter)

        if bg_blur > 0.001:
            vf_parts.append(f"gblur=sigma={bg_blur:.2f}:steps=2")

        if not vf_parts:
            vf_parts.append("null")

    vf = ",".join(vf_parts)
    filter_parts = [f"[0:v]{vf}[v_base]"]
    current_base = "v_base"

    layer_base_input_idx = 1 if video_only else 2
    for idx, (_layer, _resolved_path, _is_baked_png, chain, overlay_pos, _is_baked_loop, _is_alpha_baked) in enumerate(layer_specs):
        input_index = layer_base_input_idx + idx
        layer_output = f"v_layer_{idx}"
        _layer_mask = getattr(_layer, "mask", None)
        _has_mask = (not _is_baked_png) and bool(
            _layer_mask and hasattr(_layer_mask, "is_active") and _layer_mask.is_active()
        )
        if _has_mask:
            from core.mask_renderer import write_mask_png

            lw_o, lh_o = probe_resolution(_resolved_path)
            _ws_w = float(target_w_int) if is_edit_sub else 400.0
            _ws_h = float(target_h_int) if is_edit_sub else ((400.0 * target_h_int / target_w_int) if target_w_int else 225.0)
            if _layer.size <= 150 and lw_o > 0 and lh_o > 0:
                _sf = min((_ws_w * (_layer.size / 100.0)) / float(lw_o), (_ws_h * (_layer.size / 100.0)) / float(lh_o))
                _lw_v, _lh_v = lw_o * _sf, lh_o * _sf
            else:
                _lw_v = float(_layer.size)
                _lh_v = (_lw_v * lh_o / float(lw_o)) if lw_o > 0 else float(_layer.size)
            _cw_v = max(10.0, _lw_v - getattr(_layer, "crop_l", 0) - getattr(_layer, "crop_r", 0))
            _ch_v = max(10.0, _lh_v - getattr(_layer, "crop_t", 0) - getattr(_layer, "crop_b", 0))
            _pw = max(4, (int(target_w_int * (_cw_v / _ws_w)) // 2) * 2)
            _ph = max(4, (int(target_h_int * (_ch_v / _ws_h)) // 2) * 2)
            _mask_dir = Path(temp_dir) if temp_dir is not None else (Path(tempfile.gettempdir()) / "encomie_masks")
            _mask_png = write_mask_png(_layer_mask, _pw, _ph, _mask_dir)
            _esc_mask = _escape_ffmpeg_filter_path(str(_mask_png))

            # Multiply static grayscale mask into layer's existing alpha (preserves opacity & chroma/luma key)
            # Note: movie= without loop=0 yields 1 frame, and blend=shortest=0:repeatlast=1 (default)
            # reuses that single frame for every video frame with zero extra decoding & terminates cleanly!
            filter_parts.append(f"[{input_index}:v]{chain},format=yuva420p[v_lm_pre_{idx}]")
            filter_parts.append(f"[v_lm_pre_{idx}]split=2[v_lm_c_{idx}][v_lm_a_{idx}]")
            filter_parts.append(f"[v_lm_a_{idx}]alphaextract[v_lm_ae_{idx}]")
            filter_parts.append(f"movie='{_esc_mask}',format=gray[v_lm_mr_{idx}]")
            filter_parts.append(f"[v_lm_mr_{idx}][v_lm_ae_{idx}]scale2ref[v_lm_ms_{idx}][v_lm_as_{idx}]")
            filter_parts.append(f"[v_lm_as_{idx}][v_lm_ms_{idx}]blend=all_mode=multiply:eof_action=repeat[v_lm_am_{idx}]")
            filter_parts.append(f"[v_lm_c_{idx}][v_lm_am_{idx}]alphamerge[{layer_output}]")
        else:
            filter_parts.append(f"[{input_index}:v]{chain}[{layer_output}]")
        next_base = f"v_base_next_{idx}" if idx < len(layer_specs) - 1 else "v_layers_out"
        filter_parts.append(f"[{current_base}][{layer_output}]overlay={overlay_pos}:format=yuv420[{next_base}]")
        current_base = next_base

    # Bước cuối cùng: Áp dụng phụ đề trên CPU sau khi đã gộp layers
    final_base = current_base if layer_specs else "v_base"
    if sub_filter:
        filter_parts.append(f"[{final_base}]{sub_filter}[vout]")
    else:
        filter_parts.append(f"[{final_base}]null[vout]")

    filter_expr = ";".join(filter_parts)

    cmd += [
        "-filter_complex_threads", str(filter_threads),
        "-filter_complex",
        filter_expr,
        "-map", "[vout]",
    ]
    if not video_only:
        cmd += ["-map", "1:a"]
    cmd += ["-c:v", vcodec]

    if fps_val:
        cmd += ["-r", str(fps_val)]

    pix_fmt = "nv12" if (config.use_gpu and any(t in vcodec.lower() for t in ("_qsv", "_amf"))) else "yuv420p"
    cmd += [
        *preset_flags,
        *quality_flags,
        "-pix_fmt", pix_fmt,
    ]
    if video_only:
        cmd += ["-an", "-video_track_timescale", "90000"]
        if chunk_frame_count > 0:
            cmd += ["-frames:v", str(chunk_frame_count)]
    else:
        audio_flags = ["-c:a", "copy"] if _can_stream_copy_audio(audio_path) else ["-c:a", "aac", "-b:a", "192k"]
        cmd += [*audio_flags]

    cmd += [
        # 0 = auto (best for a lone job); a positive cap when the machine is
        # shared by several renders so N encoders don't each grab every core.
        "-threads", str(encoder_threads),
    ]
    if not video_only:
        cmd += ["-shortest"]
        if expected_out_duration > 0.1:
            cmd += ["-t", f"{expected_out_duration + 0.5:.3f}"]
    if faststart and not video_only:
        cmd += ["-movflags", "+faststart"]
    cmd.append(output_path)

    # DEBUG: Log final command inputs
    _dbg(f"\n[DEBUG] FFmpeg input files:")
    for i, part in enumerate(cmd):
        if part == "-i":
            _dbg(f"  Input #{cmd.index(part, i)}: {cmd[cmd.index(part, i)+1]}")
    
    _dbg(f"[DEBUG] Filter complex preview:")
    _dbg(f"  {filter_expr[:500]}{'...' if len(filter_expr) > 500 else ''}")
    _dbg(f"{'='*60}\n")
    
    return cmd


# ---------------------------------------------------------------------------
# High-level render job
# ---------------------------------------------------------------------------

def _render_pair_chunked(
    *,
    num_chunks: int,
    bg_video: str,
    bg_start: float,
    slow_pct: float,
    audio_path: str,
    audio_duration: float,
    temp_srt_path: str,
    tmp_output_path: str,
    config: RenderConfig,
    plan: dict,
    temp_dir: Path,
    pair_label,
    _progress,
    _log,
    should_abort,
    is_paused,
    slot,
    ut_active: bool,
    ut_lease,
) -> None:
    """Render 1 long video across N parallel video-only chunks, then lossless-concat + mux audio once."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from core.chunk_render import (
        compute_chunk_ranges,
        make_chunk_cpu_plan,
        parse_fps_float,
        slice_subtitle_file,
        write_concat_manifest,
    )

    fps_num = parse_fps_float(getattr(config, "fps", "30"), default=30.0)
    chunks = compute_chunk_ranges(audio_duration, num_chunks, fps=fps_num)
    chunk_plan = make_chunk_cpu_plan(plan, len(chunks))
    speed_factor = slow_pct / 100.0

    # Ensure parallel chunks share one pre-bake cache even for standalone single-video renders
    if not getattr(config, "batch_cache_dir", None):
        chunk_shared_cache = temp_dir / "shared_cache"
        chunk_shared_cache.mkdir(parents=True, exist_ok=True)
        config = copy.copy(config)
        config.batch_cache_dir = str(chunk_shared_cache)

    _log(
        f"[{pair_label}] ⚡ Bật chia đoạn song song ({len(chunks)} đoạn × ~{audio_duration/len(chunks):.0f}s) "
        f"-> {chunk_plan['filter_threads']} filter / {chunk_plan['decoder_threads']} decoder threads mỗi đoạn"
    )

    progress_lock = threading.Lock()
    chunk_done_sec = [0.0] * len(chunks)
    chunk_abort_evt = threading.Event()

    def _chunk_should_abort() -> bool:
        return chunk_abort_evt.is_set() or bool(should_abort and should_abort())

    def _run_one_chunk(c) -> str:
        c_dir = temp_dir / f"chunk_{c.index}"
        c_dir.mkdir(parents=True, exist_ok=True)
        c_out = str(c_dir / f"part_{c.index}.mp4")

        c_srt = ""
        if temp_srt_path and os.path.exists(temp_srt_path):
            ext = Path(temp_srt_path).suffix.lower() or ".ass"
            c_srt = slice_subtitle_file(
                temp_srt_path,
                str(c_dir / f"sub_{c.index}{ext}"),
                c.start_sec,
                c.end_sec,
            )

        c_bg_start = bg_start + c.start_sec * speed_factor
        # Add small safety margin (+1.5s) on source read; -frames:v enforces exact frame count
        c_bg_dur = (c.duration_sec * speed_factor) + 1.5

        c_cmd = build_ffmpeg_cmd(
            bg_video=bg_video,
            bg_start=c_bg_start,
            bg_segment_duration=c_bg_dur,
            slow_pct=slow_pct,
            audio_path=audio_path,
            srt_path=c_srt,
            output_path=c_out,
            config=config,
            cpu=chunk_plan,
            temp_dir=c_dir,
            faststart=False,
            video_only=True,
            chunk_start_offset=c.start_sec,
            chunk_frame_count=c.frame_count,
        )

        def _c_progress(pct: float, _msg: str) -> None:
            frac = max(0.0, min(1.0, (float(pct) - 10.0) / 88.0))
            with progress_lock:
                chunk_done_sec[c.index] = max(chunk_done_sec[c.index], frac * c.duration_sec)
                total_done = sum(chunk_done_sec)
                unified_pct = min(12.0 + (total_done / max(audio_duration, 0.1)) * 83.0, 95.0)
            _progress(
                unified_pct,
                f"[{pair_label}] Đang render song song ({len(chunks)} đoạn)... {total_done:.0f}/{audio_duration:.0f}s",
            )

        def _c_log(_line: str) -> None:
            # Suppress noisy per-chunk stderr lines unless dev mode
            if _DEV_MODE:
                _log(f"[chunk {c.index}] {_line}")

        _run_ffmpeg(
            c_cmd,
            c.duration_sec,
            _c_progress,
            _c_log,
            f"{pair_label}-c{c.index}",
            _chunk_should_abort,
            slot=slot if c.index == 0 else None,
            planned_renders=plan["renders"],
            is_paused=is_paused,
            ultra_turbo=ut_active,
            ut_lease=ut_lease if c.index == 0 else None,
        )
        with progress_lock:
            chunk_done_sec[c.index] = c.duration_sec
        return c_out

    chunk_paths: list[Optional[str]] = [None] * len(chunks)
    first_error: Optional[BaseException] = None
    with ThreadPoolExecutor(max_workers=len(chunks), thread_name_prefix="EncoMieChunk") as pool:
        fut_to_idx = {pool.submit(_run_one_chunk, c): c.index for c in chunks}
        for fut in as_completed(fut_to_idx):
            idx = fut_to_idx[fut]
            try:
                chunk_paths[idx] = fut.result()
            except BaseException as exc:
                chunk_abort_evt.set()
                if first_error is None:
                    first_error = exc

    if first_error is not None:
        raise first_error
    if should_abort and should_abort():
        raise InterruptedError("Render đã bị dừng")

    # Single lossless video concat + single audio mux pass (zero AAC seam clicks)
    _progress(96, f"[{pair_label}] Đang ghép {len(chunks)} đoạn & đồng bộ âm thanh...")
    manifest_path = write_concat_manifest([p for p in chunk_paths if p], temp_dir / "concat_list.txt")
    audio_flags = ["-c:a", "copy"] if _can_stream_copy_audio(audio_path) else ["-c:a", "aac", "-b:a", "192k"]
    concat_cmd = [
        FFMPEG_PATH, "-y",
        "-f", "concat", "-safe", "0", "-i", str(manifest_path),
        "-i", audio_path,
        "-map", "0:v", "-map", "1:a",
        "-c:v", "copy",
        *audio_flags,
        "-shortest",
        "-movflags", "+faststart",
        tmp_output_path,
    ]
    _run_ffmpeg(
        concat_cmd,
        audio_duration,
        lambda _p, _m: _progress(98, f"[{pair_label}] Đang hoàn tất đóng gói MP4..."),
        _log,
        f"{pair_label}-concat",
        should_abort,
        slot=slot,
        planned_renders=1,
        is_paused=is_paused,
        ultra_turbo=ut_active,
        ut_lease=ut_lease,
    )


def render_pair(
    pair: FilePair,
    config: RenderConfig,
    progress_callback=None,
    log_callback=None,
    should_abort=None,
    is_paused=None,
    remaining_jobs: Optional[int] = None,
) -> str:
    # ============================================================
    # DEBUG LOG: render_pair() entry
    # ============================================================
    _dbg(f"\n{'#'*70}")
    _dbg(f"[DEBUG] render_pair() STARTED for pair #{pair.index}")
    _dbg(f"  - audio_path: {pair.audio_path}")
    _dbg(f"  - srt_path: {pair.srt_path}")
    _dbg(f"  - matched: {pair.matched}")
    _dbg(f"")
    _dbg(f"  RenderConfig:")
    _dbg(f"    - bg_folder: '{config.bg_folder}'")
    _dbg(f"    - bg_videos: {config.bg_videos}")
    _dbg(f"    - srt_folder: '{config.srt_folder}'")
    _dbg(f"    - output_folder: '{config.output_folder}'")
    _dbg(f"    - use_gpu: {config.use_gpu}")
    _dbg(f"    - codec: {config.codec}")
    _dbg(f"    - subtitle_style.font_size: {config.subtitle_style.font_size if config.subtitle_style else 'None'}")
    _dbg(f"")
    _dbg(f"    Layers config ({len(config.layers) if config.layers else 0} layers):")
    if config.layers:
        for i, layer in enumerate(config.layers):
            _dbg(f"      Layer {i+1}: enabled={layer.enabled}, path='{layer.path}', position={layer.position}, size={layer.size}")
    _dbg(f"{'#'*70}")
    
    if not pair.matched:
        raise ValueError(f"FilePair {pair.index} chưa được ghép đầy đủ: {pair.error}")

    def _progress(pct, msg):
        if progress_callback:
            progress_callback(pct, msg)

    def _log(line):
        if log_callback:
            log_callback(line)

    def _wait_if_paused_pre_ffmpeg():
        if not is_paused:
            return
        import time as _time
        while is_paused():
            if should_abort and should_abort():
                raise InterruptedError("Render đã bị dừng")
            _time.sleep(0.1)

    _wait_if_paused_pre_ffmpeg()
    _progress(0, f"[{pair.index}] Đọc thông tin audio...")
    audio_duration = probe_duration(pair.audio_path)
    _log(f"Audio duration: {audio_duration:.2f}s")

    _wait_if_paused_pre_ffmpeg()
    if not config.bg_folder and not config.bg_videos:
        bg_video = pair.audio_path
        bg_start = 0.0
        bg_seg_dur = audio_duration
        slow_pct = 100.0
        _log("Không chọn video nền riêng; sử dụng trực tiếp video nguồn làm nền.")
    else:
        _progress(5, f"[{pair.index}] Chọn video nền ngẫu nhiên...")
        bg_video, bg_start, bg_seg_dur, slow_pct = select_bg_segment(
            config.bg_folder,
            audio_duration,
            config.slow_min,
            config.slow_max,
            config.bg_videos,
        )
    _log(f"Background: {os.path.basename(bg_video)}")
    _log(f"Segment start: {bg_start:.1f}s, duration: {bg_seg_dur:.1f}s, slow: {slow_pct:.1f}%")

    global _STALE_TEMP_CLEANED
    if not _STALE_TEMP_CLEANED:
        with _STALE_TEMP_LOCK:
            if not _STALE_TEMP_CLEANED:
                _STALE_TEMP_CLEANED = True
                cleanup_stale_temp_dirs()

    audio_stem = Path(pair.audio_path).stem
    output_filename = f"{audio_stem}.mp4"
    output_path = os.path.join(config.output_folder, output_filename)

    safe_idx = re.sub(r"[^A-Za-z0-9_-]", "_", str(pair.index))
    tmp_output_path = os.path.join(
        config.output_folder, f".{audio_stem}.tmp_{os.getpid()}_{safe_idx}.mp4"
    )
    with tempfile.TemporaryDirectory(
        prefix=f"encomie_sub_{os.getpid()}_{safe_idx}_",
        ignore_cleanup_errors=True,
    ) as _tmp_sub_dir:
        temp_dir = Path(_tmp_sub_dir)
        temp_srt_path = ""
        _wait_if_paused_pre_ffmpeg()
        if pair.srt_path and os.path.exists(pair.srt_path):
            _progress(10, f"[{pair.index}] Chuẩn bị tệp phụ đề tạm thời...")
            _use_rounded_ass = bool(
                config.subtitle_style
                and config.subtitle_style.bg_enabled
                and config.subtitle_style.bg_corner_radius > 0
            )
            _use_one_word = bool(
                config.subtitle_style
                and getattr(config.subtitle_style, "one_word_enabled", False)
            )
            _wbw_mode = _get_word_caption_mode(config.subtitle_style) if config.subtitle_style else ""
            _use_word_vector_ass = bool(
                _wbw_mode in ("highlight", "accumulate")
                and getattr(config.subtitle_style, "bg_enabled", False)
            )
            if _use_rounded_ass or _use_one_word:
                if _use_one_word:
                    _progress(10, f"[{pair.index}] Đang đồng bộ phụ đề theo từ với sóng âm...")
                temp_srt_path = str(temp_dir / f"temp_{safe_idx}.ass")
                try:
                    try:
                        _rw, _rh = (int(x) for x in str(config.resolution).split("x", 1))
                    except Exception:
                        _rw, _rh = SUB_REF_W, SUB_REF_H
                    if _use_rounded_ass or _use_word_vector_ass:
                        convert_srt_to_ass(
                            pair.srt_path,
                            temp_srt_path,
                            config.subtitle_style,
                            audio_path=pair.audio_path,
                            video_w=_rw,
                            video_h=_rh,
                        )
                    else:
                        convert_srt_to_ass_simple(
                            pair.srt_path,
                            temp_srt_path,
                            config.subtitle_style,
                            audio_path=pair.audio_path,
                            video_w=_rw,
                            video_h=_rh,
                        )
                except Exception as e:
                    _log(f"Warning: Failed to convert srt to ass: {e}")
                    temp_srt_path = str(temp_dir / f"temp_{safe_idx}.srt")
                    shutil.copy2(pair.srt_path, temp_srt_path)
            else:
                temp_srt_path = str(temp_dir / f"temp_{safe_idx}.srt")
                try:
                    shutil.copy2(pair.srt_path, temp_srt_path)
                except Exception as e:
                    _log(f"Warning: Failed to copy srt file: {e}")
                    temp_srt_path = ""
        else:
            _progress(10, f"[{pair.index}] Bỏ qua phụ đề (không có srt)...")

        _wait_if_paused_pre_ffmpeg()
        _progress(12, f"[{pair.index}] Bắt đầu render với FFmpeg...")

        from core.render_coord import RenderSlot, SystemAwakeGuard, UltraTurboLease, cpu_plan

        ut_requested = bool(getattr(config, "ultra_turbo", False))
        with RenderSlot() as _slot, UltraTurboLease(requested=ut_requested) as _ut_lease:
            ut_active = _ut_lease.acquired
            if ut_requested and not ut_active:
                _log(
                    "[sched] Một tiến trình FFmpeg khác đang giữ quyền Ultra Turbo — "
                    "tự động chạy chế độ thường (chỉ 1 tiến trình duy nhất toàn máy được dùng Ultra Turbo)."
                )
            plan = cpu_plan(
                1 if ut_active else getattr(config, "max_concurrent_renders", 2),
                remaining_jobs=remaining_jobs,
                ultra_turbo=ut_active,
            )
            _log(
                f"[sched] mode={plan['mode']} | {plan['renders']} render(s) machine-wide -> "
                f"{plan['filter_threads']} filter / {plan['encoder_threads']} encoder / "
                f"{plan['decoder_threads']} decoder threads"
            )

            from core.chunk_render import has_chunk_disk_headroom, resolve_chunk_count

            num_chunks = resolve_chunk_count(
                audio_duration,
                use_gpu=bool(config.use_gpu),
                logical_cpus=os.cpu_count() or 1,
                planned_renders=plan["renders"],
                ultra_turbo=ut_active,
            )
            use_chunked = (
                num_chunks >= 2
                and has_chunk_disk_headroom([temp_dir, Path(config.output_folder)])
            )

            with SystemAwakeGuard(enabled=ut_active):
                try:
                    rendered_via_chunks = False
                    if use_chunked:
                        try:
                            _render_pair_chunked(
                                num_chunks=num_chunks,
                                bg_video=bg_video,
                                bg_start=bg_start,
                                slow_pct=slow_pct,
                                audio_path=pair.audio_path,
                                audio_duration=audio_duration,
                                temp_srt_path=temp_srt_path,
                                tmp_output_path=tmp_output_path,
                                config=config,
                                plan=plan,
                                temp_dir=temp_dir,
                                pair_label=pair.index,
                                _progress=_progress,
                                _log=_log,
                                should_abort=should_abort,
                                is_paused=is_paused,
                                slot=_slot,
                                ut_active=ut_active,
                                ut_lease=_ut_lease,
                            )
                            rendered_via_chunks = True
                        except InterruptedError:
                            raise
                        except RuntimeError as chunk_err:
                            _log(
                                f"[{pair.index}] Chia đoạn song song gặp lỗi ({chunk_err}) — "
                                "tự động chuyển về render 1 luồng ổn định..."
                            )
                            if os.path.exists(tmp_output_path):
                                try:
                                    os.unlink(tmp_output_path)
                                except OSError:
                                    pass

                    if not rendered_via_chunks:
                        cmd = build_ffmpeg_cmd(
                            bg_video=bg_video,
                            bg_start=bg_start,
                            bg_segment_duration=bg_seg_dur,
                            slow_pct=slow_pct,
                            audio_path=pair.audio_path,
                            srt_path=temp_srt_path,
                            output_path=tmp_output_path,
                            config=config,
                            cpu=plan,
                            temp_dir=temp_dir,
                        )

                        if _DEV_MODE:
                            _log("FFmpeg command: " + " ".join(shlex.quote(c) for c in cmd))
                        else:
                            _log(f"[{pair.index}] Đang render — {config.resolution}, {config.codec}")
                        _dbg("FFmpeg command: " + " ".join(shlex.quote(c) for c in cmd))

                        try:
                            try:
                                _run_ffmpeg(
                                    cmd, audio_duration, _progress, _log, pair.index, should_abort,
                                    slot=_slot, planned_renders=plan["renders"], is_paused=is_paused,
                                    ultra_turbo=ut_active, ut_lease=_ut_lease,
                                )
                            except RuntimeError as hw_err:
                                # 1) NVDEC decode fallback -> keep GPU encode
                                if config.use_gpu and "-hwaccel" in cmd:
                                    _log(f"[{pair.index}] NVDEC decode không tương thích ({hw_err}), tự động chuyển sang decode CPU...")
                                    cmd_cpu_dec = build_ffmpeg_cmd(
                                        bg_video=bg_video,
                                        bg_start=bg_start,
                                        bg_segment_duration=bg_seg_dur,
                                        slow_pct=slow_pct,
                                        audio_path=pair.audio_path,
                                        srt_path=temp_srt_path,
                                        output_path=tmp_output_path,
                                        config=config,
                                        cpu=plan,
                                        use_hwaccel_decode=False,
                                        temp_dir=temp_dir,
                                    )
                                    _run_ffmpeg(
                                        cmd_cpu_dec, audio_duration, _progress, _log, pair.index, should_abort,
                                        slot=_slot, planned_renders=plan["renders"], is_paused=is_paused,
                                        ultra_turbo=ut_active, ut_lease=_ut_lease,
                                    )
                                # 2) GPU encoder init/runtime fallback (e.g. QSV/AMF/AV1 unsupported on driver) -> CPU libx264
                                elif config.use_gpu:
                                    _log(f"[{pair.index}] GPU encoder '{config.codec}' không khả dụng ({hw_err}), tự động chuyển sang CPU libx264...")
                                    fallback_cfg = copy.copy(config)
                                    fallback_cfg.use_gpu = False
                                    fallback_cfg.codec = "libx264"
                                    cmd_cpu_enc = build_ffmpeg_cmd(
                                        bg_video=bg_video,
                                        bg_start=bg_start,
                                        bg_segment_duration=bg_seg_dur,
                                        slow_pct=slow_pct,
                                        audio_path=pair.audio_path,
                                        srt_path=temp_srt_path,
                                        output_path=tmp_output_path,
                                        config=fallback_cfg,
                                        cpu=plan,
                                        use_hwaccel_decode=False,
                                        temp_dir=temp_dir,
                                    )
                                    _run_ffmpeg(
                                        cmd_cpu_enc, audio_duration, _progress, _log, pair.index, should_abort,
                                        slot=_slot, planned_renders=plan["renders"], is_paused=is_paused,
                                        ultra_turbo=ut_active, ut_lease=_ut_lease,
                                    )
                                else:
                                    raise
                        except RuntimeError as render_err:
                            if not (should_abort and should_abort()):
                                try:
                                    from core.error_reporter import report_error
                                    report_error(
                                        "ffmpeg",
                                        "E_FFMPEG_RENDER_FAIL",
                                        str(render_err),
                                        codec=config.codec,
                                        meta={"resolution": config.resolution, "fps": str(config.fps)},
                                    )
                                except Exception:
                                    pass
                            raise
                    # Retry os.replace briefly on Windows transient locks (Defender/Explorer)
                    last_replace_err: Optional[OSError] = None
                    for attempt in range(6):
                        try:
                            os.replace(tmp_output_path, output_path)
                            last_replace_err = None
                            break
                        except PermissionError as exc:
                            last_replace_err = exc
                            time.sleep(0.05 * (attempt + 1))
                    if last_replace_err is not None:
                        raise last_replace_err

                    # Fast post-check on exported video (duration mismatch / frozen low bitrate)
                    try:
                        from core.error_reporter import post_check_exported_video
                        anomaly_warn = post_check_exported_video(
                            output_path,
                            audio_duration,
                            codec=config.codec,
                            resolution=config.resolution,
                        )
                        if anomaly_warn:
                            _log(f"[{pair.index}] {anomaly_warn}")
                    except Exception:
                        pass
                finally:
                    if os.path.exists(tmp_output_path):
                        try:
                            os.unlink(tmp_output_path)
                        except OSError:
                            pass

    _progress(100, f"[{pair.index}] Hoàn thành! → {output_filename}")
    return output_path


_FFMPEG_STATS_TOKENS = ("frame=", "fps=", "bitrate=", "speed=")


def _run_ffmpeg(
    cmd: list[str],
    total_duration: float,
    progress_cb,
    log_cb,
    label: str,
    should_abort=None,
    slot=None,
    planned_renders: int = 1,
    is_paused=None,
    ultra_turbo: bool = False,
    ut_lease=None,
):
    import time as _time
    time_pattern = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")

    creationflags = 0
    if sys.platform == "win32":
        # Initial priority: ABOVE_NORMAL for exclusive Ultra Turbo, BELOW_NORMAL for 1-2, IDLE for >=3.
        if ultra_turbo:
            prio_flag = 0x00008000
        else:
            prio_flag = 0x00000040 if planned_renders >= 3 else 0x00004000
        creationflags = prio_flag | 0x08000000  # priority | CREATE_NO_WINDOW

    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=creationflags
    )

    suspended = False
    reader_thread: Optional[threading.Thread] = None
    if sys.platform == "win32":
        from core.render_coord import (
            apply_render_profile,
            active_render_count,
            resolve_render_mode,
            suspend_process,
            resume_process,
        )
    else:
        suspend_process = None
        resume_process = None

    try:
        current_mode = ""
        last_rebalance = _time.monotonic()
        if sys.platform == "win32":
            initial_renders = max(planned_renders, active_render_count(), 1)
            current_mode = apply_render_profile(
                int(process._handle), initial_renders, ultra_turbo=ultra_turbo
            )

        line_queue: queue.Queue[Optional[str]] = queue.Queue()

        def _read_stdout():
            try:
                if process.stdout is not None:
                    for raw_line in iter(process.stdout.readline, ""):
                        line_queue.put(raw_line)
            except Exception:
                pass
            finally:
                line_queue.put(None)

        reader_thread = threading.Thread(
            target=_read_stdout,
            name=f"FFmpegStdout-{label}",
            daemon=True,
        )
        reader_thread.start()

        while True:
            if slot is not None:
                slot.touch()
            if ut_lease is not None:
                ut_lease.touch()

            if should_abort and should_abort():
                raise InterruptedError("Render đã bị dừng")

            if is_paused and is_paused():
                if sys.platform == "win32" and not suspended and suspend_process is not None:
                    suspended = suspend_process(int(process._handle))
                while is_paused() and not (should_abort and should_abort()):
                    # Stop touching RenderSlot while paused so other instances aren't
                    # throttled by a 0%-CPU paused render; keep UltraTurboLease so
                    # exclusive Ultra Turbo ownership stays intact until resume/stop.
                    if ut_lease is not None:
                        ut_lease.touch()
                    _time.sleep(0.1)
                if suspended and resume_process is not None:
                    resume_process(int(process._handle))
                    suspended = False
                if should_abort and should_abort():
                    raise InterruptedError("Render đã bị dừng")
                if slot is not None:
                    slot.touch(force=True)

            if sys.platform == "win32" and not ultra_turbo:
                now_t = _time.monotonic()
                if now_t - last_rebalance >= 3.0:
                    last_rebalance = now_t
                    live_renders = max(active_render_count(), 1)
                    target_mode = resolve_render_mode(live_renders)
                    if target_mode != current_mode:
                        try:
                            current_mode = apply_render_profile(int(process._handle), live_renders)
                            log_cb(f"[sched] Tự động chuyển chế độ {current_mode} ({live_renders} luồng toàn máy)")
                        except Exception:
                            pass

            try:
                raw = line_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            if raw is None:
                break

            if should_abort and should_abort():
                raise InterruptedError("Render đã bị dừng")

            line = raw.rstrip()
            if line and not any(tok in line for tok in _FFMPEG_STATS_TOKENS):
                log_cb(line)
            m = time_pattern.search(line)
            if m and total_duration > 0:
                h, mn, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
                elapsed = h * 3600 + mn * 60 + s
                pct = min(10 + (elapsed / total_duration) * 88, 98)
                progress_cb(pct, f"[{label}] Đang render... {elapsed:.0f}/{total_duration:.0f}s")

        process.wait()
        if process.returncode != 0:
            raise RuntimeError(f"FFmpeg thất bại với mã lỗi {process.returncode}")
    finally:
        if suspended and sys.platform == "win32" and resume_process is not None:
            try:
                resume_process(int(process._handle))
            except Exception:
                pass
            suspended = False
        if process.poll() is None:
            try:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
            except Exception:
                pass
        if reader_thread is not None:
            reader_thread.join(timeout=1.0)
        if process.stdout is not None and (reader_thread is None or not reader_thread.is_alive()):
            try:
                process.stdout.close()
            except Exception:
                pass
