"""Privacy-first client error telemetry, rotating local render log, and
exported-video post-check for EncoMie (v1.9.4).

- Strips user profile paths, emails, license keys, and bearer tokens BEFORE
  any payload leaves the machine.
- Deduplicates by fingerprint (max 1 send / 10 min per fingerprint, max 20/day).
- Never blocks UI or render threads (daemon thread, 5s timeout, silent on failure).
- Respects `telemetry_enabled` in settings.json (default True).
"""

from __future__ import annotations

import hashlib
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback
from typing import Any, Optional

from core.version import APP_VERSION

DEFAULT_TELEMETRY_URL = "https://encomie-server.19novemberrr.workers.dev/api/telemetry/error"

_DEDUPE_WINDOW_S = 600.0  # 10 minutes per fingerprint
_DAILY_MAX_REPORTS = 20

_STATE_LOCK = threading.Lock()
_RECENT_FINGERPRINTS: dict[str, float] = {}
_DAILY_COUNT = 0
_DAILY_DAY = ""

_RENDER_LOGGER: Optional[logging.Logger] = None
_RENDER_LOG_LOCK = threading.Lock()
_HOOKS_INSTALLED = False

_WIN_USER_RE = re.compile(r"([A-Za-z]:[\\/]+Users[\\/]+)([^\\/\"'\r\n]+?(?=[\\/])|[^\\/\s\"']+)", re.IGNORECASE)
_POSIX_USER_RE = re.compile(r"(/(?:home|Users)/)([^/\s\"']+)")
_KEY_RE = re.compile(r"\bENC[OM]-[A-Z0-9]{2,6}(?:-[A-Z0-9]{2,8}){1,4}\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE)
_GH_TOKEN_RE = re.compile(r"\bgithub_pat_[A-Za-z0-9_]+\b")


def sanitize_error_text(text: Any, max_len: int = 4000) -> str:
    """Remove local user paths, emails, license keys, and tokens from error text."""
    if text is None:
        return ""
    s = str(text).strip()
    if not s:
        return ""
    s = _WIN_USER_RE.sub(r"\1<REDACTED>", s)
    s = _POSIX_USER_RE.sub(r"\1<REDACTED>", s)
    s = _KEY_RE.sub("ENCO-<REDACTED>", s)
    s = _EMAIL_RE.sub("<EMAIL>", s)
    s = _BEARER_RE.sub(r"\1<TOKEN>", s)
    s = _GH_TOKEN_RE.sub("<TOKEN>", s)
    if len(s) > max_len:
        s = s[: max_len - 3] + "..."
    return s


def get_render_log_path() -> Path:
    """Return path to the rotating local render log under %LOCALAPPDATA%\\EncoMie\\logs."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    log_dir = Path(base) / "EncoMie" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "render.log"


def get_render_logger() -> logging.Logger:
    """Return a lazily initialized rotating file logger (2 MB x 3 backups)."""
    global _RENDER_LOGGER
    with _RENDER_LOG_LOCK:
        if _RENDER_LOGGER is not None:
            return _RENDER_LOGGER
        lg = logging.getLogger("encomie.render_file")
        lg.setLevel(logging.INFO)
        lg.propagate = False
        if not lg.handlers:
            try:
                handler = RotatingFileHandler(
                    str(get_render_log_path()),
                    maxBytes=2 * 1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                )
                handler.setFormatter(
                    logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
                )
                lg.addHandler(handler)
            except OSError:
                lg.addHandler(logging.NullHandler())
        _RENDER_LOGGER = lg
        return lg


def _is_telemetry_enabled() -> bool:
    if os.environ.get("ENCOMIE_DISABLE_TELEMETRY", "").strip() in ("1", "true", "yes"):
        return False
    try:
        from utils.settings import load as load_settings
        settings = load_settings()
        return bool(settings.get("telemetry_enabled", True))
    except Exception:
        return True


def _get_device_id_safe() -> str:
    try:
        from core.hardware_id import get_machine_id
        return str(get_machine_id() or "")
    except Exception:
        return ""


def _compute_fingerprint(category: str, error_code: str, message: str) -> str:
    top = (message or "").splitlines()[0][:120] if message else ""
    raw = f"{category}|{error_code}|{APP_VERSION}|{top}"
    return "err_" + hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:12]


def _should_send(fingerprint: str, now: Optional[float] = None) -> bool:
    global _DAILY_COUNT, _DAILY_DAY
    t = time.time() if now is None else now
    day = time.strftime("%Y-%m-%d", time.gmtime(t))
    with _STATE_LOCK:
        if day != _DAILY_DAY:
            _DAILY_DAY = day
            _DAILY_COUNT = 0
            _RECENT_FINGERPRINTS.clear()
        if _DAILY_COUNT >= _DAILY_MAX_REPORTS:
            return False
        last = _RECENT_FINGERPRINTS.get(fingerprint)
        if last is not None and (t - last) < _DEDUPE_WINDOW_S:
            return False
        _RECENT_FINGERPRINTS[fingerprint] = t
        _DAILY_COUNT += 1
        return True


def _sanitize_meta_value(val: Any, depth: int = 0) -> Any:
    if depth > 3:
        return sanitize_error_text(val, 200)
    if isinstance(val, str):
        return sanitize_error_text(val, 300)
    if isinstance(val, dict):
        return {
            sanitize_error_text(k, 40): _sanitize_meta_value(v, depth + 1)
            for k, v in list(val.items())[:15]
        }
    if isinstance(val, (list, tuple)):
        return [_sanitize_meta_value(item, depth + 1) for item in list(val)[:15]]
    return val


def _send_payload_sync(payload: dict[str, Any], url: str = DEFAULT_TELEMETRY_URL) -> bool:
    try:
        import requests
        resp = requests.post(url, json=payload, timeout=5)
        return resp.status_code == 200
    except Exception:
        return False


def report_error(
    category: str,
    error_code: str,
    message: str,
    *,
    trace: str = "",
    meta: Optional[dict[str, Any]] = None,
    gpu_name: str = "",
    codec: str = "",
    sync: bool = False,
) -> Optional[str]:
    """Sanitize, deduplicate, log locally, and asynchronously report an error to server."""
    clean_msg = sanitize_error_text(message, 500)
    clean_trace = sanitize_error_text(trace, 4000)
    fp = _compute_fingerprint(category, error_code, clean_msg or clean_trace)

    try:
        get_render_logger().warning("[%s:%s] %s", category, error_code, clean_msg)
    except Exception:
        pass

    if not _is_telemetry_enabled():
        return None
    if not _should_send(fp):
        return None

    clean_meta: Optional[dict[str, Any]] = None
    if isinstance(meta, dict):
        clean_meta = _sanitize_meta_value(meta, 0)

    payload: dict[str, Any] = {
        "fingerprint": fp,
        "app_version": APP_VERSION,
        "category": category,
        "error_code": error_code,
        "message": clean_msg,
        "trace": clean_trace,
        "gpu_name": sanitize_error_text(gpu_name, 120),
        "codec": sanitize_error_text(codec, 48),
        "meta": clean_meta,
    }

    def _dispatch() -> None:
        payload["device_id"] = _get_device_id_safe()
        _send_payload_sync(payload)

    if sync:
        _dispatch()
    else:
        try:
            threading.Thread(
                target=_dispatch,
                name="EncoMieTelemetry",
                daemon=True,
            ).start()
        except Exception:
            pass
    return fp


def install_global_excepthook() -> None:
    """Hook sys.excepthook & threading.excepthook once to report uncaught crashes."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True

    orig_sys_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            try:
                tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
                report_error(
                    "crash",
                    f"E_PY_{exc_type.__name__}",
                    f"{exc_type.__name__}: {exc_value}",
                    trace=tb_str,
                )
            except Exception:
                pass
        orig_sys_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, "excepthook"):
        orig_thr_hook = threading.excepthook

        def _thr_hook(args):
            if not issubclass(args.exc_type, KeyboardInterrupt):
                try:
                    tb_str = "".join(
                        traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
                    )
                    report_error(
                        "crash",
                        f"E_THR_{args.exc_type.__name__}",
                        f"{args.exc_type.__name__}: {args.exc_value}",
                        trace=tb_str,
                    )
                except Exception:
                    pass
            orig_thr_hook(args)

        threading.excepthook = _thr_hook


def post_check_exported_video(
    output_path: str,
    expected_audio_dur: float,
    *,
    codec: str = "",
    resolution: str = "",
) -> Optional[str]:
    """Fast ffprobe post-check after export to catch PTS-freeze / duration anomalies.

    Returns a user-facing warning message if an anomaly is detected, else None.
    """
    if not output_path or not os.path.isfile(output_path):
        return None
    try:
        from core.video_processor import _probe_media_raw
        data = _probe_media_raw(output_path)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None
    streams = data.get("streams") or []
    v_st = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    a_st = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    if not v_st:
        return None

    try:
        v_dur = float(v_st.get("duration") or data.get("format", {}).get("duration") or 0.0)
    except (TypeError, ValueError):
        v_dur = 0.0
    try:
        a_dur = float(a_st.get("duration") or expected_audio_dur or 0.0) if a_st else float(expected_audio_dur or 0.0)
    except (TypeError, ValueError):
        a_dur = float(expected_audio_dur or 0.0)
    try:
        v_br = int(v_st.get("bit_rate") or 0)
    except (TypeError, ValueError):
        v_br = 0
    try:
        v_h = int(v_st.get("height") or 0)
    except (TypeError, ValueError):
        v_h = 0

    # 1. Severe duration mismatch (> 5s delta between video & audio)
    if v_dur > 5.0 and a_dur > 5.0 and abs(v_dur - a_dur) > 5.0:
        delta = v_dur - a_dur
        warn = (
            f"⚠ Hậu kiểm phát hiện lệch thời lượng video/audio: "
            f"video={v_dur:.1f}s vs audio={a_dur:.1f}s (lệch {delta:+.1f}s)"
        )
        report_error(
            "render_anomaly",
            "E_RENDER_DURATION_MISMATCH",
            warn,
            codec=codec,
            meta={"v_dur": round(v_dur, 2), "a_dur": round(a_dur, 2), "resolution": resolution, "v_br": v_br},
        )
        return warn

    # 2. Suspiciously low bitrate on 720p+ video longer than 30s (strong sign of frozen frames)
    if v_dur >= 30.0 and v_h >= 720 and 0 < v_br < 100_000:
        warn = (
            f"⚠ Hậu kiểm phát hiện bitrate video thấp bất thường ({v_br // 1000} kbps trên {v_h}p, "
            f"dài {v_dur:.0f}s) — có thể file nguồn/nền bị đứng hình."
        )
        report_error(
            "render_anomaly",
            "E_RENDER_LOW_BITRATE_FREEZE",
            warn,
            codec=codec,
            meta={"v_dur": round(v_dur, 2), "v_br": v_br, "resolution": resolution},
        )
        return warn

    return None
