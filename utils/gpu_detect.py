"""Utility: detect NVIDIA GPU, NVENC support, and system resources via FFmpeg / nvidia-smi."""

import subprocess
import sys

from core.app_paths import get_bin_dir, get_ffmpeg_path, get_ffprobe_path

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

LOCAL_BIN_DIR = get_bin_dir()
FFMPEG_PATH = get_ffmpeg_path()
FFPROBE_PATH = get_ffprobe_path()


def is_gpu_codec(codec: str) -> bool:
    """Return True if the FFmpeg video codec name is a hardware GPU encoder."""
    c = str(codec or "").lower()
    return any(tag in c for tag in ("nvenc", "_qsv", "_amf"))


def detect_gpu() -> dict:
    """
    Returns dict with keys:
      - available (bool)
      - name (str)
      - nvenc_h264 (bool)
      - nvenc_hevc (bool)
      - nvenc_av1 (bool)
      - qsv_h264 / qsv_hevc / qsv_av1 (bool)
      - amf_h264 / amf_hevc / amf_av1 (bool)
    """
    info = {
        "available": False,
        "name": "Không tìm thấy GPU",
        "nvenc_h264": False,
        "nvenc_hevc": False,
        "nvenc_av1": False,
        "qsv_h264": False,
        "qsv_hevc": False,
        "qsv_av1": False,
        "amf_h264": False,
        "amf_hevc": False,
        "amf_av1": False,
    }

    # Check nvidia-smi
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=5,
            creationflags=_NO_WINDOW,
        )
        if r.returncode == 0 and r.stdout.strip():
            info["available"] = True
            info["name"] = r.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass

    # Check FFmpeg hardware encoders
    try:
        r = subprocess.run(
            [FFMPEG_PATH, "-encoders"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=10,
            creationflags=_NO_WINDOW,
        )
        out = r.stdout + r.stderr
        for key, enc in (
            ("nvenc_h264", "h264_nvenc"),
            ("nvenc_hevc", "hevc_nvenc"),
            ("nvenc_av1", "av1_nvenc"),
            ("qsv_h264", "h264_qsv"),
            ("qsv_hevc", "hevc_qsv"),
            ("qsv_av1", "av1_qsv"),
            ("amf_h264", "h264_amf"),
            ("amf_hevc", "hevc_amf"),
            ("amf_av1", "av1_amf"),
        ):
            if enc in out:
                info[key] = True
    except Exception:
        pass

    return info


def check_ffmpeg() -> bool:
    try:
        result = subprocess.run([FFMPEG_PATH, "-version"], capture_output=True, timeout=5, creationflags=_NO_WINDOW)
        return result.returncode == 0
    except Exception:
        return False


def check_ffprobe() -> bool:
    try:
        result = subprocess.run([FFPROBE_PATH, "-version"], capture_output=True, timeout=5, creationflags=_NO_WINDOW)
        return result.returncode == 0
    except Exception:
        return False


_CPU_NAME_CACHE = None
_CPU_TICKS_CACHE = None  # (idle, kernel, user) from the previous GetSystemTimes call


def _cpu_name() -> str:
    """Processor name from the registry (instant, no subprocess). Cached."""
    global _CPU_NAME_CACHE
    if _CPU_NAME_CACHE is not None:
        return _CPU_NAME_CACHE
    name = "—"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            name = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except Exception:
        pass
    _CPU_NAME_CACHE = name
    return name


def _cpu_load_pct() -> int:
    """System-wide CPU load via GetSystemTimes deltas (µs, no subprocess)."""
    global _CPU_TICKS_CACHE
    try:
        import ctypes
        from ctypes import wintypes

        idle = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return 0

        def _u64(ft):
            return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

        cur = (_u64(idle), _u64(kernel), _u64(user))
        if _CPU_TICKS_CACHE is None:
            _CPU_TICKS_CACHE = cur
            return 0
        di = cur[0] - _CPU_TICKS_CACHE[0]
        dk = cur[1] - _CPU_TICKS_CACHE[1]
        du = cur[2] - _CPU_TICKS_CACHE[2]
        _CPU_TICKS_CACHE = cur
        total = dk + du  # kernel time already includes idle
        if total <= 0:
            return 0
        return max(0, min(100, int(round((1 - di / total) * 100))))
    except Exception:
        return 0


def _ram_info() -> tuple[float, float, int]:
    """(total_gb, free_gb, used_pct) via GlobalMemoryStatusEx (instant)."""
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return 0.0, 0.0, 0
        gb = 1024 ** 3
        return (round(m.ullTotalPhys / gb, 1),
                round(m.ullAvailPhys / gb, 1),
                int(m.dwMemoryLoad))
    except Exception:
        return 0.0, 0.0, 0


def detect_system_info() -> dict:
    """
    Live system metrics. CPU + RAM come from Win32 calls (microseconds); only
    GPU stats still shell out to nvidia-smi. Safe to call on a background thread
    every few seconds — NOT on the UI thread on a hot timer.

    Keys: cpu_name, cpu_load_pct, ram_total_gb, ram_free_gb, ram_used_pct,
          gpu_name, gpu_available, vram_total_mb, vram_free_mb, gpu_power_w
    """
    ram_total, ram_free, ram_pct = _ram_info()
    info = {
        "cpu_name": _cpu_name(),
        "cpu_load_pct": _cpu_load_pct(),
        "ram_total_gb": ram_total,
        "ram_free_gb": ram_free,
        "ram_used_pct": ram_pct,
        "gpu_name": "Khong co GPU",
        "gpu_available": False,
        "vram_total_mb": 0,
        "vram_free_mb": 0,
        "gpu_power_w": "—",
    }

    # GPU via nvidia-smi (CSV: name, vram_total_MB, vram_free_MB, power_W)
    try:
        r = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=name,memory.total,memory.free,power.draw",
             "--format=csv,noheader,nounits"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=5,
            creationflags=_NO_WINDOW,
        )
        if r.returncode == 0 and r.stdout.strip():
            parts = [p.strip() for p in r.stdout.strip().split(",")]
            info["gpu_available"] = True
            info["gpu_name"] = parts[0]
            if len(parts) >= 4:
                info["vram_total_mb"] = int(parts[1])
                info["vram_free_mb"] = int(parts[2])
                info["gpu_power_w"] = parts[3] + " W"
            elif len(parts) >= 2:
                info["vram_total_mb"] = int(parts[1])
    except Exception:
        pass

    return info


_VULKAN_PROBE_CACHE: dict[str, bool] = {}


def has_vulkan_libplacebo(ffmpeg_path: str) -> bool:
    """Return True if ffmpeg_path supports Vulkan GPU device + libplacebo + gblur_vulkan.

    Runs a 1-frame real Vulkan smoke test once per ffmpeg_path and caches the result
    for the session so machines without Vulkan or with essentials FFmpeg cleanly fall
    back to CPU filtering with zero crashes.
    """
    key = str(ffmpeg_path or "")
    if key in _VULKAN_PROBE_CACHE:
        return _VULKAN_PROBE_CACHE[key]
    ok = False
    try:
        flt = subprocess.run(
            [key, "-hide_banner", "-filters"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=5,
            creationflags=_NO_WINDOW,
        )
        out = flt.stdout or ""
        if flt.returncode == 0 and "libplacebo" in out and "gblur_vulkan" in out:
            smoke = subprocess.run(
                [
                    key, "-v", "error",
                    "-init_hw_device", "vulkan=vk:0",
                    "-filter_hw_device", "vk",
                    "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.04",
                    "-vf", "format=yuv420p,hwupload,libplacebo=w=64:h=64:format=yuv420p,gblur_vulkan=sigma=1.0,hwdownload,format=yuv420p",
                    "-frames:v", "1", "-f", "null", "-",
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=10,
                creationflags=_NO_WINDOW,
            )
            ok = (smoke.returncode == 0)
    except Exception:
        ok = False
    _VULKAN_PROBE_CACHE[key] = ok
    return ok


_CODEC_PROBE_CACHE: dict[str, set[str]] = {}


def detect_gpu_vendors() -> set[str]:
    """Fast (<2ms) detection of installed GPU vendors ('nvidia', 'intel', 'amd') via Windows Registry."""
    vendors: set[str] = set()
    if sys.platform == "win32":
        try:
            import winreg
            class_key = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_key) as root:
                for idx in range(32):
                    try:
                        subname = winreg.EnumKey(root, idx)
                    except OSError:
                        break
                    if not subname.isdigit():
                        continue
                    try:
                        with winreg.OpenKey(root, subname) as sub:
                            desc, _ = winreg.QueryValueEx(sub, "DriverDesc")
                            low = str(desc or "").lower()
                            if "nvidia" in low or "geforce" in low or "quadro" in low or "rtx" in low:
                                vendors.add("nvidia")
                            elif "intel" in low:
                                vendors.add("intel")
                            elif "amd" in low or "radeon" in low:
                                vendors.add("amd")
                    except OSError:
                        continue
        except Exception:
            pass
    if "nvidia" not in vendors:
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, encoding="utf-8", errors="replace", timeout=3,
                creationflags=_NO_WINDOW,
            )
            if r.returncode == 0 and r.stdout.strip():
                vendors.add("nvidia")
        except Exception:
            pass
    return vendors


def detect_supported_codecs(ffmpeg_path: str) -> set[str]:
    """Detect which video encoders actually work on this machine's hardware + FFmpeg binary.

    Always includes CPU encoders ('libx264', 'libx265'). Only probes GPU encoders
    belonging to detected GPU vendors using a 1-frame 256x256 smoke test in parallel
    (~0.4s total) and caches the result per ffmpeg_path for the session.
    """
    key = str(ffmpeg_path or "")
    if key in _CODEC_PROBE_CACHE:
        return set(_CODEC_PROBE_CACHE[key])

    supported: set[str] = {"libx264", "libx265"}
    if not key:
        return supported

    vendors = detect_gpu_vendors()
    candidates: list[str] = []
    if "nvidia" in vendors:
        candidates.extend(["h264_nvenc", "hevc_nvenc", "av1_nvenc"])
    if "intel" in vendors:
        candidates.extend(["h264_qsv", "hevc_qsv"])
    if "amd" in vendors:
        candidates.extend(["h264_amf", "hevc_amf"])

    if candidates:
        from concurrent.futures import ThreadPoolExecutor

        def _probe_one(codec: str) -> str | None:
            try:
                r = subprocess.run(
                    [
                        key, "-v", "error",
                        "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.04:r=25",
                        "-pix_fmt", "nv12",
                        "-c:v", codec,
                        "-frames:v", "1",
                        "-f", "null", "-",
                    ],
                    capture_output=True, encoding="utf-8", errors="replace", timeout=6,
                    creationflags=_NO_WINDOW,
                )
                return codec if r.returncode == 0 else None
            except Exception:
                return None

        with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as ex:
            for ok_codec in ex.map(_probe_one, candidates):
                if ok_codec:
                    supported.add(ok_codec)

    _CODEC_PROBE_CACHE[key] = set(supported)
    return set(supported)
