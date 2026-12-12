"""
Hardware-aware FFmpeg compatibility checker & secure in-app component installer.

Responsibilities:
  1. Inspect the active ``ffmpeg.exe`` (version, build type, Vulkan GPU filters,
     core filters) against the host machine's detected GPU hardware.
  2. Download, cryptographically verify (Ed25519 manifest + SHA-256 of zip and
     extracted binaries), and atomically install ``FFmpegPackageInfo`` into
     ``%LOCALAPPDATA%/EncoMie/bin`` alongside a signed ``ffmpeg_receipt.json``
     (writable without UAC, survives app updates, resistant to binary hijacking).
  3. Refresh runtime FFmpeg paths and hardware probe caches on the UI thread so
     GPU acceleration takes effect immediately without restarting EncoMie.
"""

from __future__ import annotations

import hmac
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.app_paths import atomic_write_json, file_lock, get_ffmpeg_path, get_ffprobe_path, get_user_bin_dir
from core.security import compute_file_sha256
from core.updater import (
    FFmpegPackageInfo,
    MAX_FFMPEG_ZIP_BYTES,
    UpdateCancelledError,
    UpdateError,
    UpdateSecurityError,
    download_verified_zip,
    safe_extract_zip,
    updates_root_dir,
)

logger = logging.getLogger(__name__)

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_VER_RE = re.compile(r"ffmpeg\s+version\s+([0-9]+(?:\.[0-9]+){1,2})", re.IGNORECASE)
_RUNTIME_RELOAD_LOCK = threading.Lock()


@dataclass(frozen=True)
class FFmpegHealth:
    """Result of inspecting the active FFmpeg binary against this machine's hardware."""

    status: str  # "ok" | "missing" | "upgrade_gpu" | "outdated"
    ffmpeg_path: str
    version: str
    build_type: str  # "full" | "essentials" | "unknown"
    has_libplacebo: bool
    has_gblur_vulkan: bool
    has_gpu: bool
    reason_vi: str

    @property
    def needs_action(self) -> bool:
        return self.status in ("missing", "upgrade_gpu", "outdated")


def _parse_version_tuple(ver: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver or ""))
    return tuple(int(n) for n in nums[:3]) if nums else (0,)


def _is_version_older(current: str, target: str) -> bool:
    c = _parse_version_tuple(current)
    t = _parse_version_tuple(target)
    max_len = max(len(c), len(t))
    c_pad = c + (0,) * (max_len - len(c))
    t_pad = t + (0,) * (max_len - len(t))
    return c_pad < t_pad


def inspect_ffmpeg_health(
    ffmpeg_path: Optional[str] = None,
    *,
    manifest_ffmpeg: Optional[FFmpegPackageInfo] = None,
) -> FFmpegHealth:
    """Inspect active FFmpeg binary and classify compatibility with host hardware."""
    path = ffmpeg_path or get_ffmpeg_path()
    from utils.gpu_detect import detect_gpu_vendors

    vendors = detect_gpu_vendors()
    has_gpu = bool(vendors)

    if not path or (path != "ffmpeg" and not os.path.isfile(path)):
        return FFmpegHealth(
            status="missing",
            ffmpeg_path=path or "",
            version="",
            build_type="unknown",
            has_libplacebo=False,
            has_gblur_vulkan=False,
            has_gpu=has_gpu,
            reason_vi="Không tìm thấy FFmpeg trên máy. Cần cài đặt FFmpeg để render video.",
        )

    try:
        ver_proc = subprocess.run(
            [path, "-version"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=_NO_WINDOW,
        )
    except Exception as exc:
        return FFmpegHealth(
            status="missing",
            ffmpeg_path=path,
            version="",
            build_type="unknown",
            has_libplacebo=False,
            has_gblur_vulkan=False,
            has_gpu=has_gpu,
            reason_vi=f"Không thể chạy FFmpeg hiện tại ({exc}). Cần cài lại FFmpeg.",
        )

    if ver_proc.returncode != 0:
        return FFmpegHealth(
            status="missing",
            ffmpeg_path=path,
            version="",
            build_type="unknown",
            has_libplacebo=False,
            has_gblur_vulkan=False,
            has_gpu=has_gpu,
            reason_vi="Tệp FFmpeg hiện tại bị lỗi hoặc hỏng. Cần cài đặt lại.",
        )

    first_line = (ver_proc.stdout or "").splitlines()[0] if (ver_proc.stdout or "").splitlines() else ""
    m = _VER_RE.search(first_line)
    version = m.group(1) if m else ""
    low_line = first_line.lower()
    if "full_build" in low_line:
        build_type = "full"
    elif "essentials" in low_line:
        build_type = "essentials"
    else:
        build_type = "unknown"

    has_libplacebo = False
    has_gblur_vulkan = False
    try:
        flt_proc = subprocess.run(
            [path, "-hide_banner", "-filters"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=_NO_WINDOW,
        )
        flt_out = flt_proc.stdout or ""
        if flt_proc.returncode == 0:
            has_libplacebo = "libplacebo" in flt_out
            has_gblur_vulkan = "gblur_vulkan" in flt_out
            if has_libplacebo and has_gblur_vulkan and build_type == "unknown":
                build_type = "full"
    except Exception:
        pass

    # Anti-downgrade: never recommend a package strictly older than the active FFmpeg
    pkg_not_older = (
        manifest_ffmpeg is None
        or not version
        or not _is_version_older(manifest_ffmpeg.version, version)
    )

    # 1. Machine has GPU, but FFmpeg lacks Vulkan GPU filters -> recommend Full upgrade
    if has_gpu and (not has_libplacebo or not has_gblur_vulkan) and pkg_not_older:
        return FFmpegHealth(
            status="upgrade_gpu",
            ffmpeg_path=path,
            version=version,
            build_type=build_type,
            has_libplacebo=has_libplacebo,
            has_gblur_vulkan=has_gblur_vulkan,
            has_gpu=True,
            reason_vi=(
                f"FFmpeg hiện tại ({version or 'cũ'}, bản rút gọn) chưa hỗ trợ tăng tốc GPU Vulkan "
                f"(libplacebo/gblur_vulkan). Nâng cấp lên bản Full giúp render chỉnh màu & làm mờ nhanh gấp ~2×."
            ),
        )

    # 2. Check against manifest recommended version (strictly newer)
    if manifest_ffmpeg is not None and version and _is_version_older(version, manifest_ffmpeg.version):
        return FFmpegHealth(
            status="outdated",
            ffmpeg_path=path,
            version=version,
            build_type=build_type,
            has_libplacebo=has_libplacebo,
            has_gblur_vulkan=has_gblur_vulkan,
            has_gpu=has_gpu,
            reason_vi=(
                f"Đang dùng FFmpeg {version}. Đã có bản FFmpeg {manifest_ffmpeg.version} mới hơn "
                f"tương thích tốt hơn với hệ thống."
            ),
        )

    return FFmpegHealth(
        status="ok",
        ffmpeg_path=path,
        version=version,
        build_type=build_type,
        has_libplacebo=has_libplacebo,
        has_gblur_vulkan=has_gblur_vulkan,
        has_gpu=has_gpu,
        reason_vi=(
            f"FFmpeg {version or 'hiện tại'} ({'Full GPU' if has_libplacebo else 'Tiêu chuẩn'}) "
            f"hoàn toàn tương thích với máy của bạn."
        ),
    )


def reload_runtime_ffmpeg_paths() -> tuple[str, str]:
    """Thread-safe refresh of active FFMPEG_PATH/FFPROBE_PATH and hardware probe caches."""
    with _RUNTIME_RELOAD_LOCK:
        new_ffmpeg = get_ffmpeg_path()
        new_ffprobe = get_ffprobe_path()
        try:
            import core.video_processor as vp

            vp.FFMPEG_PATH = new_ffmpeg
            vp.FFPROBE_PATH = new_ffprobe
        except Exception:
            pass
        try:
            import utils.gpu_detect as gd

            gd.FFMPEG_PATH = new_ffmpeg
            gd.FFPROBE_PATH = new_ffprobe
            gd._VULKAN_PROBE_CACHE.clear()
            gd._CODEC_PROBE_CACHE.clear()
        except Exception:
            pass
        return new_ffmpeg, new_ffprobe


def _find_unique_extracted_binary(staging_dir: Path, filename: str) -> Optional[Path]:
    """Locate a unique binary inside staging_dir; reject duplicate entries to prevent ambiguity."""
    target_lower = filename.lower()
    matches = [p for p in staging_dir.rglob("*") if p.is_file() and p.name.lower() == target_lower]
    if len(matches) > 1:
        raise UpdateSecurityError(f"Gói FFmpeg chứa nhiều tệp {filename!r} trùng lặp")
    return matches[0] if matches else None


def _smoke_test_binary(exe_path: Path) -> None:
    smoke = subprocess.run(
        [str(exe_path), "-version"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=6,
        creationflags=_NO_WINDOW,
    )
    if smoke.returncode != 0:
        raise UpdateError(f"Tệp {exe_path.name} mới cài đặt không khởi chạy được (smoke test thất bại)")


def install_ffmpeg_package(
    pkg: FFmpegPackageInfo,
    *,
    manifest_token: str = "",
    progress_cb: Optional[Callable[[int, int], None]] = None,
    stage_cb: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    is_render_active: Optional[Callable[[], bool]] = None,
    target_dir: Optional[Path] = None,
    allow_hosts: Optional[set[str]] = None,
    allow_downgrade: bool = False,
) -> Path:
    """Download, verify SHA-256, and atomically install FFmpeg (+ verified FFprobe) into user bin dir.

    Security & reliability guarantees:
      - Refuses to swap binaries while a render is active.
      - Enforces anti-downgrade against the currently installed FFmpeg version.
      - Reuses ``download_verified_zip`` (HTTPS allowlist, redirect validation, streaming SHA-256).
      - Reuses ``safe_extract_zip(..., require_exe=False)`` (zip-slip/symlink/ADS protection).
      - Rejects duplicate archive binaries and verifies SHA-256 via ``hmac.compare_digest``.
      - Only installs ``ffprobe.exe`` when ``pkg.ffprobe_sha256`` is non-empty and verified.
      - Smoke-tests staged binaries BEFORE swapping, protected by cross-process ``file_lock``.
      - Complete rollback on any failure (including first-time install with no prior backup).
      - Atomically writes ``ffmpeg_receipt.json`` with the signed Ed25519 manifest token.
    """
    if is_render_active and is_render_active():
        raise UpdateError("Không thể cập nhật FFmpeg trong lúc đang render. Vui lòng đợi render xong hoặc hủy render trước.")

    if not allow_downgrade:
        cur_health = inspect_ffmpeg_health()
        if cur_health.version and _is_version_older(pkg.version, cur_health.version):
            raise UpdateSecurityError(
                f"Từ chối hạ cấp FFmpeg từ {cur_health.version} xuống {pkg.version}"
            )

    dest_dir = Path(target_dir) if target_dir is not None else get_user_bin_dir()
    work_root = updates_root_dir()
    staging_dir = Path(tempfile.mkdtemp(prefix="ffmpeg_stage_", dir=str(work_root)))
    zip_dest = staging_dir / "package.zip"
    extract_dir = staging_dir / "extracted"

    try:
        if stage_cb:
            stage_cb(f"Đang tải bộ FFmpeg {pkg.version}...")
        download_verified_zip(
            pkg.url,
            zip_dest,
            expected_sha256=pkg.sha256,
            expected_size=pkg.size,
            max_size_cap=MAX_FFMPEG_ZIP_BYTES,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            allow_hosts=allow_hosts,
        )

        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelledError("Đã hủy cài đặt FFmpeg")

        if stage_cb:
            stage_cb("Đang giải nén & kiểm tra chữ ký SHA-256...")
        safe_extract_zip(
            zip_dest,
            extract_dir,
            require_exe=False,
            cancel_event=cancel_event,
        )

        extracted_ffmpeg = _find_unique_extracted_binary(extract_dir, "ffmpeg.exe")
        if extracted_ffmpeg is None:
            raise UpdateSecurityError("Gói tải về không chứa ffmpeg.exe")
        actual_ff_sha = compute_file_sha256(extracted_ffmpeg).lower()
        if not hmac.compare_digest(actual_ff_sha, pkg.ffmpeg_sha256.lower()):
            raise UpdateSecurityError(
                f"SHA-256 của ffmpeg.exe không khớp (kỳ vọng {pkg.ffmpeg_sha256[:12]}..., nhận {actual_ff_sha[:12]}...)"
            )

        extracted_ffprobe: Optional[Path] = None
        if pkg.ffprobe_sha256:
            extracted_ffprobe = _find_unique_extracted_binary(extract_dir, "ffprobe.exe")
            if extracted_ffprobe is None:
                raise UpdateSecurityError("Gói tải về thiếu ffprobe.exe")
            actual_fp_sha = compute_file_sha256(extracted_ffprobe).lower()
            if not hmac.compare_digest(actual_fp_sha, pkg.ffprobe_sha256.lower()):
                raise UpdateSecurityError("SHA-256 của ffprobe.exe không khớp")

        if stage_cb:
            stage_cb("Đang kiểm tra hoạt động & cài đặt FFmpeg mới...")

        dest_dir.mkdir(parents=True, exist_ok=True)
        lock_path = dest_dir / ".ffmpeg_install.lock"
        with file_lock(lock_path, timeout_s=15.0):
            if is_render_active and is_render_active():
                raise UpdateError("Đang có tiến trình render chạy, đã hủy bước thay thế FFmpeg để tránh xung đột.")

            pid_tag = f"{os.getpid()}_{threading.get_ident()}"
            final_ffmpeg = dest_dir / "ffmpeg.exe"
            final_ffprobe = dest_dir / "ffprobe.exe"
            bak_ffmpeg = dest_dir / f".ffmpeg.bak_{pid_tag}.exe"
            bak_ffprobe = dest_dir / f".ffprobe.bak_{pid_tag}.exe"
            tmp_ffmpeg = dest_dir / f".ffmpeg.tmp_{pid_tag}.exe"
            tmp_ffprobe = dest_dir / f".ffprobe.tmp_{pid_tag}.exe"

            moved_old_ffmpeg = False
            moved_old_ffprobe = False
            swapped_ffmpeg = False
            swapped_ffprobe = False
            try:
                shutil.copy2(extracted_ffmpeg, tmp_ffmpeg)
                _smoke_test_binary(tmp_ffmpeg)

                if extracted_ffprobe is not None:
                    shutil.copy2(extracted_ffprobe, tmp_ffprobe)
                    _smoke_test_binary(tmp_ffprobe)

                if final_ffmpeg.exists():
                    os.replace(final_ffmpeg, bak_ffmpeg)
                    moved_old_ffmpeg = True
                os.replace(tmp_ffmpeg, final_ffmpeg)
                swapped_ffmpeg = True

                if extracted_ffprobe is not None:
                    if final_ffprobe.exists():
                        os.replace(final_ffprobe, bak_ffprobe)
                        moved_old_ffprobe = True
                    os.replace(tmp_ffprobe, final_ffprobe)
                    swapped_ffprobe = True

                if manifest_token:
                    atomic_write_json(
                        dest_dir / "ffmpeg_receipt.json",
                        {
                            "version": pkg.version,
                            "manifest_token": manifest_token,
                        },
                    )

                for bak in (bak_ffmpeg, bak_ffprobe):
                    if bak.exists():
                        try:
                            bak.unlink()
                        except OSError:
                            pass
            except Exception:
                # Complete rollback for both upgrade and first-time install failures
                if moved_old_ffmpeg and bak_ffmpeg.exists():
                    try:
                        os.replace(bak_ffmpeg, final_ffmpeg)
                    except OSError:
                        pass
                elif swapped_ffmpeg and final_ffmpeg.exists():
                    try:
                        final_ffmpeg.unlink()
                    except OSError:
                        pass

                if moved_old_ffprobe and bak_ffprobe.exists():
                    try:
                        os.replace(bak_ffprobe, final_ffprobe)
                    except OSError:
                        pass
                elif swapped_ffprobe and final_ffprobe.exists():
                    try:
                        final_ffprobe.unlink()
                    except OSError:
                        pass

                for tmp in (tmp_ffmpeg, tmp_ffprobe):
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
                raise

        logger.info("[ffmpeg_manager] Installed FFmpeg %s into %s", pkg.version, dest_dir)
        return final_ffmpeg
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
