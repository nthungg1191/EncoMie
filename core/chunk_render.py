"""
Chunked Parallel Render Engine for EncoMie (Phase 3 / P1).

Splits a single long video render into N frame-aligned video-only (-an) chunks
running in parallel FFmpeg processes (saturating multi-core P+E CPUs and multi-session
NVENC GPUs), then concatenates video losslessly (-c:v copy) and muxes the single
full audio track once (eliminating AAC priming clicks and A/V seam drift).
"""

from __future__ import annotations

import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Minimum video duration (seconds) to auto-enable chunked parallel rendering
CHUNK_MIN_DURATION_SEC = 180.0
# Minimum free disk headroom (bytes) required in temp & output dirs
CHUNK_MIN_FREE_BYTES = 1500 * 1024 * 1024


@dataclass(frozen=True)
class ChunkSpec:
    index: int
    start_sec: float
    end_sec: float
    duration_sec: float
    frame_count: int


def parse_fps_float(fps_val: str | float | int | None, default: float = 30.0) -> float:
    """Parse FPS strings like '30', '24000/1001', '23.976' into a positive float."""
    if fps_val is None or fps_val == "":
        return default
    if isinstance(fps_val, (int, float)):
        return float(fps_val) if fps_val > 0 else default
    s = "".join(str(fps_val).split())
    if "/" in s:
        try:
            num, den = s.split("/", 1)
            v = float(num) / float(den)
            return v if v > 0 else default
        except (ValueError, ZeroDivisionError):
            return default
    try:
        v = float(s)
        return v if v > 0 else default
    except ValueError:
        return default


def resolve_chunk_count(
    total_duration: float,
    *,
    use_gpu: bool,
    logical_cpus: int,
    planned_renders: int = 1,
    ultra_turbo: bool = False,
    min_duration: float = CHUNK_MIN_DURATION_SEC,
) -> int:
    """Return optimal number of parallel chunks (1 = disabled / single-stream)."""
    # Only chunk when a single logical render owns the machine (or Ultra Turbo)
    if planned_renders > 1 and not ultra_turbo:
        return 1
    if total_duration < min_duration:
        return 1
    if logical_cpus < 8:
        return 1

    # Cap at 3 chunks on GPU (empirically fastest on heavy multi-layer + LUT3D graphs
    # without L3 cache / RAM bandwidth thrashing, and well within NVENC session limits)
    if use_gpu:
        max_chunks = 3 if total_duration >= 300.0 else 2
    else:
        max_chunks = min(3, max(2, logical_cpus // 4))

    # Avoid tiny chunks (< 45s each) in normal operation
    if min_duration >= 60.0:
        max_by_dur = max(1, int(total_duration // 45.0))
        return max(1, min(max_chunks, max_by_dur))
    return max(2, max_chunks)


def has_chunk_disk_headroom(directories: list[Path], min_free_bytes: int = CHUNK_MIN_FREE_BYTES) -> bool:
    for d in directories:
        try:
            if shutil.disk_usage(str(d)).free < min_free_bytes:
                return False
        except OSError:
            return False
    return True


def compute_chunk_ranges(
    total_duration: float,
    num_chunks: int,
    fps: float = 30.0,
) -> list[ChunkSpec]:
    """Partition [0, total_duration] into `num_chunks` exact integer-frame ranges."""
    fps = fps if fps > 0 else 30.0
    n = max(1, int(num_chunks))
    total_frames = max(n, int(round(total_duration * fps)))
    base_frames = total_frames // n
    rem = total_frames % n

    specs: list[ChunkSpec] = []
    cur_frame = 0
    for i in range(n):
        cnt = base_frames + (1 if i < rem else 0)
        end_frame = cur_frame + cnt
        start_sec = cur_frame / fps
        end_sec = end_frame / fps
        specs.append(
            ChunkSpec(
                index=i,
                start_sec=start_sec,
                end_sec=end_sec,
                duration_sec=cnt / fps,
                frame_count=cnt,
            )
        )
        cur_frame = end_frame
    return specs


# ---------------------------------------------------------------------------
# Subtitle (.ass & .srt) exact timestamp slicing
# ---------------------------------------------------------------------------

_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{2})$")
_SRT_RANGE_RE = re.compile(
    r"^\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})(.*)$"
)


def _ass_to_ms(ts: str) -> Optional[int]:
    m = _ASS_TIME_RE.match(ts.strip())
    if not m:
        return None
    h, mn, s, cs = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return ((h * 3600 + mn * 60 + s) * 1000) + cs * 10


def _ms_to_ass(ms: int) -> str:
    ms = max(0, int(ms))
    cs_total = int(round(ms / 10.0))
    cs = cs_total % 100
    s_total = cs_total // 100
    s = s_total % 60
    m_total = s_total // 60
    mn = m_total % 60
    h = m_total // 60
    return f"{h}:{mn:02d}:{s:02d}.{cs:02d}"


def _ms_to_srt(ms: int) -> str:
    ms = max(0, int(ms))
    rem_ms = ms % 1000
    s_total = ms // 1000
    s = s_total % 60
    m_total = s_total // 60
    mn = m_total % 60
    h = m_total // 60
    return f"{h:02d}:{mn:02d}:{s:02d},{rem_ms:03d}"


def slice_ass_file(src_ass: str, dst_ass: str, start_sec: float, end_sec: float) -> bool:
    """Slice an ASS file to [start_sec, end_sec), clamping and shifting all Dialogue layers."""
    start_ms = int(round(start_sec * 1000.0))
    end_ms = int(round(end_sec * 1000.0))
    if end_ms <= start_ms:
        return False

    raw_lines = Path(src_ass).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    out_lines: list[str] = []
    in_events = False
    has_dialogue = False

    for line in raw_lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.lower() == "[events]"
            out_lines.append(line)
            continue

        if in_events and stripped.startswith("Dialogue:"):
            prefix, rest = line.split(":", 1)
            # ASS Dialogue fields: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
            parts = rest.split(",", 9)
            if len(parts) < 10:
                continue
            ev_start = _ass_to_ms(parts[1])
            ev_end = _ass_to_ms(parts[2])
            if ev_start is None or ev_end is None:
                continue
            if ev_end <= start_ms or ev_start >= end_ms:
                continue
            new_start = max(ev_start, start_ms) - start_ms
            new_end = min(ev_end, end_ms) - start_ms
            if new_end - new_start < 10:
                continue
            parts[1] = _ms_to_ass(new_start)
            parts[2] = _ms_to_ass(new_end)
            out_lines.append(f"{prefix}:{','.join(parts)}")
            has_dialogue = True
        else:
            out_lines.append(line)

    Path(dst_ass).write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return has_dialogue


def slice_srt_file(src_srt: str, dst_srt: str, start_sec: float, end_sec: float) -> bool:
    """Slice an SRT file to [start_sec, end_sec), clamping and shifting all cue timestamps."""
    start_ms = int(round(start_sec * 1000.0))
    end_ms = int(round(end_sec * 1000.0))
    if end_ms <= start_ms:
        return False

    text = Path(src_srt).read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\r?\n\r?\n+", text.strip())
    out_blocks: list[str] = []
    idx = 1

    for block in blocks:
        lines = block.splitlines()
        if len(lines) < 2:
            continue
        ts_idx = 0
        m = _SRT_RANGE_RE.match(lines[0])
        if not m and len(lines) >= 2:
            ts_idx = 1
            m = _SRT_RANGE_RE.match(lines[1])
        if not m:
            continue
        ev_start = ((int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))) * 1000) + int(m.group(4))
        ev_end = ((int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7))) * 1000) + int(m.group(8))
        tail = m.group(9) or ""
        if ev_end <= start_ms or ev_start >= end_ms:
            continue
        new_start = max(ev_start, start_ms) - start_ms
        new_end = min(ev_end, end_ms) - start_ms
        if new_end - new_start < 10:
            continue
        body = "\n".join(lines[ts_idx + 1 :])
        if not body.strip():
            continue
        out_blocks.append(f"{idx}\n{_ms_to_srt(new_start)} --> {_ms_to_srt(new_end)}{tail}\n{body}")
        idx += 1

    Path(dst_srt).write_text("\n\n".join(out_blocks) + ("\n" if out_blocks else ""), encoding="utf-8")
    return bool(out_blocks)


def slice_subtitle_file(src_path: str, dst_path: str, start_sec: float, end_sec: float) -> str:
    """Slice `.ass` or `.srt` for chunk `[start_sec, end_sec)`. Returns `dst_path` if any cue exists, else ''."""
    if not src_path or not os.path.exists(src_path):
        return ""
    ext = Path(src_path).suffix.lower()
    if ext == ".ass":
        has_any = slice_ass_file(src_path, dst_path, start_sec, end_sec)
        return dst_path if has_any else ""
    if ext == ".srt":
        has_any = slice_srt_file(src_path, dst_path, start_sec, end_sec)
        return dst_path if has_any else ""
    return ""


def write_concat_manifest(chunk_paths: list[str], manifest_path: Path) -> Path:
    """Write an FFmpeg concat demuxer file safely escaping single quotes and backslashes."""
    lines = []
    for p in chunk_paths:
        norm = str(Path(p).resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{norm}'")
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return manifest_path


def make_chunk_cpu_plan(parent_plan: dict, num_chunks: int) -> dict:
    """Divide parent job's thread budget cleanly across N internal chunk FFmpeg workers."""
    n = max(1, int(num_chunks))
    f_thr = max(3, int(parent_plan.get("filter_threads", 4)) // n)
    enc_raw = int(parent_plan.get("encoder_threads", 0))
    e_thr = 0 if enc_raw == 0 else max(1, enc_raw // n)
    d_thr = max(2, int(parent_plan.get("decoder_threads", 4)) // n)
    return {
        "mode": parent_plan.get("mode", "turbo"),
        "renders": int(parent_plan.get("renders", 1)),
        "filter_threads": f_thr,
        "encoder_threads": e_thr,
        "decoder_threads": d_thr,
        "surfaces_override": 8,  # Cap per-chunk NVENC surfaces so N chunks stay VRAM-lean
    }
