"""
Main window for Auto Video Editor.
Layout (3-panel horizontal):
  Left   — folder pickers + file pair table
  Middle — subtitle style controls + preview
  Right  — render settings + FFmpeg log + render controls
"""

import atexit
import json
import os
import random
import sys
import threading
import time
from pathlib import Path

# Ensure project root is on the path whether this file is run directly
# (python ui/main_window.py) or imported from main.py
_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QDialog, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QLineEdit, QFileDialog,
    QTableWidget, QTableWidgetItem, QHeaderView,
    QGroupBox, QComboBox, QSpinBox, QDoubleSpinBox, QAbstractSpinBox,
    QPlainTextEdit, QProgressBar, QSplitter, QCheckBox, QSlider,
    QSizePolicy, QMessageBox,
    QFrame, QGridLayout, QAbstractItemView, QTabWidget,
    QScrollArea, QLayout, QStackedWidget, QButtonGroup
)
from PyQt6.QtCore import Qt, QEvent, pyqtSignal, QRunnable, QThread, QThreadPool, QObject, QTimer
from PyQt6.QtGui import QColor, QImage, QKeySequence

from core.version import APP_VERSION
from core.video_processor import RenderConfig, SubtitleStyle, FilePair, build_pairs
from core.worker import RenderWorker
from core.subtitle_model import SubtitleStylePreset
from core.srt_service import SrtService
from core.style_preset_service import StylePresetService
from core.subtitle_model import SubtitleEntry
from ui.subtitle_preview_widget import SubtitleStyleEditor
from ui.video_layer_config import VideoLayerConfigWidget
from ui.video_layout_preview import VideoLayoutPreview
from ui.collapsible_section import CollapsibleSection
from ui.flow_layout import FlowWidget, StackedField
from ui.spinbox_behavior import install_spinbox_behavior
from utils import settings as cfg
from utils.gpu_detect import check_ffmpeg, check_ffprobe
from core.license_manager import LicenseManager, LicenseStatus, LicenseInfo
from license.license_window import LicenseWindow, LicenseInfoDialog
from core.security import is_debugger_present, scan_suspicious_processes
from core.updater import check_for_update, cleanup_post_update_artifacts
from ui.update_dialog import UpdateDialog


def _resolve_data_file(filename: str) -> Path:
    """Resolve portable-with-APPDATA-fallback path for writable user data files."""
    try:
        from core.app_paths import resolve_writable_data_file
        return Path(resolve_writable_data_file(filename))
    except Exception:
        try:
            from core.app_paths import is_frozen_build
            _frozen = is_frozen_build()
        except Exception:
            _frozen = bool(getattr(sys, "frozen", False))
        if _frozen:
            base = Path(sys.executable).parent
            try:
                import tempfile
                with tempfile.TemporaryFile(dir=base):
                    pass
                return base / filename
            except OSError:
                try:
                    from core.app_paths import app_data_dir
                    return app_data_dir() / filename
                except Exception:
                    return base / filename
        return Path(__file__).parent.parent / filename


EXPORT_PATH = _resolve_data_file("selections.json")
DEBUG_LOG_PATH = _resolve_data_file("debug_ui.log")

CODECS = [
    ("H.265 HEVC — GPU (NVENC)", "hevc_nvenc"),
    ("H.264 AVC  — GPU (NVENC)", "h264_nvenc"),
    ("H.265 HEVC — CPU (libx265)", "libx265"),
    ("H.264 AVC  — CPU (libx264)", "libx264"),
    ("AV1        — GPU (NVENC RTX 40/50)", "av1_nvenc"),
    ("H.265 HEVC — GPU (Intel QSV)", "hevc_qsv"),
    ("H.264 AVC  — GPU (Intel QSV)", "h264_qsv"),
    ("H.265 HEVC — GPU (AMD AMF)", "hevc_amf"),
    ("H.264 AVC  — GPU (AMD AMF)", "h264_amf"),
]

CODEC_TOOLTIPS = {
    "h264_nvenc": (
        "H.264 — Card rời NVIDIA (Khuyên dùng)\n"
        "• Tốc độ: Rất nhanh (dùng GPU NVIDIA).\n"
        "• Tương thích: 100% mọi nền tảng (YouTube, TikTok, Facebook, CapCut, Premiere, điện thoại).\n"
        "• Dung lượng: Vừa phải, ổn định nhất cho mọi nhu cầu."
    ),
    "hevc_nvenc": (
        "H.265 (HEVC) — Card rời NVIDIA\n"
        "• Tốc độ: Rất nhanh (dùng GPU NVIDIA).\n"
        "• Dung lượng: Nhẹ hơn H.264 khoảng 25–35% ở cùng độ nét.\n"
        "• Phù hợp: Đăng YouTube/TikTok hoặc lưu trữ video dài tiết kiệm ổ cứng."
    ),
    "av1_nvenc": (
        "AV1 — Card rời NVIDIA RTX 40/50 Series\n"
        "• Tốc độ: Cực nhanh (chỉ hỗ trợ trên RTX 40xx / 50xx).\n"
        "• Dung lượng: Nhẹ nhất (nhẹ hơn H.264 ~40%), rất nét khi đăng YouTube.\n"
        "• Lưu ý: Một số phần mềm dựng cũ hoặc máy đời cũ có thể chưa mở trực tiếp được AV1."
    ),
    "libx264": (
        "H.264 — Chạy bằng CPU (Tương thích mọi máy)\n"
        "• Tốc độ: Trung bình (dùng CPU, không cần card rời).\n"
        "• Tương thích: 100% mọi thiết bị và phần mềm.\n"
        "• Phù hợp: Máy không có card đồ họa rời hoặc khi dùng gói Free."
    ),
    "libx265": (
        "H.265 (HEVC) — Chạy bằng CPU\n"
        "• Tốc độ: Chậm hơn H.264 CPU nhưng file nhẹ hơn ~30%.\n"
        "• Phù hợp: Máy không có card rời muốn giảm dung lượng file xuất."
    ),
    "h264_qsv": (
        "H.264 — GPU tích hợp Intel (Quick Sync)\n"
        "• Tốc độ: Nhanh hơn CPU nhiều lần trên máy dùng chip Intel có iGPU.\n"
        "• Tương thích: 100% mọi nền tảng (YouTube, TikTok, điện thoại)."
    ),
    "hevc_qsv": (
        "H.265 (HEVC) — GPU tích hợp Intel (Quick Sync)\n"
        "• Tốc độ: Nhanh trên chip Intel có iGPU, file nhẹ hơn H.264 ~30%.\n"
        "• Phù hợp: Xuất video dài trên laptop/PC Intel không có card rời."
    ),
    "h264_amf": (
        "H.264 — Card đồ họa AMD Radeon (AMF)\n"
        "• Tốc độ: Rất nhanh trên máy dùng card AMD Radeon.\n"
        "• Tương thích: 100% mọi nền tảng (YouTube, TikTok, điện thoại)."
    ),
    "hevc_amf": (
        "H.265 (HEVC) — Card đồ họa AMD Radeon (AMF)\n"
        "• Tốc độ: Rất nhanh trên card AMD Radeon, file nhẹ hơn H.264 ~30%.\n"
        "• Phù hợp: Đăng YouTube/TikTok hoặc lưu trữ tiết kiệm dung lượng."
    ),
}

from ui.media_widgets import (
    FolderPicker,
    FrameExtractSignals,
    FrameExtractTask,
    PairTable,
    _extract_video_frame,
)

_AUDIO_ONLY_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".wma")

_OW_TEMP_WAV_PATHS: set[str] = set()


def _cleanup_ow_temp_wavs():
    for path in list(_OW_TEMP_WAV_PATHS):
        try:
            if path and os.path.exists(path):
                os.unlink(path)
        except OSError:
            pass
    _OW_TEMP_WAV_PATHS.clear()


atexit.register(_cleanup_ow_temp_wavs)


class _DepsCheckSignals(QObject):
    done = pyqtSignal(bool, bool)


class _DepsCheckTask(QRunnable):
    """Off-thread FFmpeg/FFprobe availability check (never blocks UI thread)."""

    def __init__(self):
        super().__init__()
        self.signals = _DepsCheckSignals()

    def run(self):
        try:
            has_ffmpeg = bool(check_ffmpeg())
            has_ffprobe = bool(check_ffprobe())
        except Exception:
            has_ffmpeg = False
            has_ffprobe = False
        try:
            self.signals.done.emit(has_ffmpeg, has_ffprobe)
        except RuntimeError:
            pass


class _OwPrepSignals(QObject):
    ready = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)


class _OwPrepTask(QRunnable):
    """Off-thread One-Word 60s preview alignment & WAV extraction."""

    def __init__(
        self,
        seq: int,
        audio_path: str,
        srt_path: str,
        max_words: int,
        audio_sync: bool,
        need_cues: bool,
        cues_key,
        need_wav: bool,
        wav_path: str,
        wav_key,
        cancel_event=None,
        mode: str = "one_word",
        group_max_words: int = 0,
    ):
        super().__init__()
        self.seq = seq
        self.audio_path = audio_path
        self.srt_path = srt_path
        self.max_words = max_words
        self.audio_sync = audio_sync
        self.need_cues = need_cues
        self.cues_key = cues_key
        self.need_wav = need_wav
        self.wav_path = wav_path
        self.wav_key = wav_key
        self.cancel_event = cancel_event
        self.mode = mode if mode in ("one_word", "highlight", "accumulate") else "one_word"
        self.group_max_words = max(0, int(group_max_words or 0))
        self.signals = _OwPrepSignals()

    def _is_cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def run(self):
        created_wav = ""
        try:
            from core.word_aligner import (
                align_entries_to_word_groups,
                align_entries_to_words,
                extract_preview_audio_wav,
            )

            if self._is_cancelled():
                return

            cues = None
            groups = None
            starts = None
            if self.need_cues:
                entries = SrtService.parse(self.srt_path)
                if self.mode in ("highlight", "accumulate"):
                    aligned_groups = align_entries_to_word_groups(
                        entries,
                        audio_path=self.audio_path,
                        max_words_per_group=self.group_max_words,
                        uppercase=False,  # format live mid-playback
                        strip_punct=False,
                        audio_sync=self.audio_sync,
                        max_duration_s=60.0,
                        cancel_check=self._is_cancelled,
                    )
                    if self._is_cancelled():
                        return
                    groups = [
                        (g.start_ms, g.end_ms, [(w.start_ms, w.end_ms, w.text) for w in g.words])
                        for g in aligned_groups
                    ]
                    starts = [g[0] for g in groups]
                else:
                    aligned = align_entries_to_words(
                        entries,
                        audio_path=self.audio_path,
                        max_words=self.max_words,
                        uppercase=False,  # format live so user can toggle ALL CAPS / punct mid-playback
                        strip_punct=False,
                        audio_sync=self.audio_sync,
                        max_duration_s=60.0,
                        cancel_check=self._is_cancelled,
                    )
                    if self._is_cancelled():
                        return
                    cues = [(e.start_ms(), e.end_ms(), e.text) for e in aligned]
                    starts = [c[0] for c in cues]

            out_wav = self.wav_path
            if self.need_wav:
                if self._is_cancelled():
                    return
                import tempfile
                fd, created_wav = tempfile.mkstemp(prefix=f"encomie_ow60_{self.seq}_", suffix=".wav")
                os.close(fd)
                _OW_TEMP_WAV_PATHS.add(created_wav)
                out_wav = created_wav
                if not extract_preview_audio_wav(self.audio_path, out_wav, duration_s=60.0):
                    raise RuntimeError("FFmpeg không thể trích xuất 60 giây âm thanh xem trước.")
                if self._is_cancelled():
                    try:
                        if os.path.exists(created_wav):
                            os.unlink(created_wav)
                    except OSError:
                        pass
                    _OW_TEMP_WAV_PATHS.discard(created_wav)
                    return

            try:
                self.signals.ready.emit(
                    self.seq,
                    {
                        "mode": self.mode,
                        "cues": cues,
                        "groups": groups,
                        "starts": starts,
                        "cues_key": self.cues_key if self.need_cues else None,
                        "wav_path": out_wav,
                        "wav_key": self.wav_key if self.need_wav else None,
                        "created_wav": created_wav,
                    },
                )
            except RuntimeError:
                if created_wav:
                    try:
                        if os.path.exists(created_wav):
                            os.unlink(created_wav)
                    except OSError:
                        pass
                    _OW_TEMP_WAV_PATHS.discard(created_wav)
        except Exception as exc:
            if created_wav:
                try:
                    if os.path.exists(created_wav):
                        os.unlink(created_wav)
                except OSError:
                    pass
                _OW_TEMP_WAV_PATHS.discard(created_wav)
            if not self._is_cancelled():
                try:
                    self.signals.failed.emit(self.seq, str(exc))
                except RuntimeError:
                    pass


class _BgProbeSignals(QObject):
    suspicious_proc = pyqtSignal(str)
    debugger = pyqtSignal()


class _BgProbeTask(QRunnable):
    """Off-thread anti-tamper scan (kept off the UI thread)."""

    def __init__(self, want_scan: bool = True, shutdown_event: threading.Event | None = None):
        super().__init__()
        self.want_scan = want_scan
        self._shutdown_event = shutdown_event
        self.signals = _BgProbeSignals()

    def run(self):
        if not self.want_scan:
            return
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            return
        try:
            if is_debugger_present():
                if self._shutdown_event is None or not self._shutdown_event.is_set():
                    self.signals.debugger.emit()
                return
            proc = scan_suspicious_processes()
            if proc and (self._shutdown_event is None or not self._shutdown_event.is_set()):
                self.signals.suspicious_proc.emit(proc)
        except Exception:
            pass


class _SystemStatusSignals(QObject):
    result = pyqtSignal(bool, object, str)  # (changed, dict | None, new_etag)


class _SystemStatusTask(QRunnable):
    """Off-thread conditional GET /api/system/status (ETag 304) for Edge maintenance banner."""

    def __init__(
        self,
        manager: LicenseManager,
        etag: str = "",
        shutdown_event: threading.Event | None = None,
    ):
        super().__init__()
        self.manager = manager
        self._etag = etag
        self._shutdown_event = shutdown_event
        self.signals = _SystemStatusSignals()

    def run(self):
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            return
        changed, maint, new_etag = False, None, self._etag
        try:
            changed, maint, new_etag = self.manager.fetch_system_status_etag(
                etag=self._etag, timeout=4.0
            )
        except Exception:
            changed, maint, new_etag = False, None, self._etag
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            return
        try:
            self.signals.result.emit(changed, maint, new_etag)
        except RuntimeError:
            pass


class _LicenseCheckSignals(QObject):
    result = pyqtSignal(object, int)  # (LicenseInfo, license_epoch)


class _LicenseCheckTask(QRunnable):
    """Off-thread licence verification (never blocks the UI thread)."""

    def __init__(
        self,
        manager: LicenseManager | None = None,
        force_refresh: bool = False,
        epoch: int = 0,
        shutdown_event: threading.Event | None = None,
    ):
        super().__init__()
        self.manager = manager
        self.force_refresh = force_refresh
        self.epoch = epoch
        self._shutdown_event = shutdown_event
        self.signals = _LicenseCheckSignals()

    def run(self):
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            return
        info = None
        try:
            mgr = self.manager if self.manager is not None else LicenseManager()
            info = mgr.check_license(force_refresh=self.force_refresh)
        except Exception as exc:
            info = LicenseInfo(
                status=LicenseStatus.SERVER_ERROR,
                raw_data={"error": {"message": str(exc)}},
            )
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            return
        try:
            self.signals.result.emit(info, self.epoch)
        except RuntimeError:
            pass


_ACTIVE_UPDATE_CHECK_THREADS: set[QThread] = set()


class _UpdateCheckThread(QThread):
    """Background worker that checks for EncoMie updates off the GUI thread."""

    result_ready = pyqtSignal(object, bool)  # (UpdateCheckResult, manual)

    def __init__(
        self,
        current_version: str,
        *,
        manual: bool = False,
        shutdown_event: threading.Event | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._current_version = current_version
        self._manual = manual
        self._shutdown_event = shutdown_event

    def run(self):
        result = check_for_update(self._current_version)
        if self._shutdown_event is not None and self._shutdown_event.is_set():
            return
        try:
            self.result_ready.emit(result, self._manual)
        except RuntimeError:
            pass


class MainWindow(QMainWindow):
    _codecs_detected_sig = pyqtSignal(object)

    def __init__(self, updated_from: str = "", update_failed: bool = False):
        super().__init__()
        self._supported_codecs: set[str] | None = None
        self._codecs_detected_sig.connect(self._on_codecs_detected)
        self._updated_from: str = (updated_from or "").strip()
        self._update_failed: bool = bool(update_failed)
        self.setWindowTitle("EncoMie")
        
        # Thiết lập Icon cho cửa sổ ứng dụng
        from core.app_paths import get_app_icon
        app_icon = get_app_icon()
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)

        self.setMinimumSize(1100, 650)
        self.resize(1280, 760)

        self._settings = cfg.load()
        self._pairs: list[FilePair] = []
        self._worker: RenderWorker | None = None
        self._presets: list[SubtitleStylePreset] = []
        self._active_preset: SubtitleStylePreset | None = None
        self._timing_undo: dict[str, list[SubtitleEntry]] = {}  # path → original entries
        self._loading_state: bool = False
        self.logo_layers: list[VideoLayerConfigWidget] = []
        self.frame_pool = QThreadPool()
        self.frame_pool.setMaxThreadCount(2)
        self.running_extractions = set()

        # Dedicated pool for lightweight background probes (anti-tamper,
        # licence heartbeat) so none of them ever run on the UI thread.
        self._bg_pool = QThreadPool()
        self._bg_pool.setMaxThreadCount(2)

        # Debounce settings saving to avoid disk write stuttering during drags/edits
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._save_settings)

        self._closing: bool = False
        self._shutdown_event = threading.Event()
        self._license_info: LicenseInfo | None = None
        self._license_epoch: int = 0
        self._render_auth_pending: bool = False
        self._license_info_pending: bool = False
        self._license_dialog_open: bool = False
        self._mandatory_license_pending: bool = False
        self._update_check_thread: _UpdateCheckThread | None = None
        self._pending_update_manifest = None
        self._update_dialog_open: bool = False
        self._auto_check_updates: bool = bool(self._settings.get("auto_check_updates", True))
        self._ui_theme: str = (
            "light"
            if str(self._settings.get("ui_theme", "dark")).strip().lower() == "light"
            else "dark"
        )
        try:
            self._update_last_check_ts: float = float(self._settings.get("update_last_check_ts", 0) or 0)
        except (TypeError, ValueError):
            self._update_last_check_ts = 0.0
        self._update_skipped_version: str = str(self._settings.get("update_skipped_version", "") or "")
        self.license_manager = LicenseManager()

        # Background timer drives the periodic anti-tamper scan off the UI thread.
        self._bg_probe_timer = QTimer(self)
        self._bg_probe_timer.setInterval(5000)
        self._bg_probe_timer.timeout.connect(lambda: self._kick_bg_probe(scan=True))
        self._bg_probe_timer.start()

        # Background periodic licence heartbeat (network round-trip), ~12 min.
        # This only needs to catch a mid-session revocation/expiry reasonably
        # promptly; the signed token's own exp + offline grace cover everything
        # between beats. A short interval (it was 2 min) multiplied by every
        # running instance was burning the server's KV write budget.
        # Randomized +/-90s so several EncoMie instances on one machine don't
        # stay phase-locked; check_license() also coalesces near-simultaneous
        # beats across instances (see LicenseManager.HEARTBEAT_COALESCE_MS).
        self._license_timer = QTimer(self)
        self._license_timer.setInterval(12 * 60 * 1000 + random.randint(-90000, 90000))
        self._license_timer.timeout.connect(self._kick_license_check)
        self._license_timer.start()

        # Adaptive Edge Maintenance poller (ETag 304, 0 D1 reads):
        # 60s when window is active/visible, 180s when minimized/inactive, plus immediate check on WindowActivate (>=15s debounce).
        self._maint_etag: str = ""
        self._maint_last_updated_at: int = -1
        self._maint_last_mode: str = "off"
        self._maint_last_check_ts: float = 0.0
        self._maint_check_inflight: bool = False
        self._hard_maintenance_active: bool = False
        self._hard_maintenance_msg: str = ""
        self._maint_timer = QTimer(self)
        self._maint_timer.setInterval(60_000)
        self._maint_timer.timeout.connect(self._check_system_status)
        self._maint_timer.start()

        self._build_ui()
        install_spinbox_behavior(self)
        self._create_menu_bar()
        self._apply_theme(self._ui_theme, save=False)
        # Fail closed on Pro UI features until async startup license check resolves
        self._apply_entitlements_to_ui(None)
        self._apply_saved_settings()
        self._log_debug("MainWindow initialized")
        # Defer everything that shells out so the window paints immediately.
        QTimer.singleShot(0, self._check_deps)
        QTimer.singleShot(500, self._check_license_on_startup)
        QTimer.singleShot(1500, self._check_system_status)
        if self._updated_from:
            QTimer.singleShot(800, self._handle_post_update_success)
        elif self._update_failed:
            QTimer.singleShot(800, self._handle_post_update_failed)
        QTimer.singleShot(5000, self._maybe_auto_check_updates)

    # ---- Background probes (never block the UI thread) ----

    def _kick_bg_probe(self, scan: bool = True):
        if not scan:
            return
        task = _BgProbeTask(want_scan=scan, shutdown_event=self._shutdown_event)
        task.signals.debugger.connect(self._on_security_violation_debugger)
        task.signals.suspicious_proc.connect(self._on_security_violation_proc)
        self._bg_pool.start(task)

    def _check_system_status(self):
        if getattr(self, "_closing", False) or getattr(self, "_maint_check_inflight", False):
            return
        self._maint_check_inflight = True
        self._maint_last_check_ts = time.monotonic()
        task = _SystemStatusTask(
            self.license_manager,
            etag=getattr(self, "_maint_etag", ""),
            shutdown_event=self._shutdown_event,
        )
        task.signals.result.connect(self._on_system_maintenance_status)
        self._bg_pool.start(task)

    def _sync_render_btn_maintenance_lock(self):
        btn = getattr(self, "btn_render", None)
        if btn is None:
            return
        is_busy = bool(getattr(self, "_render_auth_pending", False)) or (
            self._worker is not None and self._worker.isRunning()
        )
        if getattr(self, "_hard_maintenance_active", False):
            btn.setEnabled(False)
            btn.setToolTip("Hệ thống đang bảo trì (HARD) — tạm khóa xuất video mới")
        else:
            btn.setToolTip("Bắt đầu xuất video")
            if not is_busy:
                btn.setEnabled(True)

    def _apply_maint_banner_style(self):
        banner = getattr(self, "_maint_banner", None)
        if banner is None:
            return
        mode = getattr(self, "_maint_last_mode", "off")
        is_light = getattr(self, "_ui_theme", "dark") == "light"
        if mode == "hard":
            if is_light:
                bg, border, fg, hover = "#fef2f2", "#ef4444", "#991b1b", "#7f1d1d"
            else:
                bg, border, fg, hover = "#3b1419", "#ef4444", "#fecaca", "#ffffff"
        else:
            if is_light:
                bg, border, fg, hover = "#fffbeb", "#f59e0b", "#92400e", "#78350f"
            else:
                bg, border, fg, hover = "#33250b", "#f59e0b", "#fde68a", "#ffffff"
        banner.setStyleSheet(
            f"QFrame#maintBanner {{ background: {bg}; border-bottom: 1px solid {border}; }}"
            f"QLabel {{ color: {fg}; font-size: 12px; font-weight: 600; background: transparent; }}"
            f"QPushButton {{ color: {fg}; background: transparent; border: none; font-weight: 700; padding: 2px 6px; }}"
            f"QPushButton:hover {{ color: {hover}; }}"
        )

    def _on_system_maintenance_status(self, changed: bool, maint, new_etag: str):
        self._maint_check_inflight = False
        if getattr(self, "_closing", False) or not changed:
            return
        if new_etag:
            self._maint_etag = new_etag
        banner = getattr(self, "_maint_banner", None)
        lbl = getattr(self, "_maint_lbl", None)
        if banner is None or lbl is None:
            return
        if not isinstance(maint, dict) or not maint.get("enabled"):
            self._maint_last_mode = "off"
            self._maint_last_updated_at = 0
            self._hard_maintenance_active = False
            self._hard_maintenance_msg = ""
            banner.setVisible(False)
            self._sync_render_btn_maintenance_lock()
            return
        mode = str(maint.get("mode") or "notice").lower()
        updated_at = int(maint.get("updated_at") or 0) if isinstance(maint.get("updated_at"), (int, float)) else 0
        msg = " ".join(str(maint.get("message") or "").split())[:240] or (
            "Hệ thống EncoMie đang bảo trì định kỳ. Các máy đã kích hoạt Pro vẫn sử dụng bình thường."
        )
        eta = " ".join(str(maint.get("eta") or "").split())[:64]
        prefix = "⚠️ Bảo trì hệ thống (HARD):" if mode == "hard" else (
            "🛠️ Bảo trì kích hoạt (SOFT):" if mode == "soft" else "📢 Thông báo hệ thống:"
        )
        text = f"{prefix} {msg}"
        if eta:
            text += f"  •  Dự kiến xong: {eta}"
        lbl.setText(text)
        if mode == "hard":
            self._hard_maintenance_active = True
            self._hard_maintenance_msg = f"{msg} (Dự kiến xong: {eta})" if eta else msg
            # Graceful drain: finish in-progress video cleanly, stop remaining queued videos
            if self._worker is not None and self._worker.isRunning() and hasattr(self._worker, "drain_for_maintenance"):
                self._worker.drain_for_maintenance(self._hard_maintenance_msg)
        else:
            self._hard_maintenance_active = False
            self._hard_maintenance_msg = ""

        # Re-show banner whenever server pushes a new revision/mode even if user dismissed an older one
        should_show = updated_at != self._maint_last_updated_at or mode != self._maint_last_mode or mode == "hard"
        self._maint_last_updated_at = updated_at
        self._maint_last_mode = mode
        self._apply_maint_banner_style()
        if should_show:
            banner.setVisible(True)
        self._sync_render_btn_maintenance_lock()

    def changeEvent(self, event):
        super().changeEvent(event)
        try:
            etype = event.type()
            if etype in (QEvent.Type.WindowStateChange, QEvent.Type.ActivationChange):
                timer = getattr(self, "_maint_timer", None)
                if timer is not None:
                    is_bg = self.isMinimized() or not self.isActiveWindow()
                    target_ms = 180_000 if is_bg else 60_000
                    if timer.interval() != target_ms:
                        timer.setInterval(target_ms)
                if etype == QEvent.Type.ActivationChange and self.isActiveWindow() and not self.isMinimized():
                    if (time.monotonic() - getattr(self, "_maint_last_check_ts", 0.0)) >= 15.0:
                        self._check_system_status()
        except Exception:
            pass

    def _kick_license_check(self):
        if getattr(self, "_closing", False):
            return
        task = _LicenseCheckTask(
            self.license_manager,
            force_refresh=False,
            epoch=self._license_epoch,
            shutdown_event=self._shutdown_event,
        )
        task.signals.result.connect(self._on_periodic_license_result)
        self._bg_pool.start(task)

    def _on_security_violation_debugger(self):
        self._bg_probe_timer.stop()
        QMessageBox.critical(
            self, "Cảnh Báo Bảo Mật",
            "Phát hiện công cụ Debugger đính kèm vào tiến trình ứng dụng.\nỨng dụng sẽ ngắt ngay lập tức!")
        sys.exit(0)

    def _on_security_violation_proc(self, proc: str):
        self._bg_probe_timer.stop()
        QMessageBox.critical(
            self, "Cảnh Báo Bảo Mật",
            f"Phát hiện công cụ can thiệp '{proc}' đang hoạt động trên hệ thống.\nỨng dụng sẽ ngắt ngay lập tức!")
        sys.exit(0)

    def _handle_security_violation_info(self, info: LicenseInfo):
        for timer_attr in ("_bg_probe_timer", "_license_timer"):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                timer.stop()
        if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
            self._stop_one_word_preview()
        if self._worker and self._worker.isRunning():
            self._worker.abort()
        raw = info.raw_data if isinstance(getattr(info, "raw_data", None), dict) else {}
        err_obj = raw.get("error") if isinstance(raw.get("error"), dict) else {}
        err_msg = err_obj.get(
            "message",
            "Cảnh báo bảo mật: Phát hiện công cụ can thiệp hoặc gian lận hệ thống.",
        )
        QMessageBox.critical(
            self,
            "Cảnh Báo Bảo Mật (Security Alert)",
            f"Ứng dụng từ chối hoạt động:\n{err_msg}",
        )
        sys.exit(0)

    def _on_periodic_license_result(self, info, epoch: int | None = None):
        if getattr(self, "_closing", False) or info is None:
            return
        if epoch is not None and epoch != getattr(self, "_license_epoch", 0):
            return
        if info.status == LicenseStatus.SERVER_ERROR:
            self._log_debug("Periodic license check encountered SERVER_ERROR; keeping current offline state.")
            return
        self._license_info = info
        self._apply_entitlements_to_ui(info)
        if hasattr(self, "_update_license_badge"):
            self._update_license_badge(info)
        if info.status == LicenseStatus.SECURITY_VIOLATION:
            self._handle_security_violation_info(info)
            return
        if info.status in (
            LicenseStatus.EXPIRED,
            LicenseStatus.REVOKED,
            LicenseStatus.INVALID,
            LicenseStatus.NOT_FOUND,
        ):
            if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
                self._stop_one_word_preview()
            if self._worker and self._worker.isRunning():
                self._worker.abort()
            if getattr(self, "_license_dialog_open", False):
                self._mandatory_license_pending = True
            else:
                if info.status == LicenseStatus.REVOKED:
                    warn_msg = "Bản quyền ứng dụng EncoMie của bạn đã bị thu hồi.\nVui lòng kích hoạt key mới để tiếp tục sử dụng."
                elif info.status == LicenseStatus.EXPIRED:
                    warn_msg = "Thời hạn bản quyền ứng dụng EncoMie của bạn đã kết thúc.\nVui lòng kích hoạt key mới để tiếp tục sử dụng."
                else:
                    warn_msg = "Bản quyền ứng dụng EncoMie không còn hợp lệ.\nVui lòng kích hoạt lại key để tiếp tục sử dụng."
                QMessageBox.warning(self, "Bản Quyền Hết Hạn / Không Hợp Lệ", warn_msg)
                self._show_license_window(mandatory=True)

    def _guard_license_active(self) -> bool:
        """Synchronous pre-action security guard (kept as fallback for direct callers/tests)."""
        info = self.license_manager.check_license(force_refresh=True)
        self._license_info = info
        self._apply_entitlements_to_ui(info)
        if hasattr(self, "_update_license_badge"):
            self._update_license_badge(info)
        if info.status == LicenseStatus.SECURITY_VIOLATION:
            self._handle_security_violation_info(info)
            return False
        if not info.is_valid:
            QMessageBox.warning(
                self,
                "Bản Quyền Hết Hạn / Không Hợp Lệ",
                "Không thể thực hiện tác vụ: Bản quyền ứng dụng đã hết hạn hoặc bị thu hồi.\nVui lòng gia hạn key mới."
            )
            self._show_license_window(mandatory=True)
            return False
        return True

    def _check_license_on_startup(self):
        if getattr(self, "_closing", False):
            return
        task = _LicenseCheckTask(
            self.license_manager,
            force_refresh=False,
            epoch=self._license_epoch,
            shutdown_event=self._shutdown_event,
        )
        task.signals.result.connect(self._on_startup_license_result)
        self._bg_pool.start(task)

    def _on_startup_license_result(self, info, epoch: int | None = None):
        if getattr(self, "_closing", False) or info is None:
            return
        if epoch is not None and epoch != getattr(self, "_license_epoch", 0):
            return
        if info.status == LicenseStatus.SERVER_ERROR:
            self._log_debug("Startup license check encountered SERVER_ERROR.")
            if self._license_info is None:
                self._apply_entitlements_to_ui(None)
            return
        self._license_info = info
        self._apply_entitlements_to_ui(info)
        if hasattr(self, "_update_license_badge"):
            self._update_license_badge(info)
        if info.status == LicenseStatus.SECURITY_VIOLATION:
            self._handle_security_violation_info(info)
        elif info.status == LicenseStatus.NOT_FOUND:
            self._show_license_window(mandatory=True)
        elif info.status in (LicenseStatus.EXPIRED, LicenseStatus.REVOKED, LicenseStatus.INVALID):
            QMessageBox.warning(
                self,
                "Bản Quyền Hết Hạn / Không Hợp Lệ",
                "Bản quyền ứng dụng EncoMie của bạn đã hết hạn hoặc không hợp lệ.\nVui lòng kích hoạt key mới."
            )
            self._show_license_window(mandatory=True)

    def _create_menu_bar(self):
        from ui.theme import build_menubar_qss
        menubar = self.menuBar()
        self.setMenuBar(menubar)
        menubar.setVisible(True)
        menubar.setStyleSheet(build_menubar_qss())

        # 1. File Menu
        file_menu = menubar.addMenu("File")
        
        open_act = file_menu.addAction("Mở Dự Án...")
        open_act.setShortcut(QKeySequence("Ctrl+O"))
        open_act.triggered.connect(self._load_project_file)

        save_act = file_menu.addAction("Lưu Dự Án")
        save_act.setShortcut(QKeySequence("Ctrl+S"))
        save_act.triggered.connect(self._save_project_file)

        file_menu.addSeparator()

        scan_act = file_menu.addAction("Quét Lại Video & SRT")
        scan_act.setShortcut(QKeySequence("F5"))
        scan_act.triggered.connect(self._scan_pairs)

        file_menu.addSeparator()

        exit_act = file_menu.addAction("Thoát")
        exit_act.setShortcut(QKeySequence("Alt+F4"))
        exit_act.triggered.connect(self.close)

        # 2. View Menu
        view_menu = menubar.addMenu("View")
        mode_sub_act = view_menu.addAction("Subtitle")
        mode_sub_act.setShortcut(QKeySequence("Ctrl+1"))
        mode_sub_act.triggered.connect(self._on_mode_sub_clicked)

        mode_vid_act = view_menu.addAction("Scale video")
        mode_vid_act.setShortcut(QKeySequence("Ctrl+2"))
        mode_vid_act.triggered.connect(self._on_mode_video_clicked)

        from ui.icons import get_icon

        view_menu.addSeparator()
        self._act_toggle_theme = view_menu.addAction(
            get_icon("sun", size=14), "Chuyển Giao Diện Sáng / Tối"
        )
        self._act_toggle_theme.setShortcut(QKeySequence("Ctrl+Shift+T"))
        self._act_toggle_theme.triggered.connect(self._toggle_ui_theme)

        view_menu.addSeparator()
        clear_log_act = view_menu.addAction("Xóa Nhật Ký Render")
        clear_log_act.setShortcut(QKeySequence("Ctrl+L"))
        clear_log_act.triggered.connect(self.log_text.clear)

        # 3. Run Menu
        run_menu = menubar.addMenu("Run")
        start_run_act = run_menu.addAction(get_icon("play", size=14), "Bắt Đầu Render")
        start_run_act.setShortcut(QKeySequence("Ctrl+R"))
        start_run_act.triggered.connect(self._start_render)

        pause_run_act = run_menu.addAction(get_icon("pause", size=14), "Tạm Dừng Render")
        pause_run_act.setShortcut(QKeySequence("Ctrl+P"))
        pause_run_act.triggered.connect(self._toggle_pause_render)

        stop_run_act = run_menu.addAction(get_icon("stop", size=14), "Dừng Render")
        stop_run_act.setShortcut(QKeySequence("Ctrl+Shift+R"))
        stop_run_act.triggered.connect(self._stop_render)

        # 4. Help Menu
        help_menu = menubar.addMenu("Help")
        info_act = help_menu.addAction(get_icon("key", size=14), "Thông Tin License...")
        info_act.setShortcut(QKeySequence("Ctrl+I"))
        info_act.triggered.connect(self._show_license_info)

        act_act = help_menu.addAction(get_icon("key", color="#e5993e", size=14), "Kích Hoạt Key License...")
        act_act.setShortcut(QKeySequence("Ctrl+K"))
        act_act.triggered.connect(lambda: self._show_license_window(mandatory=False))

        help_menu.addSeparator()
        check_upd_act = help_menu.addAction(get_icon("refresh", size=14), "Kiểm Tra Cập Nhật...")
        check_upd_act.triggered.connect(lambda: self._check_for_updates(manual=True))
        check_ff_act = help_menu.addAction(get_icon("info", size=14), "Kiểm Tra Phần Cứng...")
        check_ff_act.triggered.connect(self._check_ffmpeg_manual)

        about_act = help_menu.addAction(get_icon("info", size=14), "Giới Thiệu EncoMie Pro...")
        about_act.setShortcut(QKeySequence("F1"))
        about_act.triggered.connect(self._show_about_dialog)

        # Subtle clickable update badge in menubar right corner (hidden until an update is found)
        from ui.theme import C_ACCENT, C_ACCENT_DIM, C_ACCENT_HOVER
        self._btn_update_badge = QPushButton("")
        self._btn_update_badge.setObjectName("UpdateBadgeBtn")
        self._btn_update_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_update_badge.setToolTip("Nhấn để xem chi tiết và cập nhật EncoMie")
        self._btn_update_badge.setStyleSheet(
            f"QPushButton#UpdateBadgeBtn {{"
            f"  background-color: {C_ACCENT_DIM};"
            f"  color: {C_ACCENT};"
            f"  border: 1px solid rgba(229, 153, 62, 0.45);"
            f"  border-radius: 4px;"
            f"  padding: 2px 10px;"
            f"  margin: 2px 6px;"
            f"  font-size: 11px;"
            f"  font-weight: 600;"
            f"}}"
            f"QPushButton#UpdateBadgeBtn:hover {{"
            f"  background-color: rgba(229, 153, 62, 0.25);"
            f"  border-color: {C_ACCENT_HOVER};"
            f"  color: {C_ACCENT_HOVER};"
            f"}}"
        )
        self._btn_update_badge.clicked.connect(lambda: self._open_update_dialog())
        self._btn_update_badge.setVisible(False)

        # Compact Dark / Light theme toggle pill in menubar top-right corner
        self._btn_theme_toggle = QPushButton(" Sáng")
        self._btn_theme_toggle.setObjectName("ThemeToggleBtn")
        self._btn_theme_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_theme_toggle.setToolTip("Chuyển giao diện Sáng / Tối (Ctrl+Shift+T)")
        self._btn_theme_toggle.setIcon(get_icon("sun", size=13))
        self._btn_theme_toggle.setStyleSheet(
            "QPushButton#ThemeToggleBtn {"
            "  background-color: #212328;"
            "  color: #eceef2;"
            "  border: 1px solid #31343d;"
            "  border-radius: 4px;"
            "  padding: 2px 9px;"
            "  margin: 2px 6px 2px 2px;"
            "  font-size: 11px;"
            "  font-weight: 600;"
            "}"
            "QPushButton#ThemeToggleBtn:hover {"
            "  background-color: #2a2d34;"
            "  border-color: #e5993e;"
            "}"
        )
        self._btn_theme_toggle.clicked.connect(self._toggle_ui_theme)

        corner_box = QWidget(menubar)
        corner_box.setStyleSheet("background: transparent; border: none;")
        corner_lay = QHBoxLayout(corner_box)
        corner_lay.setContentsMargins(0, 0, 2, 0)
        corner_lay.setSpacing(4)
        corner_lay.addWidget(self._btn_update_badge)
        corner_lay.addWidget(self._btn_theme_toggle)
        menubar.setCornerWidget(corner_box, Qt.Corner.TopRightCorner)

    # ---- Auto-update lifecycle ----

    def _is_render_busy(self) -> bool:
        if getattr(self, "_render_auth_pending", False):
            return True
        if getattr(self, "_is_rendering", False):
            return True
        if self._worker is not None and self._worker.isRunning():
            return True
        render_workers = getattr(self, "_render_workers", None)
        if render_workers:
            for w in render_workers:
                if w is not None and hasattr(w, "isRunning") and w.isRunning():
                    return True
        return False

    def _handle_post_update_success(self):
        if getattr(self, "_closing", False):
            return
        threading.Thread(
            target=cleanup_post_update_artifacts,
            name="encomie-post-update-cleanup",
            daemon=True,
        ).start()
        msg = f"Đã cập nhật thành công lên EncoMie v{APP_VERSION}"
        self._log(f"✅ {msg}")
        if self.statusBar() is not None:
            self.statusBar().showMessage(msg, 10000)

    def _handle_post_update_failed(self):
        if getattr(self, "_closing", False):
            return
        QMessageBox.warning(
            self,
            "Cập nhật không thành công",
            f"Quá trình cập nhật không thể hoàn tất và hệ thống đã khôi phục an toàn "
            f"về phiên bản EncoMie v{APP_VERSION}.",
        )

    def _maybe_auto_check_updates(self):
        if getattr(self, "_closing", False):
            return
        if not self._auto_check_updates:
            return
        if time.time() - self._update_last_check_ts < 6 * 3600:
            return
        self._check_for_updates(manual=False)

    def _check_for_updates(self, manual: bool = False):
        if getattr(self, "_closing", False):
            return
        if self._update_check_thread is not None and self._update_check_thread.isRunning():
            if manual and self.statusBar() is not None:
                self.statusBar().showMessage("Đang kiểm tra cập nhật...", 3000)
            return
        if manual and self.statusBar() is not None:
            self.statusBar().showMessage("Đang kiểm tra cập nhật...", 5000)

        thread = _UpdateCheckThread(
            APP_VERSION,
            manual=manual,
            shutdown_event=self._shutdown_event,
            parent=None,
        )
        _ACTIVE_UPDATE_CHECK_THREADS.add(thread)
        thread.finished.connect(lambda t=thread: _ACTIVE_UPDATE_CHECK_THREADS.discard(t))
        thread.result_ready.connect(self._on_update_check_finished)
        thread.finished.connect(self._on_update_check_thread_done)
        self._update_check_thread = thread
        thread.start()

    def _on_update_check_thread_done(self):
        if self._update_check_thread is not None:
            self._update_check_thread.deleteLater()
            self._update_check_thread = None

    def _maybe_prompt_ffmpeg_upgrade(self, manifest, *, manual: bool = False) -> None:
        from core.ffmpeg_manager import inspect_ffmpeg_health
        from core.updater import parse_semver
        from ui.ffmpeg_update_dialog import FFmpegUpdateDialog

        ff_pkg = getattr(manifest, "ffmpeg_package", None) if manifest is not None else None
        # Anti-replay: never accept ffmpeg_package from a manifest older than current APP_VERSION
        if ff_pkg is not None and parse_semver(manifest.version) < parse_semver(APP_VERSION):
            ff_pkg = None
        if ff_pkg is None:
            if manual:
                QMessageBox.information(
                    self,
                    "Kiểm Tra Cập Nhật",
                    f"Bạn đang sử dụng phiên bản mới nhất (EncoMie v{APP_VERSION}).",
                )
            return

        health = inspect_ffmpeg_health(manifest_ffmpeg=ff_pkg)
        if health.status in ("missing", "upgrade_gpu") or (manual and health.needs_action):
            dlg = FFmpegUpdateDialog(
                health,
                ff_pkg,
                manifest_token=getattr(manifest, "raw_token", ""),
                is_render_active=self._is_render_busy,
                parent=self,
            )
            dlg.installed_successfully.connect(self._start_hardware_codec_scan)
            dlg.exec()
        elif manual:
            QMessageBox.information(
                self,
                "Kiểm Tra Cập Nhật",
                f"Bạn đang sử dụng phiên bản mới nhất (EncoMie v{APP_VERSION}) và {health.reason_vi}",
            )

    def _check_ffmpeg_manual(self) -> None:
        from core.ffmpeg_manager import inspect_ffmpeg_health
        from core.updater import parse_semver
        from ui.ffmpeg_update_dialog import FFmpegUpdateDialog

        manifest = getattr(self, "_pending_update_manifest", None)
        ff_pkg = getattr(manifest, "ffmpeg_package", None) if manifest is not None else None
        if ff_pkg is not None and parse_semver(manifest.version) < parse_semver(APP_VERSION):
            ff_pkg = None
        health = inspect_ffmpeg_health(manifest_ffmpeg=ff_pkg)
        dlg = FFmpegUpdateDialog(
            health,
            ff_pkg,
            manifest_token=getattr(manifest, "raw_token", "") if ff_pkg is not None else "",
            is_render_active=self._is_render_busy,
            parent=self,
        )
        dlg.installed_successfully.connect(self._start_hardware_codec_scan)
        dlg.exec()

    def _on_update_check_finished(self, result, manual: bool):
        if getattr(self, "_closing", False):
            return

        self._update_last_check_ts = int(time.time())
        self._save_timer.start(300)

        status = getattr(result, "status", "error")
        manifest = getattr(result, "manifest", None)

        if status == "update_available" and manifest is not None:
            self._pending_update_manifest = manifest
            if hasattr(self, "_btn_update_badge"):
                self._btn_update_badge.setText(f"Cập nhật v{manifest.version}")
                self._btn_update_badge.adjustSize()
                self._btn_update_badge.setVisible(True)
            if manual or manifest.mandatory or manifest.version != self._update_skipped_version:
                self._open_update_dialog(manifest)
            return

        if status == "up_to_date":
            self._pending_update_manifest = manifest
            if hasattr(self, "_btn_update_badge"):
                self._btn_update_badge.setVisible(False)
            ff_pkg = getattr(manifest, "ffmpeg_package", None) if manifest is not None else None
            if ff_pkg is not None:
                self._maybe_prompt_ffmpeg_upgrade(manifest, manual=manual)
            elif manual:
                QMessageBox.information(
                    self,
                    "Kiểm Tra Cập Nhật",
                    f"Bạn đang sử dụng phiên bản mới nhất (EncoMie v{APP_VERSION}).",
                )
            return

        if status == "not_configured":
            if manual:
                QMessageBox.information(
                    self,
                    "Kiểm Tra Cập Nhật",
                    "Tính năng tự động cập nhật chưa được cấu hình khóa xác thực trên bản dựng này.",
                )
            return

        if manual:
            err = getattr(result, "error_message", "") or "Lỗi không xác định"
            QMessageBox.warning(
                self,
                "Không Thể Kiểm Tra Cập Nhật",
                f"Không thể kiểm tra bản cập nhật mới.\nChi tiết: {err}",
            )

    def _open_update_dialog(self, manifest=None):
        target = manifest if manifest is not None else self._pending_update_manifest
        if target is None or getattr(self, "_closing", False) or self._update_dialog_open:
            return
        self._update_dialog_open = True
        try:
            dlg = UpdateDialog(
                target,
                current_version=APP_VERSION,
                is_render_busy_cb=self._is_render_busy,
                parent=self,
            )
            dlg.exec()
        finally:
            self._update_dialog_open = False

        if dlg.skipped_version:
            self._update_skipped_version = dlg.skipped_version
            self._save_settings()

        if dlg.update_launched:
            self._save_settings()
            self.close()
            QTimer.singleShot(0, QApplication.quit)
            return

        if target.mandatory and not getattr(self, "_closing", False):
            # Do not suppress future mandatory checks for 6 hours
            self._update_last_check_ts = 0
            self._save_settings()
            self.close()
            QTimer.singleShot(0, QApplication.quit)

    def _show_about_dialog(self):
        QMessageBox.about(
            self,
            "Giới Thiệu EncoMie Pro",
            "<b>EncoMie Pro</b><br>"
            f"Phiên bản: <b>v{APP_VERSION} Pro</b><br>"
            "Author: Giáp Thịnh <br>"
            "Contact: <br>"

        )

    def _show_license_window(self, mandatory=False):
        if not mandatory and getattr(self, "_render_auth_pending", False):
            return
        if getattr(self, "_license_dialog_open", False):
            if mandatory:
                self._mandatory_license_pending = True
            return
        self._license_dialog_open = True
        if mandatory:
            self.setDisabled(True)

        prev_info = getattr(self, "_license_info", None)
        prev_key = getattr(prev_info, "key", "") if prev_info is not None else ""
        prev_plan = getattr(prev_info, "plan", "") if prev_info is not None else ""

        try:
            dlg = LicenseWindow(self.license_manager, self)
            res = dlg.exec()
            activated_info = getattr(dlg, "activated_info", None) or getattr(dlg, "result_info", None)

            if res == QDialog.DialogCode.Accepted and activated_info is not None and getattr(activated_info, "is_valid", False):
                self._license_epoch += 1
                self._mandatory_license_pending = False
                self._license_info = activated_info
                self._apply_entitlements_to_ui(self._license_info)
                if hasattr(self, "_update_license_badge"):
                    self._update_license_badge(self._license_info)
                new_key = getattr(activated_info, "key", "")
                new_plan = getattr(activated_info, "plan", "")
                if (prev_key and new_key != prev_key) or (prev_plan and new_plan != prev_plan):
                    if self._worker and self._worker.isRunning():
                        self._worker.abort()
            elif mandatory:
                if res != QDialog.DialogCode.Accepted:
                    QMessageBox.critical(
                        self,
                        "Truy Cập Bị Từ Chối",
                        "Bản quyền ứng dụng của bạn chưa được kích hoạt hoặc đã hết hạn.\nỨng dụng sẽ tự động thoát."
                    )
                    sys.exit(0)
                info = self.license_manager.check_license()
                self._license_info = info
                self._apply_entitlements_to_ui(self._license_info)
                if hasattr(self, "_update_license_badge"):
                    self._update_license_badge(self._license_info)
                if not info.is_valid:
                    QMessageBox.critical(
                        self,
                        "Truy Cập Bị Từ Chối",
                        "Bản quyền ứng dụng của bạn chưa được kích hoạt hoặc đã hết hạn.\nỨng dụng sẽ tự động thoát."
                    )
                    sys.exit(0)
                self._mandatory_license_pending = False
        finally:
            self._license_dialog_open = False
            if mandatory and hasattr(self, "setEnabled"):
                self.setEnabled(True)
            if (
                getattr(self, "_mandatory_license_pending", False)
                and not getattr(self, "_closing", False)
                and not getattr(getattr(self, "_license_info", None), "is_valid", False)
            ):
                self._mandatory_license_pending = False
                QTimer.singleShot(0, lambda: self._show_license_window(mandatory=True))

    def _show_license_info(self):
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_render_auth_pending", False) or getattr(self, "_license_dialog_open", False):
            return
        cached_info = getattr(self, "_license_info", None)
        if cached_info is not None and cached_info.status != LicenseStatus.SERVER_ERROR:
            self._open_license_info_dialog(cached_info)
            return
        if getattr(self, "_license_info_pending", False):
            return
        self._license_info_pending = True
        task = _LicenseCheckTask(
            self.license_manager,
            force_refresh=False,
            epoch=self._license_epoch,
            shutdown_event=self._shutdown_event,
        )
        task.signals.result.connect(self._on_license_info_fetched)
        self._bg_pool.start(task)

    def _on_license_info_fetched(self, info, epoch: int | None = None):
        self._license_info_pending = False
        if getattr(self, "_closing", False):
            return
        if epoch is not None and epoch != getattr(self, "_license_epoch", 0):
            return
        if getattr(self, "_render_auth_pending", False) or getattr(self, "_license_dialog_open", False):
            return
        if info is None:
            info = LicenseInfo(status=LicenseStatus.SERVER_ERROR)
        if info.status != LicenseStatus.SERVER_ERROR:
            self._license_info = info
            self._apply_entitlements_to_ui(info)
            if hasattr(self, "_update_license_badge"):
                self._update_license_badge(info)
        self._open_license_info_dialog(info)

    def _open_license_info_dialog(self, info: LicenseInfo):
        if getattr(self, "_license_dialog_open", False):
            return
        self._license_dialog_open = True
        deactivated = False
        try:
            dlg = LicenseInfoDialog(self.license_manager, info, self)
            dlg.exec()
            deactivated = bool(getattr(dlg, "deactivated", False))
        finally:
            self._license_dialog_open = False

        if deactivated:
            self._license_epoch += 1
            self._mandatory_license_pending = False
            if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
                self._stop_one_word_preview()
            if self._worker and self._worker.isRunning():
                self._worker.abort()
            self._license_info = LicenseInfo(status=LicenseStatus.NOT_FOUND)
            self._apply_entitlements_to_ui(self._license_info)
            if hasattr(self, "_update_license_badge"):
                self._update_license_badge(self._license_info)
            self._show_license_window(mandatory=True)
        elif (
            getattr(self, "_mandatory_license_pending", False)
            and not getattr(self, "_closing", False)
            and not getattr(getattr(self, "_license_info", None), "is_valid", False)
        ):
            self._mandatory_license_pending = False
            self._show_license_window(mandatory=True)

    def _log_debug(self, message: str):
        if not os.environ.get("ENCOMIE_DEBUG"):
            return
        line = f"[DEBUG] {message}"
        try:
            with open(DEBUG_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        if hasattr(self, "log_text"):
            try:
                self.log_text.appendPlainText(line)
            except Exception:
                pass

    def _ensure_tab_theme(self, widget):
        if widget is None:
            return
        from ui.theme import retheme_widget_tree
        target = getattr(self, "_ui_theme", "dark")
        if widget.property("_encomie_tab_theme") != target:
            retheme_widget_tree(widget, target, include_root=True, defer_hidden=False)
            widget.setProperty("_encomie_tab_theme", target)

    def _toggle_ui_theme(self):
        next_mode = "dark" if getattr(self, "_ui_theme", "dark") == "light" else "light"
        # Smooth cross-fade overlay when the window is visible on a real desktop display
        if self.isVisible() and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            try:
                from PyQt6.QtCore import QEasingCurve, QPropertyAnimation
                from PyQt6.QtWidgets import QGraphicsOpacityEffect

                # Clean up any in-flight fade overlay if user toggles rapidly
                prev_anim = getattr(self, "_theme_fade_anim", None)
                if prev_anim is not None:
                    prev_anim.stop()
                prev_overlay = getattr(self, "_theme_fade_overlay", None)
                if prev_overlay is not None:
                    prev_overlay.hide()
                    prev_overlay.deleteLater()
                    self._theme_fade_overlay = None

                snapshot = self.grab()
                overlay = QLabel(self)
                overlay.setPixmap(snapshot)
                overlay.setGeometry(self.rect())
                overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                effect = QGraphicsOpacityEffect(overlay)
                effect.setOpacity(1.0)
                overlay.setGraphicsEffect(effect)
                overlay.show()
                overlay.raise_()
                self._theme_fade_overlay = overlay

                self._apply_theme(next_mode, save=True)
                overlay.raise_()

                anim = QPropertyAnimation(effect, b"opacity", self)
                anim.setDuration(180)
                anim.setStartValue(1.0)
                anim.setEndValue(0.0)
                anim.setEasingCurve(QEasingCurve.Type.OutCubic)

                def _cleanup_overlay(ov=overlay):
                    try:
                        ov.hide()
                        ov.deleteLater()
                    except RuntimeError:
                        pass
                    if getattr(self, "_theme_fade_overlay", None) is ov:
                        self._theme_fade_overlay = None

                anim.finished.connect(_cleanup_overlay)
                self._theme_fade_anim = anim
                anim.start()
                return
            except Exception:
                pass
        self._apply_theme(next_mode, save=True)

    def _update_theme_toggle_ui(self):
        from ui.icons import get_icon
        is_light = getattr(self, "_ui_theme", "dark") == "light"
        if hasattr(self, "_btn_theme_toggle"):
            if is_light:
                self._btn_theme_toggle.setText(" Tối")
                self._btn_theme_toggle.setIcon(get_icon("moon", size=13))
                self._btn_theme_toggle.setToolTip("Chuyển sang giao diện Tối (Ctrl+Shift+T)")
            else:
                self._btn_theme_toggle.setText(" Sáng")
                self._btn_theme_toggle.setIcon(get_icon("sun", size=13))
                self._btn_theme_toggle.setToolTip("Chuyển sang giao diện Sáng (Ctrl+Shift+T)")
        if hasattr(self, "_act_toggle_theme"):
            self._act_toggle_theme.setText(
                "Chuyển Giao Diện Tối (Dark)" if is_light else "Chuyển Giao Diện Sáng (Light)"
            )
            self._act_toggle_theme.setIcon(get_icon("moon" if is_light else "sun", size=14))

    def _apply_theme(self, mode: str | None = None, *, save: bool = False):
        try:
            import PyQt6.QtSvg  # noqa: F401
        except ImportError:
            pass

        from ui.theme import (
            build_main_window_qss,
            build_menubar_qss,
            retheme_widget_tree,
            set_theme,
            sync_app_palette,
        )
        import ui.theme as _theme
        from ui.icons import get_icon

        target = set_theme(mode if mode is not None else getattr(self, "_ui_theme", "dark"))
        self._ui_theme = target
        sync_app_palette(target)

        was_enabled = self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            self.setStyleSheet(build_main_window_qss())
            menubar = self.menuBar()
            if menubar is not None:
                menubar.setProperty("themePreserveQss", True)
            retheme_widget_tree(self, target, defer_hidden=self.isVisible())
            if menubar is not None:
                menubar.setStyleSheet(build_menubar_qss())
            self._apply_maint_banner_style()

            # Refresh theme-dependent icons on transport buttons
            if hasattr(self, "btn_render"):
                self.btn_render.setIcon(
                    get_icon("play", color=_theme.C_ACCENT_TEXT, active_color=_theme.C_ACCENT_TEXT, disabled_color=_theme.C_TEXT_DIM, size=13)
                )
            if hasattr(self, "btn_pause"):
                is_paused = bool(getattr(self, "_worker", None) and getattr(self._worker, "is_paused", False))
                self.btn_pause.setIcon(
                    get_icon("play" if is_paused else "pause", color=_theme.C_TEXT, active_color=_theme.C_TEXT, disabled_color=_theme.C_TEXT_DIM, size=12)
                )
            if hasattr(self, "btn_stop"):
                self.btn_stop.setIcon(
                    get_icon("stop", color=_theme.C_DANGER_TEXT, active_color="#ffffff", disabled_color=_theme.C_TEXT_DIM, size=12)
                )

            # Refresh PairTable cell foregrounds (avoid near-white text on white rows)
            for tbl_attr in ("pair_table", "vid_pair_table"):
                tbl = getattr(self, tbl_attr, None)
                if tbl is not None and hasattr(tbl, "retheme_items"):
                    tbl.retheme_items()

            # Refresh dynamic style helpers on child panels
            if hasattr(self, "style_panel"):
                try:
                    self.style_panel._set_alignment_button(self.style_panel._current_alignment())
                    self.style_panel._sync_one_word_ui()
                except Exception:
                    pass

            self._update_theme_toggle_ui()
        finally:
            self.setUpdatesEnabled(was_enabled)
            if was_enabled:
                self.update()

        if save:
            if hasattr(self, "_save_timer"):
                self._save_timer.start(250)
            else:
                self._save_settings()

    def _build_ui(self):
        # Enable top MenuBar
        menu_bar = self.menuBar()
        menu_bar.setVisible(True)

        # Mode state buttons (internal state tracking)
        self.btn_tab_sub = QPushButton()
        self.btn_tab_sub.setCheckable(True)
        self.btn_tab_sub.setChecked(True)
        self.btn_tab_sub.clicked.connect(self._on_mode_sub_clicked)

        self.btn_tab_video = QPushButton()
        self.btn_tab_video.setCheckable(True)
        self.btn_tab_video.setChecked(False)
        self.btn_tab_video.clicked.connect(self._on_mode_video_clicked)

        central = QWidget()
        self.setCentralWidget(central)
        root_lay = QVBoxLayout(central)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        # Dismissible Edge Maintenance Banner (hidden unless server mode != 'off')
        self._maint_banner = QFrame()
        self._maint_banner.setObjectName("maintBanner")
        self._maint_banner.setProperty("themePreserveQss", True)
        self._maint_banner.setVisible(False)
        mb_lay = QHBoxLayout(self._maint_banner)
        mb_lay.setContentsMargins(12, 6, 8, 6)
        mb_lay.setSpacing(8)
        self._maint_lbl = QLabel("")
        self._maint_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._maint_lbl.setWordWrap(True)
        mb_close = QPushButton("✕")
        mb_close.setFixedSize(22, 22)
        mb_close.setToolTip("Ẩn thông báo này")
        mb_close.clicked.connect(lambda: self._maint_banner.setVisible(False))
        mb_lay.addWidget(self._maint_lbl, 1)
        mb_lay.addWidget(mb_close, 0)
        root_lay.addWidget(self._maint_banner)

        # Instantiate style and layer controls first so panels can cross-reference them
        self.style_panel = SubtitleStyleEditor(self)
        self.style_panel.hide_preset_bar()
        # Remove _preview from style_panel layout and parent, but keep _ctrl inside it
        self.style_panel.layout().removeWidget(self.style_panel._preview)
        self.style_panel._preview.setParent(None)
        self.style_panel._preview.setVisible(True)

        self.layer_tab_widget = QTabWidget()
        self.layer_tab_widget.tabBar().setExpanding(True)
        self.layer_tab_widget.tabBar().setUsesScrollButtons(False)
        self.layer_tab_widget.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.logo_layers = []
        for i in range(1, 6):
            ctrl = VideoLayerConfigWidget(i)
            ctrl.changed.connect(self._on_logo_settings_changed)
            ctrl.eyedropperRequested.connect(self._on_logo_eyedropper_requested)
            ctrl.cropModeToggled.connect(self._on_logo_crop_toggled)
            ctrl.maskModeToggled.connect(self._on_logo_mask_toggled)
            self.logo_layers.append(ctrl)
            self.layer_tab_widget.addTab(ctrl, f"L{i}")
            self.layer_tab_widget.setTabToolTip(i - 1, f"Layer {i}")
        self.layer_tab_widget.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #26282e; border-radius: 4px; background: #18191c; }"
            "QTabBar::tab { font-size: 10.5px; font-weight: 600; padding: 4px 10px; background: #131417; color: #9499a6; border: 1px solid #26282e; }"
            "QTabBar::tab:selected { background: #18191c; color: #e5993e; border-bottom: 2px solid #e5993e; }"
        )
        self.layer_tab_widget.currentChanged.connect(self._on_logo_tab_changed)

        self.video_tab_widget = QTabWidget()
        self.video_tab_widget.tabBar().setExpanding(True)
        self.video_tab_widget.tabBar().setUsesScrollButtons(False)
        self.video_tab_widget.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.video_layer_widgets = []
        for i in range(1, 6):
            widget = VideoLayerConfigWidget(i)
            widget.changed.connect(self._on_video_layer_changed)
            widget.cropModeToggled.connect(self._on_video_layer_crop_toggled)
            widget.maskModeToggled.connect(self._on_video_layer_mask_toggled)
            widget.eyedropperRequested.connect(self._on_eyedropper_requested)
            self.video_layer_widgets.append(widget)
            self.video_tab_widget.addTab(widget, f"L{i}")
            self.video_tab_widget.setTabToolTip(i - 1, f"Layer {i}")
        self.video_tab_widget.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #26282e; border-radius: 4px; background: #18191c; }"
            "QTabBar::tab { font-size: 10.5px; font-weight: 600; padding: 4px 10px; background: #131417; color: #9499a6; border: 1px solid #26282e; }"
            "QTabBar::tab:selected { background: #18191c; color: #e5993e; border-bottom: 2px solid #e5993e; }"
        )
        self.video_tab_widget.currentChanged.connect(self._on_video_tab_changed)

        # --- 3-panel horizontal splitter ---
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter = splitter
        splitter.setHandleWidth(1)
        splitter.setChildrenCollapsible(False)

        left   = self._build_left_panel()    # file selection
        middle = self._build_middle_panel()  # video player
        right  = self._build_right_panel()   # inspector tabs & render log
        left.setMinimumWidth(300)
        middle.setMinimumWidth(320)
        right.setMinimumWidth(360)

        splitter.addWidget(left)
        splitter.addWidget(middle)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([300, 618, 360])

        root_lay.addWidget(splitter, 1)

        self.statusBar().showMessage("Sẵn sàng")

    # ---- Left panel ----

    def _build_left_panel(self) -> QWidget:
        from ui.icons import get_icon
        panel = QWidget()
        panel.setObjectName("LeftMediaPanel")
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        header_lay = QHBoxLayout()
        header_lbl = QLabel("Nguồn media")
        header_lbl.setToolTip("Project Media")
        header_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #eceef2; border: none;")
        header_lay.addWidget(header_lbl)
        header_lay.addStretch()

        self.btn_refresh = QPushButton("Quét cặp")
        self.btn_refresh.setIcon(get_icon("refresh", size=13))
        self.btn_refresh.setStyleSheet(
            "QPushButton { font-size: 11px; padding: 3px 9px; background-color: #212328; "
            "border: 1px solid #31343d; border-radius: 4px; color: #eceef2; }"
            "QPushButton:hover { background-color: #2a2d34; border-color: #e5993e; color: #e5993e; }"
        )
        self.btn_refresh.clicked.connect(self._scan_pairs)
        header_lay.addWidget(self.btn_refresh)
        lay.addLayout(header_lay)

        # 1. Edit Sub Container
        self.left_sub_container = QWidget()
        sub_lay = QVBoxLayout(self.left_sub_container)
        sub_lay.setContentsMargins(0, 0, 0, 0)
        sub_lay.setSpacing(6)

        self.pick_bg = FolderPicker("Nền:", "Chọn file video nền")
        self.pick_audio = FolderPicker("Media:", "Chọn file video/audio nguồn")
        self.pick_srt = FolderPicker("Phụ đề:", "Chọn thư mục chứa file .srt")

        self.pick_bg.set_mode("files")
        self.pick_audio.set_mode("files")
        self.pick_srt.set_mode("files")
        self.pick_bg.set_file_dialog(
            "Chọn file video nền",
            "Video files (*.mp4 *.mkv *.mov *.avi *.webm *.m4v);;All files (*.*)"
        )
        self.pick_srt.set_file_dialog(
            "Chọn file phụ đề",
            "Subtitle files (*.srt);;All files (*.*)"
        )
        self.pick_bg.btn.setText("Chọn")
        self.pick_audio.btn.setText("Chọn")
        self.pick_srt.btn.setText("Chọn")

        self.pick_bg.set_callback(self._on_file_selection_change)
        self.pick_audio.set_callback(self._on_file_selection_change)
        self.pick_srt.set_callback(self._on_file_selection_change)

        for w in [self.pick_bg, self.pick_audio, self.pick_srt]:
            sub_lay.addWidget(w)

        self.pair_table = PairTable()
        self.pair_table.itemSelectionChanged.connect(self._on_pair_selection_changed)
        self.pair_table.itemChanged.connect(self._on_table_item_changed)
        sub_lay.addWidget(self.pair_table, 1)

        # Full-width summary label above action buttons
        self.lbl_pair_summary = QLabel("Chưa quét")
        self.lbl_pair_summary.setStyleSheet("font-size: 11px; font-weight: 500; color: #9499a6; padding: 2px 0; border: none;")
        self.lbl_pair_summary.setWordWrap(True)
        sub_lay.addWidget(self.lbl_pair_summary)

        pair_btn_lay = QHBoxLayout()
        pair_btn_lay.setContentsMargins(0, 0, 0, 0)
        pair_btn_lay.setSpacing(6)
        self.btn_pair_select_all = QPushButton("Chọn hết")
        self.btn_pair_select_all.setToolTip("Chọn tất cả")
        self.btn_pair_select_all.setStyleSheet("font-size: 11px; padding: 3px 9px;")
        self.btn_pair_select_all.clicked.connect(self._pair_select_all)
        self.btn_pair_deselect_all = QPushButton("Bỏ chọn")
        self.btn_pair_deselect_all.setToolTip("Bỏ chọn tất cả")
        self.btn_pair_deselect_all.setStyleSheet("font-size: 11px; padding: 3px 9px;")
        self.btn_pair_deselect_all.clicked.connect(self._pair_deselect_all)
        pair_btn_lay.addWidget(self.btn_pair_select_all)
        pair_btn_lay.addWidget(self.btn_pair_deselect_all)
        pair_btn_lay.addStretch(1)
        sub_lay.addLayout(pair_btn_lay)

        lay.addWidget(self.left_sub_container, 1)

        # 2. Edit Video Container
        self.left_video_container = QWidget()
        vid_lay = QVBoxLayout(self.left_video_container)
        vid_lay.setContentsMargins(0, 0, 0, 0)
        vid_lay.setSpacing(6)

        self.pick_vid_src = FolderPicker("Nguồn:", "Chọn thư mục video nguồn")
        self.pick_vid_bg = FolderPicker("Nền:", "Chọn file video nền (tùy chọn)")

        self.pick_vid_bg.set_mode("files")
        self.pick_vid_bg.set_file_dialog(
            "Chọn file video nền",
            "Video files (*.mp4 *.mkv *.mov *.avi *.webm *.m4v);;All files (*.*)"
        )
        self.pick_vid_bg.btn.setText("Chọn")
        
        self.pick_vid_src.set_callback(self._on_video_selection_change)
        self.pick_vid_bg.set_callback(self._on_video_selection_change)

        for w in [self.pick_vid_src, self.pick_vid_bg]:
            vid_lay.addWidget(w)

        self.vid_batch_table = QTableWidget(0, 4)
        self.vid_batch_table.setHorizontalHeaderLabels(["#", "VIDEO", "ĐỘ PHÂN GIẢI", "TRẠNG THÁI"])
        for column, tip in enumerate(("Số thứ tự", "Tên video nguồn", "Độ phân giải", "Trạng thái")):
            self.vid_batch_table.horizontalHeaderItem(column).setToolTip(tip)
        self.vid_batch_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.vid_batch_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.vid_batch_table.setAlternatingRowColors(True)
        self.vid_batch_table.verticalHeader().setVisible(False)
        hdr = self.vid_batch_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.setStretchLastSection(False)
        hdr.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.vid_batch_table.setColumnWidth(0, 40)
        self.vid_batch_table.setColumnWidth(3, 100)
        # Stylesheet is managed globally
        self.vid_batch_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.vid_batch_table.itemSelectionChanged.connect(self._on_video_batch_selection_changed)
        self.vid_batch_table.itemChanged.connect(self._on_table_item_changed)
        vid_lay.addWidget(self.vid_batch_table, 1)

        # Full-width video summary label above action buttons
        self.lbl_vid_summary = QLabel("Chưa quét")
        self.lbl_vid_summary.setStyleSheet("font-size: 11px; font-weight: 500; color: #9499a6; padding: 2px 0; border: none;")
        self.lbl_vid_summary.setWordWrap(True)
        vid_lay.addWidget(self.lbl_vid_summary)

        vid_btn_lay = QHBoxLayout()
        vid_btn_lay.setContentsMargins(0, 0, 0, 0)
        vid_btn_lay.setSpacing(6)
        self.btn_vid_select_all = QPushButton("Chọn hết")
        self.btn_vid_select_all.setToolTip("Chọn tất cả")
        self.btn_vid_select_all.setStyleSheet("font-size: 11px; padding: 3px 9px;")
        self.btn_vid_select_all.clicked.connect(self._vid_select_all)
        self.btn_vid_deselect_all = QPushButton("Bỏ chọn")
        self.btn_vid_deselect_all.setToolTip("Bỏ chọn tất cả")
        self.btn_vid_deselect_all.setStyleSheet("font-size: 11px; padding: 3px 9px;")
        self.btn_vid_deselect_all.clicked.connect(self._vid_deselect_all)
        vid_btn_lay.addWidget(self.btn_vid_select_all)
        vid_btn_lay.addWidget(self.btn_vid_deselect_all)
        vid_btn_lay.addStretch(1)
        vid_lay.addLayout(vid_btn_lay)

        lay.addWidget(self.left_video_container, 1)
        self.left_video_container.setVisible(False)

        return panel

    def _build_middle_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("CenterViewportPanel")
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # Reference Monitor Header Bar (Broadcast Carbon)
        v_header = QWidget()
        v_header.setFixedHeight(34)
        v_header.setStyleSheet("background-color: #18191c; border: 1px solid #26282e; border-radius: 5px;")
        vh_lay = QHBoxLayout(v_header)
        vh_lay.setContentsMargins(12, 4, 12, 4)
        vh_lay.setSpacing(10)

        vh_title = QLabel("Xem trước")
        vh_title.setToolTip("Reference Monitor")
        vh_title.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #eceef2; border: none;")

        self.lbl_viewport_res = QLabel("1280x720")
        self.lbl_viewport_res.setToolTip("1280x720 (16:9 HD)")
        self.lbl_viewport_res.setStyleSheet(
            "font-family: 'IBM Plex Mono', 'Consolas', monospace; font-size: 11px; "
            "font-weight: 500; color: #9499a6; border: none;"
        )

        vh_badge = QLabel("Live")
        vh_badge.setToolTip("Live Sync 1:1")
        vh_badge.setStyleSheet(
            "background-color: rgba(78, 168, 122, 0.14); color: #4ea87a; "
            "border: 1px solid rgba(78, 168, 122, 0.35); border-radius: 4px; "
            "padding: 2px 7px; font-size: 10px; font-weight: 600;"
        )

        vh_lay.addWidget(vh_title)
        vh_lay.addWidget(self.lbl_viewport_res)
        vh_lay.addStretch(1)
        vh_lay.addWidget(vh_badge)

        lay.addWidget(v_header)

        # Viewer Stacked Area
        self.viewer_stack = QWidget()
        viewer_lay = QVBoxLayout(self.viewer_stack)
        viewer_lay.setContentsMargins(0, 0, 0, 0)
        viewer_lay.setSpacing(0)

        # 1. Edit Sub Viewer (Preview Widget)
        self.middle_sub_container = QWidget()
        sub_view_lay = QVBoxLayout(self.middle_sub_container)
        sub_view_lay.setContentsMargins(0, 0, 0, 0)
        self.preview_widget = self.style_panel._preview
        self.preview_widget.colorPicked.connect(self._on_logo_preview_color_picked)
        self.preview_widget.layerSelected.connect(self._on_logo_preview_layer_selected)
        self.preview_widget.layerMoved.connect(self._on_logo_preview_layer_moved)
        self.preview_widget.layerResized.connect(self._on_logo_preview_layer_resized)
        self.preview_widget.layerCropped.connect(self._on_logo_preview_layer_cropped)
        self.preview_widget.layerMaskChanged.connect(self._on_logo_preview_layer_mask_changed)
        self.preview_widget.bgZoomChanged.connect(self._on_preview_bg_zoom_changed)
        self.preview_widget.setMinimumHeight(240)
        self.preview_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.preview_widget.clicked.connect(self._on_refresh_preview_frame)
        self.preview_widget.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_widget.setToolTip("Click để làm mới khung hình xem trước")
        self.preview_widget.setVisible(True)
        sub_view_lay.addWidget(self.preview_widget, 1)

        # 60-second Real-Time One-Word Play Preview bar (visible only when One-Word Caption is ON)
        self.ow_preview_bar = QFrame()
        self.ow_preview_bar.setObjectName("owPreviewBar")
        self.ow_preview_bar.setFixedHeight(36)
        self.ow_preview_bar.setStyleSheet(
            "QFrame#owPreviewBar { background: #131417; border: 1px solid #26282e; "
            "border-radius: 5px; margin-top: 4px; }"
        )
        ow_lay = QHBoxLayout(self.ow_preview_bar)
        ow_lay.setContentsMargins(8, 3, 10, 3)
        ow_lay.setSpacing(8)

        self.btn_ow_play = QPushButton("▶ Nghe thử 60s")
        self.btn_ow_play.setToolTip("Phát 60 giây đầu audio & đồng bộ từng từ trực tiếp trên khung Preview")
        self.btn_ow_play.setFixedHeight(24)
        self.btn_ow_play.setMinimumWidth(112)
        self.btn_ow_play.setStyleSheet(
            "QPushButton { background: #e5993e; color: #111214; border: none; "
            "border-radius: 4px; font-size: 11px; font-weight: 700; padding: 0 10px; }"
            "QPushButton:hover { background: #f0a850; }"
            "QPushButton:disabled { background: #26282e; color: #636875; }"
        )
        self.btn_ow_play.clicked.connect(self._toggle_one_word_preview)
        ow_lay.addWidget(self.btn_ow_play)

        self.sld_ow_seek = QSlider(Qt.Orientation.Horizontal)
        self.sld_ow_seek.setRange(0, 60000)
        self.sld_ow_seek.setValue(0)
        self.sld_ow_seek.setEnabled(False)
        self.sld_ow_seek.sliderMoved.connect(self._on_ow_seek_moved)
        ow_lay.addWidget(self.sld_ow_seek, 1)

        self.lbl_ow_time = QLabel("0:00 / 1:00")
        self.lbl_ow_time.setStyleSheet(
            "color: #9499a6; font-size: 11px; font-family: Consolas, monospace; border: none; background: transparent;"
        )
        self.lbl_ow_time.setFixedWidth(74)
        self.lbl_ow_time.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        ow_lay.addWidget(self.lbl_ow_time)

        self.ow_preview_bar.setVisible(False)
        sub_view_lay.addWidget(self.ow_preview_bar, 0)

        # Playback state (lazy-initialized QMediaPlayer so startup stays instant)
        self._ow_player = None
        self._ow_audio_output = None
        self._ow_timer = QTimer(self)
        self._ow_timer.setInterval(20)
        self._ow_timer.timeout.connect(self._on_ow_preview_tick)
        self._ow_mode: str = "one_word"
        self._ow_cues: list[tuple[int, int, str]] = []
        self._ow_groups: list[tuple[int, int, list[tuple[int, int, str]]]] = []
        self._ow_starts: list[int] = []
        self._ow_cache_key = None
        self._ow_temp_wav: str = ""
        self._ow_duration_ms: int = 60000
        self._ow_playing: bool = False
        self._ow_preparing: bool = False
        self._ow_prep_seq: int = 0
        self._ow_last_time_str: str = ""

        viewer_lay.addWidget(self.middle_sub_container)

        # 2. Edit Video Viewer (Video Layout Preview)
        self.middle_video_container = QWidget()
        vid_view_lay = QVBoxLayout(self.middle_video_container)
        vid_view_lay.setContentsMargins(0, 0, 0, 0)
        self.video_layout_preview = VideoLayoutPreview()
        self.video_layout_preview.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.video_layout_preview.layerSelected.connect(self._on_preview_layer_selected)
        self.video_layout_preview.layerMoved.connect(self._on_preview_layer_moved)
        self.video_layout_preview.layerResized.connect(self._on_preview_layer_resized)
        self.video_layout_preview.layerCropped.connect(self._on_preview_layer_cropped)
        self.video_layout_preview.layerMaskChanged.connect(self._on_preview_layer_mask_changed)
        self.video_layout_preview.colorPicked.connect(self._on_preview_color_picked)
        self.video_layout_preview.bgZoomChanged.connect(self._on_preview_bg_zoom_changed)
        vid_view_lay.addWidget(self.video_layout_preview)
        viewer_lay.addWidget(self.middle_video_container)
        self.middle_video_container.setVisible(False)

        lay.addWidget(self.viewer_stack, 1)

        return panel

    def _on_style_changed(self, style: SubtitleStylePreset):
        """Sync style changes from style_panel to preview_widget."""
        if getattr(self, "_loading_state", False):
            return
        if hasattr(self, "preview_widget"):
            self.preview_widget.set_style(style)
        ow_on = bool(getattr(style, "one_word_enabled", False))
        if hasattr(self, "ow_preview_bar"):
            self.ow_preview_bar.setVisible(ow_on)
            is_ow_active = getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False)
            if is_ow_active:
                cur_mode = str(getattr(style, "word_caption_mode", "one_word") or "one_word")
                cur_key = getattr(self, "_ow_cache_key", None)
                cur_param = (
                    int(getattr(style, "word_group_max_words", 0) or 0)
                    if cur_mode in ("highlight", "accumulate")
                    else int(getattr(style, "one_word_max_words", 1) or 1)
                )
                cur_sync = bool(getattr(style, "one_word_audio_sync", True))
                # Stop active playback if Word-by-Word was turned off or alignment-affecting settings changed
                align_changed = (
                    cur_key is not None
                    and len(cur_key) >= 7
                    and (cur_key[4] != cur_mode or cur_key[5] != cur_param or cur_key[6] != cur_sync)
                )
                if not ow_on or align_changed:
                    self._stop_one_word_preview()
        self._active_preset = None

    def _populate_codec_combo(self, supported: set[str] | None) -> None:
        """Populate cmb_codec with supported hardware/CPU codecs and plain-Vietnamese tooltips."""
        prev_val = self.cmb_codec.currentData()
        was_blocked = self.cmb_codec.blockSignals(True)
        try:
            self.cmb_codec.clear()
            for label, val in CODECS:
                if supported is not None and val not in supported:
                    continue
                self.cmb_codec.addItem(label, val)
                idx = self.cmb_codec.count() - 1
                tip = CODEC_TOOLTIPS.get(val, "")
                if tip:
                    self.cmb_codec.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
            if prev_val:
                idx = self.cmb_codec.findData(prev_val)
                if idx >= 0:
                    self.cmb_codec.setCurrentIndex(idx)
                else:
                    # Saved codec not supported on this machine: prefer best H.264 GPU, else first item
                    for pref in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264"):
                        p_idx = self.cmb_codec.findData(pref)
                        if p_idx >= 0:
                            self.cmb_codec.setCurrentIndex(p_idx)
                            break
        finally:
            self.cmb_codec.blockSignals(was_blocked)
        self._sync_codec_tooltip()

    def _sync_codec_tooltip(self) -> None:
        """Show the plain-Vietnamese explanation when hovering over cmb_codec."""
        if not hasattr(self, "cmb_codec"):
            return
        val = self.cmb_codec.currentData()
        self.cmb_codec.setToolTip(CODEC_TOOLTIPS.get(val, ""))

    def _start_hardware_codec_scan(self) -> None:
        """Probe machine GPU/CPU encoders in a background thread (0ms UI startup lag)."""
        import threading
        from core.video_processor import FFMPEG_PATH
        from utils.gpu_detect import detect_supported_codecs

        def _worker():
            try:
                supported = detect_supported_codecs(FFMPEG_PATH)
                if not getattr(self, "_closing", False):
                    self._codecs_detected_sig.emit(supported)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="codec-hw-probe").start()

    def _on_codecs_detected(self, supported: set[str]) -> None:
        if getattr(self, "_closing", False) or not supported:
            return
        self._supported_codecs = set(supported)
        if hasattr(self, "cmb_codec"):
            self._populate_codec_combo(self._supported_codecs)

    def _on_resolution_changed(self):
        """Sync resolution changes to video_layout_preview, preview_widget, and top Live Monitor label."""
        if getattr(self, "_loading_state", False):
            return
        full_text = self.cmb_resolution.currentText()
        if hasattr(self, "lbl_viewport_res"):
            self.lbl_viewport_res.setText(full_text.split(" ")[0])
            self.lbl_viewport_res.setToolTip(full_text)

        res_val = full_text.split(" ")[0]
        if "x" in res_val:
            try:
                w, h = map(int, res_val.split("x"))
                if hasattr(self, "video_layout_preview"):
                    self.video_layout_preview.set_target_resolution(w, h)
                if hasattr(self, "preview_widget"):
                    if hasattr(self.preview_widget, "set_target_resolution"):
                        self.preview_widget.set_target_resolution(w, h)
            except Exception as e:
                print(f"[DEBUG] Error setting target resolution on previews: {e}")

    def _on_bg_zoom_changed(self, val: float, save: bool = True):
        if getattr(self, "_loading_state", False):
            return
        if hasattr(self, "video_layout_preview"):
            self.video_layout_preview.set_bg_zoom(val)
        if hasattr(self, "preview_widget"):
            if hasattr(self.preview_widget, "set_bg_zoom"):
                self.preview_widget.set_bg_zoom(val)
        if save and hasattr(self, "_save_timer"):
            self._save_timer.start(1000)

    def _on_bg_blur_changed(self, val: float, save: bool = True):
        if getattr(self, "_loading_state", False):
            return
        if hasattr(self, "video_layout_preview") and hasattr(self.video_layout_preview, "set_bg_blur"):
            self.video_layout_preview.set_bg_blur(val)
        if hasattr(self, "preview_widget") and hasattr(self.preview_widget, "set_bg_blur"):
            self.preview_widget.set_bg_blur(val)
        if save and hasattr(self, "_save_timer"):
            self._save_timer.start(1000)

    def _on_bg_color_grade_changed(self, save: bool = True):
        if getattr(self, "_loading_state", False):
            return
        if not hasattr(self, "bg_color_panel"):
            return
        cg = self.bg_color_panel.get_config()
        if hasattr(self, "video_layout_preview") and hasattr(self.video_layout_preview, "set_bg_color_grade"):
            self.video_layout_preview.set_bg_color_grade(cg)
        if hasattr(self, "preview_widget") and hasattr(self.preview_widget, "set_bg_color_grade"):
            self.preview_widget.set_bg_color_grade(cg)
        if save and hasattr(self, "_save_timer"):
            self._save_timer.start(1000)

    def _on_bg_before_after_toggled(self, enabled: bool):
        if hasattr(self, "video_layout_preview") and hasattr(self.video_layout_preview, "set_bg_before_after"):
            self.video_layout_preview.set_bg_before_after(enabled)
        if hasattr(self, "preview_widget") and hasattr(self.preview_widget, "set_bg_before_after"):
            self.preview_widget.set_bg_before_after(enabled)

    def _on_preview_bg_zoom_changed(self, val: float):
        if hasattr(self, "spn_bg_zoom"):
            self.spn_bg_zoom.blockSignals(True)
            self.spn_bg_zoom.setValue(val)
            self.spn_bg_zoom.blockSignals(False)
            self._on_bg_zoom_changed(val)

    def _on_logo_settings_changed(self):
        if getattr(self, "_loading_state", False):
            return
        self._update_logo_preview_frames()

    def _apply_entitlements_to_ui(self, info):
        try:
            from core.entitlements import Entitlements
            ent = Entitlements.from_license(info)
            locked = not ent.color_grade
            if hasattr(self, "bg_color_panel") and hasattr(self.bg_color_panel, "set_locked"):
                self.bg_color_panel.set_locked(locked)
                self._on_bg_color_grade_changed(save=False)
                if locked:
                    self._on_bg_before_after_toggled(False)
            for ctrl in list(getattr(self, "logo_layers", [])) + list(getattr(self, "video_layer_widgets", [])):
                if hasattr(ctrl, "set_color_locked"):
                    ctrl.set_color_locked(locked)
            if hasattr(self, "preview_widget") and getattr(self, "logo_layers", None):
                self._update_logo_preview_frames(save=False)
            if hasattr(self, "video_layout_preview") and getattr(self, "video_layer_widgets", None):
                self._on_video_layer_changed(save=False)
            if hasattr(self, "style_panel") and hasattr(self.style_panel, "set_one_word_locked"):
                ow_locked = not ent.one_word_caption
                self.style_panel.set_one_word_locked(ow_locked)
                if ow_locked:
                    if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
                        self._stop_one_word_preview()
                    if hasattr(self, "ow_preview_bar"):
                        self.ow_preview_bar.setVisible(False)
        except Exception as exc:
            self._log_debug(f"Entitlement UI sync failed: {exc}")

    def _update_logo_preview_frames(self, save: bool = True):
        if not hasattr(self, "preview_widget") or not hasattr(self, "logo_layers") or not self.logo_layers:
            return
            
        configs = []
        for idx, ctrl in enumerate(self.logo_layers):
            cfg_obj = ctrl.get_config()
            configs.append(cfg_obj)
            active = cfg_obj.enabled and bool(cfg_obj.path)
            self.layer_tab_widget.setTabText(idx, f"L{idx + 1}")
            self.layer_tab_widget.setTabToolTip(
                idx, f"Layer {idx + 1}{' (đang bật)' if active else ''}"
            )
            
            # Extract video/image frame for logo preview
            layer_img = None
            if cfg_obj.enabled:
                src_idx = ctrl.cmb_source_type.currentIndex()
                path_to_load = ""
                if src_idx == 0:  # Video nền (Background video)
                    bg_files = self.pick_bg.selected_files()
                    if bg_files:
                        path_to_load = bg_files[0]
                elif src_idx == 1:  # Theo danh sách chạy (Video nguồn)
                    selected_ranges = self.pair_table.selectedRanges()
                    if selected_ranges:
                        row = selected_ranges[0].topRow()
                        if 0 <= row < len(self._pairs):
                            path_to_load = self._pairs[row].audio_path
                else:  # File cố định (Static file)
                    path_to_load = ctrl.edit_path.text().strip()
                
                if path_to_load and os.path.exists(path_to_load):
                    layer_img = self._get_logo_preview_frame(path_to_load)
            
            if layer_img:
                self.preview_widget._logo_images[cfg_obj.path] = layer_img
            ctrl.set_curve_histogram(layer_img)

        self.preview_widget.set_logo_layers(configs)
        if save and not getattr(self, "_loading_state", False):
            self._save_timer.start(1000)

    def _get_logo_preview_frame(self, path):
        if not path or not os.path.exists(path):
            return None
        lower_path = path.lower()
        if lower_path.endswith(_AUDIO_ONLY_EXTS):
            return None
        if not hasattr(self, "_video_frame_cache"):
            self._video_frame_cache = {}
        if path in self._video_frame_cache:
            return self._video_frame_cache[path]

        if any(lower_path.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".bmp", ".webp")):
            img = QImage(path)
            if not img.isNull():
                self._add_frame_to_cache(path, img)
                return self._video_frame_cache[path]
            return None

        # Asynchronous extraction for videos to prevent UI freezing
        if path in self.running_extractions:
            return None

        self.running_extractions.add(path)
        task = FrameExtractTask(path)
        task.signals.loaded.connect(self._on_logo_frame_loaded)
        self.frame_pool.start(task)
        return None

    def _on_logo_frame_loaded(self, path: str, image: QImage):
        self.running_extractions.discard(path)
        if getattr(self, "_closing", False):
            return
        if image and not image.isNull():
            self._add_frame_to_cache(path, image)
            self._update_logo_preview_frames(save=False)

    def _build_right_panel(self) -> QWidget:
        from ui.icons import get_icon
        panel = QWidget()
        panel.setMinimumWidth(360)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # --- Docked Carbon Inspector Tab Bar ---
        tab_selector = QWidget()
        tab_selector.setFixedHeight(34)
        tab_selector.setStyleSheet(
            "background-color: #131417; border: 1px solid #26282e; border-radius: 5px;"
        )
        ts_lay = QHBoxLayout(tab_selector)
        ts_lay.setContentsMargins(3, 3, 3, 3)
        ts_lay.setSpacing(3)

        self.inspector_tab_buttons = []
        tab_specs = [
            ("Phụ đề", "Chỉnh kiểu phụ đề", "subtitles"),
            ("Lớp", "Cấu hình 5 lớp", "layers"),
            ("Xuất", "Xuất video", "export"),
        ]
        for i, (text, tooltip, icon_name) in enumerate(tab_specs):
            btn = QPushButton(text)
            btn.setIcon(get_icon(icon_name, color="#9499a6", active_color="#e5993e", size=13))
            btn.setToolTip(tooltip)
            btn.setCheckable(True)
            btn.setFixedHeight(26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { background: transparent; color: #9499a6; border: none; font-size: 11.5px; font-weight: 600; border-radius: 4px; }"
                "QPushButton:hover { color: #eceef2; background: #212328; }"
                "QPushButton:checked { color: #eceef2; background-color: #18191c; border-bottom: 2px solid #e5993e; font-weight: 700; }"
            )
            if i == 0:
                btn.setChecked(True)
            btn.clicked.connect(lambda checked, idx=i: self._on_inspector_tab_clicked(idx))
            self.inspector_tab_buttons.append(btn)
            ts_lay.addWidget(btn)

        lay.addWidget(tab_selector)

        # --- Inspector QTabWidget ---
        self.inspector_tab_widget = QTabWidget()
        self.inspector_tab_widget.tabBar().setVisible(False) # Hide original tabbar
        self.inspector_tab_widget.setStyleSheet("QTabWidget::pane { border: none; background: transparent; }")
        self.inspector_tab_widget.currentChanged.connect(self._sync_preview_guides)
        self.inspector_tab_widget.currentChanged.connect(
            lambda idx: self._ensure_tab_theme(self.inspector_tab_widget.widget(idx))
        )

        # Tab 0: Subtitle & Style
        tab_sub = QWidget()
        tab_sub_lay = QVBoxLayout(tab_sub)
        tab_sub_lay.setContentsMargins(0, 4, 0, 0)
        tab_sub_lay.setSpacing(8)

        # Preset bar (Moved from middle panel)
        preset_bar = QWidget()
        preset_bar.setFixedHeight(32)
        preset_bar.setStyleSheet("background: #131417; border-radius: 4px; border: 1px solid #26282e;")
        pst_lay = QHBoxLayout(preset_bar)
        pst_lay.setContentsMargins(8, 0, 8, 0)
        pst_lay.setSpacing(6)

        title = QLabel("Mẫu:")
        title.setToolTip("Mẫu kiểu phụ đề")
        title.setStyleSheet("color: #9499a6; font-size: 11px; font-weight: 600; border: none;")
        pst_lay.addWidget(title)

        self.cmb_preset = QComboBox()
        self.cmb_preset.setMinimumWidth(84)
        self.cmb_preset.setStyleSheet(
            "QComboBox { background: #18191c; color: #eceef2; border: 1px solid #31343d; "
            "border-radius: 4px; padding: 0px 8px; font-size: 11px; height: 24px; }"
        )
        self.cmb_preset.currentIndexChanged.connect(self._on_preset_changed)
        pst_lay.addWidget(self.cmb_preset, 1)

        for label_txt, tip, handler in [
            ("Lưu", "Lưu mẫu", self._on_save_preset),
            ("Xóa", "Xóa mẫu", self._on_delete_preset_inline),
            ("↺", "Khôi phục mặc định", self._on_reset_defaults_inline),
        ]:
            btn = QPushButton(label_txt)
            btn.setMinimumSize(28, 22)
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.setStyleSheet(
                "QPushButton { background: #212328; color: #eceef2; border: 1px solid #31343d; "
                "border-radius: 4px; font-size: 10.5px; padding: 0 6px; }"
                "QPushButton:hover { background: #2a2d34; border-color: #e5993e; color: #e5993e; }"
            )
            btn.clicked.connect(handler)
            pst_lay.addWidget(btn)

        tab_sub_lay.addWidget(preset_bar)

        # Configure and connect pre-instantiated Subtitle Style Editor
        self.style_panel.style_changed.connect(self._on_style_changed)
        tab_sub_lay.addWidget(self.style_panel, 1)

        # Timing Tools
        grp_timing = QGroupBox("Công cụ thời gian")
        grp_timing.setStyleSheet(
            "QGroupBox { font-size: 11px; font-weight: 600; color: #eceef2; }"
        )
        timing_lay = QHBoxLayout(grp_timing)
        timing_lay.setContentsMargins(8, 8, 8, 8)
        timing_lay.setSpacing(6)

        self.btn_first_to_zero = QPushButton("Dời về 0s")
        self.btn_first_to_zero.setAccessibleName("Dời phụ đề đầu tiên về 0 giây")
        self.btn_first_to_zero.setStyleSheet(
            "QPushButton { min-height: 28px; font-size: 11px; font-weight: 700; color: #111214; "
            "background: #e5993e; border: 1px solid #e5993e; border-radius: 4px; padding: 0 10px; }"
            "QPushButton:hover { background: #f0a850; border-color: #f0a850; }"
            "QPushButton:disabled { background: #26282e; border-color: #26282e; color: #636875; }"
        )
        self.btn_first_to_zero.setToolTip(
            "Dời toàn bộ thời gian để phụ đề đầu tiên bắt đầu tại 0 giây."
        )
        self.btn_first_to_zero.clicked.connect(self._on_first_sub_to_zero)
        timing_lay.addWidget(self.btn_first_to_zero)

        self.btn_undo_timing = QPushButton("Hoàn tác")
        self.btn_undo_timing.setAccessibleName("Hoàn tác thay đổi thời gian")
        self.btn_undo_timing.setStyleSheet(
            "QPushButton { min-height: 28px; font-size: 11px; color: #eceef2; background: #212328; "
            "border: 1px solid #31343d; border-radius: 4px; padding: 0 10px; }"
            "QPushButton:hover { background: #2a2d34; border-color: #e5993e; }"
            "QPushButton:disabled { color: #636875; border-color: #26282e; background: #16171a; }"
        )
        self.btn_undo_timing.setToolTip("Hoàn tác lần thay đổi thời gian gần nhất.")
        self.btn_undo_timing.setEnabled(False)
        self.btn_undo_timing.clicked.connect(self._on_undo_timing)
        timing_lay.addWidget(self.btn_undo_timing)

        tab_sub_lay.addWidget(grp_timing)
        self.inspector_tab_widget.addTab(tab_sub, "Phụ đề")

        # Tab 1: Layer Configuration (Nền + Lớp L1–L5)
        tab_layer = QWidget()
        tab_layer_lay = QVBoxLayout(tab_layer)
        tab_layer_lay.setContentsMargins(0, 4, 0, 0)
        tab_layer_lay.setSpacing(6)

        # Compact scope switcher: [ Nền | Lớp L1–L5 ]
        scope_bar = QFrame(tab_layer)
        scope_bar.setStyleSheet(
            "QFrame { background: #131417; border: 1px solid #26282e; border-radius: 4px; }"
        )
        scope_lay = QHBoxLayout(scope_bar)
        scope_lay.setContentsMargins(2, 2, 2, 2)
        scope_lay.setSpacing(2)
        self._layer_scope_group = QButtonGroup(tab_layer)
        self._layer_scope_group.setExclusive(True)
        _scope_btn_qss = (
            "QPushButton { font-size: 11px; font-weight: 600; border: none; border-radius: 3px;"
            " background: transparent; color: #9499a6; padding: 3px 8px; }"
            "QPushButton:hover { color: #eceef2; }"
            "QPushButton:checked { background: #e5993e; color: #111214; font-weight: 700; }"
        )
        self._btn_scope_bg = QPushButton("Nền", scope_bar)
        self._btn_scope_bg.setCheckable(True)
        self._btn_scope_bg.setFixedHeight(24)
        self._btn_scope_bg.setStyleSheet(_scope_btn_qss)
        self._btn_scope_layers = QPushButton("Lớp L1–L5", scope_bar)
        self._btn_scope_layers.setCheckable(True)
        self._btn_scope_layers.setFixedHeight(24)
        self._btn_scope_layers.setStyleSheet(_scope_btn_qss)
        self._layer_scope_group.addButton(self._btn_scope_bg, 0)
        self._layer_scope_group.addButton(self._btn_scope_layers, 1)
        scope_lay.addWidget(self._btn_scope_bg, 1)
        scope_lay.addWidget(self._btn_scope_layers, 1)
        tab_layer_lay.addWidget(scope_bar)

        self._layer_scope_stack = QStackedWidget(tab_layer)

        # Page 0: Background settings (Zoom, Blur, Lumetri Color)
        bg_scroll = QScrollArea(self._layer_scope_stack)
        bg_scroll.setWidgetResizable(True)
        bg_scroll.setFrameShape(QFrame.Shape.NoFrame)
        bg_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bg_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        bg_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 6px; background: transparent; border-radius: 3px; }"
            "QScrollBar::handle:vertical { background: #31343d; border-radius: 3px; min-height: 20px; }"
            "QScrollBar::handle:vertical:hover { background: #454954; }"
        )
        bg_page = QWidget()
        bg_page.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bg_page_lay = QVBoxLayout(bg_page)
        bg_page_lay.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        bg_page_lay.setContentsMargins(0, 2, 0, 4)
        bg_page_lay.setSpacing(8)

        grp_bg_geom = QGroupBox("Khung hình nền", bg_page)
        grp_bg_geom.setStyleSheet("QGroupBox { font-size: 11px; font-weight: 600; }")
        bg_geom_lay = QVBoxLayout(grp_bg_geom)
        bg_geom_lay.setContentsMargins(6, 6, 6, 6)
        bg_geom_lay.setSpacing(6)

        self.spn_bg_zoom = QDoubleSpinBox(grp_bg_geom)
        self.spn_bg_zoom.setRange(20, 300)
        self.spn_bg_zoom.setProperty("spinDebugName", "export.bg_zoom")
        self.spn_bg_zoom.setDecimals(0)
        self.spn_bg_zoom.setValue(100.0)
        self.spn_bg_zoom.setSingleStep(5.0)
        self.spn_bg_zoom.setSuffix(" %")
        self.spn_bg_zoom.setToolTip(
            "Tỷ lệ thu phóng video nền (100% = vừa khung, >100% = phóng to. Giữ Ctrl + cuộn chuột trên Preview để thu phóng)"
        )
        self.spn_bg_zoom.valueChanged.connect(self._on_bg_zoom_changed)

        self.spn_bg_blur = QDoubleSpinBox(grp_bg_geom)
        self.spn_bg_blur.setRange(0.0, 25.0)
        self.spn_bg_blur.setProperty("spinDebugName", "export.bg_blur")
        self.spn_bg_blur.setDecimals(1)
        self.spn_bg_blur.setValue(0.0)
        self.spn_bg_blur.setSingleStep(0.5)
        self.spn_bg_blur.setToolTip("Làm nhòe video nền bằng Gaussian Blur (0 = không nhòe)")
        self.spn_bg_blur.valueChanged.connect(self._on_bg_blur_changed)

        self.spn_slow_min = QDoubleSpinBox(grp_bg_geom)
        self.spn_slow_min.setRange(10, 100)
        self.spn_slow_min.setProperty("spinDebugName", "export.slow_min")
        self.spn_slow_min.setDecimals(0)
        self.spn_slow_min.setValue(35.0)
        self.spn_slow_min.setSingleStep(1.0)
        self.spn_slow_min.setSuffix(" %")
        self.spn_slow_min.setToolTip("Tốc độ chậm tối thiểu của video nền (%)")

        self.spn_slow_max = QDoubleSpinBox(grp_bg_geom)
        self.spn_slow_max.setRange(10, 100)
        self.spn_slow_max.setProperty("spinDebugName", "export.slow_max")
        self.spn_slow_max.setDecimals(0)
        self.spn_slow_max.setValue(45.0)
        self.spn_slow_max.setSingleStep(1.0)
        self.spn_slow_max.setSuffix(" %")
        self.spn_slow_max.setToolTip("Tốc độ chậm tối đa của video nền (%)")

        for _spn in (self.spn_bg_zoom, self.spn_bg_blur, self.spn_slow_min, self.spn_slow_max):
            _spn.setMinimumWidth(84)
            _spn.setMaximumWidth(110)
            _spn.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            _spn.setAlignment(Qt.AlignmentFlag.AlignRight)

        bg_fx_flow = FlowWidget()
        bg_fx_flow.add_field("Thu phóng:", self.spn_bg_zoom, input_width=84)
        bg_fx_flow.add_field("Làm nhòe:", self.spn_bg_blur, input_width=84)
        bg_geom_lay.addWidget(bg_fx_flow)

        bg_speed_flow = FlowWidget()
        bg_speed_flow.add_field("Chậm min:", self.spn_slow_min, input_width=84)
        bg_speed_flow.add_field("Chậm max:", self.spn_slow_max, input_width=84)
        bg_geom_lay.addWidget(bg_speed_flow)
        bg_page_lay.addWidget(grp_bg_geom)

        grp_bg_color = QGroupBox("Chỉnh màu nền", bg_page)
        grp_bg_color.setStyleSheet("QGroupBox { font-size: 11px; font-weight: 600; }")
        bg_color_lay = QVBoxLayout(grp_bg_color)
        bg_color_lay.setContentsMargins(6, 6, 6, 6)
        bg_color_lay.setSpacing(6)
        from ui.color_grade_panel import ColorGradePanel
        self.bg_color_panel = ColorGradePanel(
            grp_bg_color,
            show_vignette=True,
            show_before_after=True,
            title="Màu sắc (Lumetri)",
        )
        self.bg_color_panel.changed.connect(self._on_bg_color_grade_changed)
        self.bg_color_panel.beforeAfterToggled.connect(self._on_bg_before_after_toggled)
        bg_color_lay.addWidget(self.bg_color_panel)
        bg_page_lay.addWidget(grp_bg_color)
        bg_page_lay.addStretch(1)

        bg_scroll.setWidget(bg_page)
        self._layer_scope_stack.addWidget(bg_scroll)

        # Page 1: Overlay Layers L1–L5 (Edit Sub / Edit Video)
        layers_host = QWidget(self._layer_scope_stack)
        layers_host_lay = QVBoxLayout(layers_host)
        layers_host_lay.setContentsMargins(0, 0, 0, 0)
        layers_host_lay.setSpacing(0)
        layers_host_lay.addWidget(self.layer_tab_widget)
        layers_host_lay.addWidget(self.video_tab_widget)
        self._layer_scope_stack.addWidget(layers_host)

        self._btn_scope_bg.clicked.connect(lambda: self._layer_scope_stack.setCurrentIndex(0))
        self._btn_scope_layers.clicked.connect(lambda: self._layer_scope_stack.setCurrentIndex(1))
        self._btn_scope_bg.setChecked(True)
        self._layer_scope_stack.setCurrentIndex(0)
        self._layer_scope_stack.currentChanged.connect(
            lambda idx: self._ensure_tab_theme(self._layer_scope_stack.widget(idx))
        )
        self.layer_tab_widget.currentChanged.connect(
            lambda idx: self._ensure_tab_theme(self.layer_tab_widget.widget(idx))
        )
        self.video_tab_widget.currentChanged.connect(
            lambda idx: self._ensure_tab_theme(self.video_tab_widget.widget(idx))
        )

        tab_layer_lay.addWidget(self._layer_scope_stack, 1)

        # Initially, show image layers, hide video layers
        self.layer_tab_widget.setVisible(True)
        self.video_tab_widget.setVisible(False)

        self.inspector_tab_widget.addTab(tab_layer, "Layer")

        # Tab 2: Export & System Settings (Scrollable)
        tab_export_scroll = QScrollArea()
        tab_export_scroll.setWidgetResizable(True)
        tab_export_scroll.setFrameShape(QFrame.Shape.NoFrame)
        tab_export_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tab_export_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tab_export_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 6px; background: transparent; border-radius: 3px; }"
            "QScrollBar::handle:vertical { background: #31343d; border-radius: 3px; min-height: 20px; }"
            "QScrollBar::handle:vertical:hover { background: #454954; }"
        )

        tab_export = QWidget()
        tab_export.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tab_export_lay = QVBoxLayout(tab_export)
        tab_export_lay.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        tab_export_lay.setContentsMargins(0, 2, 0, 2)
        tab_export_lay.setSpacing(6)

        # 1. Thư mục xuất video
        grp_output = QGroupBox("Thư mục xuất video", tab_export)
        grp_output.setStyleSheet("QGroupBox { font-size: 11px; font-weight: 600; }")
        out_lay = QVBoxLayout(grp_output)
        out_lay.setContentsMargins(6, 6, 6, 6)
        self.pick_output = FolderPicker("Xuất:", "Chọn thư mục xuất video", parent=grp_output)
        self.pick_output.btn.setText("Chọn")
        out_lay.addWidget(self.pick_output)
        tab_export_lay.addWidget(grp_output)

        # 2. Thông số xuất
        grp_render = QGroupBox("Thông số xuất", tab_export)
        grp_render.setStyleSheet("QGroupBox { font-size: 11px; font-weight: 600; }")
        r_lay = QVBoxLayout(grp_render)
        r_lay.setSpacing(4)
        r_lay.setContentsMargins(0, 6, 0, 6)

        # Target Resolution Dropdown
        res_lbl = QLabel("Độ phân giải:", grp_render)
        res_lbl.setStyleSheet("font-size: 11px; color: #9499a6; border: none;")
        r_lay.addWidget(res_lbl)
        
        self.cmb_resolution = QComboBox(grp_render)
        self.cmb_resolution.addItem("1280x720 (HD - 16:9)")
        self.cmb_resolution.addItem("1920x1080 (FullHD - 16:9)")
        self.cmb_resolution.addItem("720x1280 (Dọc - TikTok)")
        self.cmb_resolution.addItem("1080x1920 (Dọc FullHD)")
        self.cmb_resolution.currentIndexChanged.connect(self._on_resolution_changed)
        r_lay.addWidget(self.cmb_resolution)

        codec_lbl = QLabel("Codec xuất:", grp_render)
        codec_lbl.setStyleSheet("font-size: 11px; color: #9499a6; border: none;")
        r_lay.addWidget(codec_lbl)

        self.cmb_codec = QComboBox(grp_render)
        self._populate_codec_combo(None)
        self.cmb_codec.currentIndexChanged.connect(self._sync_codec_tooltip)
        self._sync_codec_tooltip()
        r_lay.addWidget(self.cmb_codec)
        self._start_hardware_codec_scan()

        # Group FPS & Concurrent in one compact 2-column row
        perf_row = QHBoxLayout()
        perf_row.setSpacing(8)

        fps_col = QVBoxLayout()
        fps_col.setSpacing(2)
        fps_lbl = QLabel("Khung hình (FPS):", grp_render)
        fps_lbl.setWordWrap(True)
        fps_lbl.setStyleSheet("font-size: 11px; color: #9499a6; border: none;")
        fps_col.addWidget(fps_lbl)

        self.cmb_fps = QComboBox(grp_render)
        self.cmb_fps.addItem("60 FPS", "60")
        self.cmb_fps.addItem("50 FPS", "50")
        self.cmb_fps.addItem("30 FPS", "30")
        self.cmb_fps.addItem("25 FPS", "25")
        self.cmb_fps.addItem("24 FPS", "24")
        self.cmb_fps.addItem("23.976 FPS", "24000/1001")
        self.cmb_fps.setCurrentIndex(2) # Default to 30 FPS
        fps_col.addWidget(self.cmb_fps)
        perf_row.addLayout(fps_col, 1)

        conc_col = QVBoxLayout()
        conc_col.setSpacing(2)
        concurrent_lbl = QLabel("Render song song:", grp_render)
        concurrent_lbl.setWordWrap(True)
        concurrent_lbl.setStyleSheet("font-size: 11px; color: #9499a6; border: none;")
        conc_col.addWidget(concurrent_lbl)

        self.spn_concurrent = QSpinBox(grp_render)
        self.spn_concurrent.setRange(1, 8)
        self.spn_concurrent.setProperty("spinDebugName", "export.concurrent")
        self.spn_concurrent.setValue(2)
        self.spn_concurrent.setSuffix(" luồng")
        conc_col.addWidget(self.spn_concurrent)
        perf_row.addLayout(conc_col, 1)

        r_lay.addLayout(perf_row)

        speed_lbl = QLabel("Tốc độ chậm của video nền:", grp_render)
        speed_lbl.setStyleSheet("font-size: 11px; color: #9499a6; border: none;")
        perf_flow = FlowWidget()
        perf_flow.add_field("FPS:", self.cmb_fps, input_width=78)
        perf_flow.add_field("Luồng:", self.spn_concurrent, input_width=78)
        r_lay.addWidget(perf_flow)

        self._prev_concurrent_before_ut = 2
        self.chk_ultra_turbo = QCheckBox("⚡ Ultra Turbo (1 luồng tối đa)", grp_render)
        self.chk_ultra_turbo.setStyleSheet(
            "QCheckBox { font-size: 11px; font-weight: 600; color: #f5c27b; padding: 2px 0; }"
        )
        self.chk_ultra_turbo.setToolTip(
            "Giải phóng 100% CPU"
            "duy nhất 1 tiến trình FFmpeg toàn máy dùng Ultra Turbo cùng lúc "
            "(máy có thể quạt mạnh và các app khác chậm hơn khi đang render)."
        )
        self.chk_ultra_turbo.toggled.connect(self._on_ultra_turbo_toggled)
        r_lay.addWidget(self.chk_ultra_turbo)

        for label in (fps_lbl, concurrent_lbl, speed_lbl):
            label.hide()
        tab_export_lay.addWidget(grp_render)

        # 3. Render controls
        grp_ctrl = QGroupBox("Tiến trình", tab_export)
        grp_ctrl.setStyleSheet("QGroupBox { font-size: 11px; font-weight: 600; }")
        ctrl_lay = QVBoxLayout(grp_ctrl)
        ctrl_lay.setSpacing(6)
        ctrl_lay.setContentsMargins(8, 8, 8, 8)

        self.progress_bar = QProgressBar(grp_ctrl)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(16)
        self.progress_bar.setStyleSheet(
            "QProgressBar { border: 1px solid #26282e; border-radius: 3px; "
            "background: #131417; text-align: center; font-size: 10px; color: #eceef2; }"
            "QProgressBar::chunk { background: #e5993e; border-radius: 2px; }"
        )
        ctrl_lay.addWidget(self.progress_bar)

        self.lbl_status = QLabel("Sẵn sàng", grp_ctrl)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("font-size: 11px; color: #9499a6; border: none;")
        ctrl_lay.addWidget(self.lbl_status)

        self.btn_render = QPushButton("Xuất video", grp_ctrl)
        self.btn_render.setIcon(get_icon("play", color="#111214", active_color="#111214", disabled_color="#636875", size=13))
        self.btn_render.setToolTip("Bắt đầu xuất video")
        self.btn_render.setFixedHeight(32)
        self.btn_render.setStyleSheet(
            "QPushButton { background: #e5993e; color: #111214; font-size: 12px; "
            "font-weight: 700; border-radius: 5px; border: 1px solid #e5993e; }"
            "QPushButton:hover { background: #f0a850; border-color: #f0a850; }"
            "QPushButton:disabled { background: #212328; border-color: #26282e; color: #636875; }"
        )
        self.btn_render.clicked.connect(self._start_render)
        ctrl_lay.addWidget(self.btn_render)

        btn_row = QGridLayout()
        btn_row.setHorizontalSpacing(6)
        btn_row.setVerticalSpacing(5)

        self.btn_pause = QPushButton("Tạm dừng", grp_ctrl)
        self.btn_pause.setIcon(get_icon("pause", color="#eceef2", active_color="#eceef2", disabled_color="#525660", size=12))
        self.btn_pause.setToolTip("Tạm dừng hoặc tiếp tục xuất video")
        self.btn_pause.setFixedHeight(26)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setStyleSheet(
            "QPushButton { background: #212328; color: #eceef2; font-size: 11px; "
            "font-weight: 600; border-radius: 4px; border: 1px solid #31343d; }"
            "QPushButton:hover { background: #2a2d34; border-color: #e5993e; }"
            "QPushButton:disabled { background: #16171a; color: #525660; border-color: #26282e; }"
        )
        self.btn_pause.clicked.connect(self._toggle_pause_render)
        btn_row.addWidget(self.btn_pause, 0, 0)

        self.btn_stop = QPushButton("Hủy render", grp_ctrl)
        self.btn_stop.setIcon(get_icon("stop", color="#ef8686", active_color="#ffffff", disabled_color="#525660", size=12))
        self.btn_stop.setToolTip("Hủy tiến trình xuất video đang chạy")
        self.btn_stop.setFixedHeight(26)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setStyleSheet(
            "QPushButton { background: rgba(217, 92, 92, 0.14); color: #ef8686; font-size: 11px; "
            "font-weight: 600; border-radius: 4px; border: 1px solid rgba(217, 92, 92, 0.40); }"
            "QPushButton:hover { background: #d95c5c; color: #ffffff; }"
            "QPushButton:disabled { background: #16171a; color: #525660; border-color: #26282e; }"
        )
        self.btn_stop.clicked.connect(self._stop_render)
        btn_row.addWidget(self.btn_stop, 0, 1)

        self.btn_export = QPushButton("Xuất JSON", grp_ctrl)
        self.btn_export.setIcon(get_icon("json", color="#9499a6", active_color="#eceef2", size=12))
        self.btn_export.setToolTip("Xuất cấu hình dự án ra JSON")
        self.btn_export.setFixedHeight(26)
        self.btn_export.setStyleSheet(
            "QPushButton { background: #212328; color: #eceef2; font-size: 11px; "
            "font-weight: 600; border-radius: 4px; border: 1px solid #31343d; }"
            "QPushButton:hover { background: #2a2d34; border-color: #454954; }"
        )
        self.btn_export.clicked.connect(self._export_json)
        btn_row.addWidget(self.btn_export, 1, 0, 1, 2)
        btn_row.setColumnStretch(0, 1)
        btn_row.setColumnStretch(1, 1)

        ctrl_lay.addLayout(btn_row)
        # Added below the scroll area so render controls remain pinned.

        # 4. FFmpeg log
        grp_log = CollapsibleSection("Nhật ký FFmpeg")
        log_lay = QVBoxLayout()
        log_lay.setContentsMargins(4, 4, 4, 4)
        
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMaximumBlockCount(100)
        self.log_text.setMinimumHeight(80)
        self.log_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.log_text.setStyleSheet(
            "background: #111214; color: #9499a6; font-family: 'IBM Plex Mono', 'Consolas', monospace; "
            "font-size: 10.5px; border-radius: 4px; border: 1px solid #26282e;"
        )
        log_lay.addWidget(self.log_text)
        
        self.btn_clear_log = QPushButton("Xóa log")
        self.btn_clear_log.setMinimumSize(72, 24)
        self.btn_clear_log.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.btn_clear_log.setStyleSheet("font-size: 10.5px; padding: 0 8px;")
        self.btn_clear_log.clicked.connect(self.log_text.clear)
        log_lay.addWidget(self.btn_clear_log)
        grp_log.body_layout.addLayout(log_lay)
        tab_export_lay.addWidget(grp_log)
        tab_export_lay.addStretch(1)

        for field in tab_export.findChildren((QSpinBox, QDoubleSpinBox, QLineEdit, QComboBox)):
            if (
                isinstance(field.parentWidget(), (StackedField, QAbstractSpinBox))
                or field.objectName().startswith("qt_spinbox_")
            ):
                continue
            field.setMinimumWidth(84)
            if isinstance(field, (QSpinBox, QDoubleSpinBox)):
                field.setMaximumWidth(110)
                field.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                field.setAlignment(Qt.AlignmentFlag.AlignRight)
            else:
                field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if isinstance(field, QComboBox):
                field.setSizeAdjustPolicy(
                    QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
                )
                field.setMinimumContentsLength(8)

        tab_export_scroll.setWidget(tab_export)
        tab_export_page = QWidget()
        tab_export_page_lay = QVBoxLayout(tab_export_page)
        tab_export_page_lay.setContentsMargins(0, 4, 0, 0)
        tab_export_page_lay.setSpacing(8)
        tab_export_page_lay.addWidget(tab_export_scroll, 1)
        tab_export_page_lay.addWidget(grp_ctrl, 0)
        self.inspector_tab_widget.addTab(tab_export_page, "Cài đặt xuất")

        lay.addWidget(self.inspector_tab_widget, 1)
        panel.setObjectName("RightInspectorPanel")
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        return panel

    # ------------------------------------------------------------------
    # Settings persistence
    # ------------------------------------------------------------------

    def _apply_saved_settings(self):
        s = self._settings
        self._apply_workspace_state(s)

    def _apply_workspace_state(self, s: dict):
        self._loading_state = True
        try:
            self._unchecked_audio_files = set(s.get("unchecked_audio_files", []))
            self._unchecked_video_files = set(s.get("unchecked_video_files", []))

            saved_bg_files = s.get("bg_files", [])
            if isinstance(saved_bg_files, list) and saved_bg_files:
                self.pick_bg.set_selected_files(saved_bg_files)
                self._log_debug(f"Restored {len(saved_bg_files)} saved background videos")
            else:
                self.pick_bg.set_value(s.get("bg_folder", ""))
            self.pick_output.set_value(s.get("output_folder", ""))

            # Restore Edit Video Folder paths and selected files
            self.pick_vid_src.set_value(s.get("vid_src_folder", ""))
            vid_src_files = s.get("vid_src_files", [])
            if isinstance(vid_src_files, list) and vid_src_files:
                self.pick_vid_src.set_selected_files(vid_src_files)
                self._log_debug(f"Restored {len(vid_src_files)} video source files")

            self.pick_vid_bg.set_value(s.get("vid_bg_folder", ""))
            vid_bg_files = s.get("vid_bg_files", [])
            if isinstance(vid_bg_files, list) and vid_bg_files:
                self.pick_vid_bg.set_selected_files(vid_bg_files)
                self._log_debug(f"Restored {len(vid_bg_files)} video background files")

            saved_audio_files = s.get("audio_files", [])
            if isinstance(saved_audio_files, list) and saved_audio_files:
                self.pick_audio.set_selected_files(saved_audio_files)
                self._log_debug(f"Restored {len(saved_audio_files)} saved audio files")

            saved_srt_files = s.get("srt_files", [])
            if isinstance(saved_srt_files, list) and saved_srt_files:
                self.pick_srt.set_selected_files(saved_srt_files)
                self._log_debug(f"Restored {len(saved_srt_files)} saved SRT files")

            # Load subtitle style from saved settings via sanitized SubtitleStylePreset.from_dict
            style_payload = dict(s)
            style_payload["name"] = "Restored"
            if "alignment" not in style_payload and "subtitle_alignment" in style_payload:
                style_payload["alignment"] = style_payload["subtitle_alignment"]
            if "bg_padding_x" not in style_payload and "outline_size" in style_payload:
                style_payload["bg_padding_x"] = style_payload["outline_size"]
            preset = SubtitleStylePreset.from_dict(style_payload)
            self.style_panel.load_from_style(preset)

            self.cmb_resolution.setCurrentIndex(s.get("resolution", 0))
            saved_conc = max(1, min(8, int(s.get("max_concurrent_renders", 2))))
            self._prev_concurrent_before_ut = saved_conc
            self.spn_concurrent.setValue(saved_conc)
            if hasattr(self, "chk_ultra_turbo"):
                ut_on = bool(s.get("ultra_turbo", False))
                self.chk_ultra_turbo.blockSignals(True)
                self.chk_ultra_turbo.setChecked(ut_on)
                self.chk_ultra_turbo.blockSignals(False)
                self._apply_ultra_turbo_ui_lock(ut_on)
            self.spn_slow_min.setValue(s.get("slow_min", 35.0))
            self.spn_slow_max.setValue(s.get("slow_max", 45.0))
            bg_zoom_val = float(s.get("bg_zoom", 100.0))
            self.spn_bg_zoom.setValue(bg_zoom_val)
            bg_blur_val = float(s.get("bg_blur", 0.0))
            self.spn_bg_blur.setValue(bg_blur_val)
            if hasattr(self, "bg_color_panel"):
                self.bg_color_panel.set_config(s.get("bg_color_grade"))

            # Tolerate legacy int-saved fps values (30) and the old "23" for 23.976.
            _fps_saved = str(s.get("fps", "30"))
            idx = self.cmb_fps.findData(_fps_saved)
            if idx < 0 and _fps_saved in ("23", "23.976"):
                idx = self.cmb_fps.findData("24000/1001")
            if idx < 0:
                idx = self.cmb_fps.findData(str(int(float(_fps_saved)))) if _fps_saved.replace(".", "").isdigit() else -1
            self.cmb_fps.setCurrentIndex(idx if idx >= 0 else 2)

            codec_val = s.get("codec", "hevc_nvenc")
            c_idx = self.cmb_codec.findData(codec_val)
            if c_idx >= 0:
                self.cmb_codec.setCurrentIndex(c_idx)
            elif self.cmb_codec.count() > 0:
                self.cmb_codec.setCurrentIndex(0)
            self._sync_codec_tooltip()

            self._load_presets()

            # Restore logo settings (5 layers)
            for idx, ctrl in enumerate(self.logo_layers):
                layer_num = idx + 1
                ctrl._loading = True
                try:
                    ctrl.chk_enabled.setChecked(s.get(f"logo_enabled_{layer_num}", False))

                    src_type = s.get(f"logo_source_type_{layer_num}", 2)  # Default to Static file
                    ctrl.cmb_source_type.setCurrentIndex(src_type)

                    path_val = s.get(f"logo_path_{layer_num}", "")
                    ctrl.edit_path.setText(path_val)

                    # Restore logo_position directly 1:1 from combobox index (0: Center, 1: BR, 2: BL, 3: TR, 4: TL)
                    ctrl.cmb_pos.blockSignals(True)
                    ctrl.cmb_pos.setCurrentIndex(s.get(f"logo_position_{layer_num}", 0))
                    ctrl.cmb_pos.blockSignals(False)

                    ctrl.spn_size.setValue(s.get(f"logo_size_{layer_num}", 100))
                    ctrl.spn_opacity.setValue(s.get(f"logo_opacity_{layer_num}", 90))

                    ctrl.spn_margin_t.setValue(s.get(f"logo_margin_t_{layer_num}", 20))
                    ctrl.spn_margin_b.setValue(s.get(f"logo_margin_b_{layer_num}", 20))
                    ctrl.spn_margin_l.setValue(s.get(f"logo_margin_l_{layer_num}", 20))
                    ctrl.spn_margin_r.setValue(s.get(f"logo_margin_r_{layer_num}", 20))

                    ctrl.spn_crop_t.setValue(s.get(f"logo_crop_t_{layer_num}", 0))
                    ctrl.spn_crop_b.setValue(s.get(f"logo_crop_b_{layer_num}", 0))
                    ctrl.spn_crop_l.setValue(s.get(f"logo_crop_l_{layer_num}", 0))
                    ctrl.spn_crop_r.setValue(s.get(f"logo_crop_r_{layer_num}", 0))
                    ctrl.set_crop_mode_checked(s.get(f"logo_crop_mode_{layer_num}", False))
                    ctrl.spn_speed.setValue(s.get(f"logo_speed_{layer_num}", 100))
                    ctrl.spn_blur.setValue(s.get(f"logo_blur_{layer_num}", 0.0))

                    ctrl.chk_chroma_enabled.setChecked(s.get(f"logo_chroma_enabled_{layer_num}", False))
                    ctrl.spn_chroma_sim.setValue(s.get(f"logo_chroma_sim_{layer_num}", 0.38))
                    ctrl.spn_chroma_blend.setValue(s.get(f"logo_chroma_blend_{layer_num}", 0.08))
                    ctrl.set_chroma_color(s.get(f"logo_chroma_color_{layer_num}", "#00FF00"))
                    ctrl.spn_chroma_spill.setValue(s.get(f"logo_chroma_spill_{layer_num}", 0.50))
                    ctrl.chroma_params_frame.setVisible(ctrl.chk_chroma_enabled.isChecked())

                    ctrl.chk_luma_enabled.setChecked(s.get(f"logo_luma_enabled_{layer_num}", False))
                    ctrl.spn_luma_threshold.setValue(s.get(f"logo_luma_threshold_{layer_num}", 0.10))
                    ctrl.spn_luma_tolerance.setValue(s.get(f"logo_luma_tolerance_{layer_num}", 0.05))
                    ctrl.spn_luma_softness.setValue(s.get(f"logo_luma_softness_{layer_num}", 0.05))
                    ctrl.luma_params_frame.setVisible(ctrl.chk_luma_enabled.isChecked())
                    ctrl.color_panel.set_config(s.get(f"logo_color_grade_{layer_num}"))
                    from core.video_processor import LayerMaskConfig
                    _lm = LayerMaskConfig.from_dict(s.get(f"logo_mask_{layer_num}"))
                    ctrl.chk_mask_enabled.setChecked(_lm.enabled)
                    ctrl.btn_mask_ellipse.setChecked(_lm.enabled and _lm.shape != "rect")
                    ctrl.btn_mask_rect.setChecked(_lm.enabled and _lm.shape == "rect")
                    ctrl.set_mask_geometry(_lm.cx, _lm.cy, _lm.rx, _lm.ry)
                    ctrl.spn_mask_feather.setValue(_lm.feather)
                    ctrl.spn_mask_opacity.setValue(_lm.mask_opacity)
                    ctrl.spn_mask_expansion.setValue(_lm.expansion)
                    ctrl.chk_mask_inverted.setChecked(_lm.inverted)
                    ctrl.mask_params_frame.setVisible(_lm.enabled)
                    ctrl.set_mask_mode_checked(False)
                finally:
                    ctrl._loading = False
                ctrl._update_speed_visibility()
                ctrl._refresh_section_badges()

            # Restore Edit Video layers (5 layers)
            for idx, widget in enumerate(self.video_layer_widgets):
                layer_num = idx + 1
                is_l1 = (layer_num == 1)
                widget._loading = True
                try:
                    widget.chk_enabled.setChecked(s.get(f"vlayer_enabled_{layer_num}", is_l1))
                    widget.cmb_source_type.setCurrentIndex(s.get(f"vlayer_source_type_{layer_num}", 0 if is_l1 else 1))
                    widget.edit_path.setText(s.get(f"vlayer_path_{layer_num}", ""))

                    widget.cmb_pos.blockSignals(True)
                    widget.cmb_pos.setCurrentIndex(s.get(f"vlayer_position_{layer_num}", 0))
                    widget.cmb_pos.blockSignals(False)

                    widget.spn_size.setValue(s.get(f"vlayer_size_{layer_num}", 100))
                    widget.spn_opacity.setValue(s.get(f"vlayer_opacity_{layer_num}", 100))

                    widget.spn_margin_t.setValue(s.get(f"vlayer_margin_t_{layer_num}", 0))
                    widget.spn_margin_b.setValue(s.get(f"vlayer_margin_b_{layer_num}", 0))
                    widget.spn_margin_l.setValue(s.get(f"vlayer_margin_l_{layer_num}", 0))
                    widget.spn_margin_r.setValue(s.get(f"vlayer_margin_r_{layer_num}", 0))

                    widget.spn_crop_t.setValue(s.get(f"vlayer_crop_t_{layer_num}", 0))
                    widget.spn_crop_b.setValue(s.get(f"vlayer_crop_b_{layer_num}", 0))
                    widget.spn_crop_l.setValue(s.get(f"vlayer_crop_l_{layer_num}", 0))
                    widget.spn_crop_r.setValue(s.get(f"vlayer_crop_r_{layer_num}", 0))
                    widget.set_crop_mode_checked(s.get(f"vlayer_crop_mode_{layer_num}", False))
                    widget.spn_speed.setValue(s.get(f"vlayer_speed_{layer_num}", 100))
                    widget.spn_blur.setValue(s.get(f"vlayer_blur_{layer_num}", 0.0))

                    widget.chk_chroma_enabled.setChecked(s.get(f"vlayer_chroma_enabled_{layer_num}", False))
                    widget.spn_chroma_sim.setValue(s.get(f"vlayer_chroma_sim_{layer_num}", 0.38))
                    widget.spn_chroma_blend.setValue(s.get(f"vlayer_chroma_blend_{layer_num}", 0.08))
                    widget.set_chroma_color(s.get(f"vlayer_chroma_color_{layer_num}", "#00FF00"))
                    widget.spn_chroma_spill.setValue(s.get(f"vlayer_chroma_spill_{layer_num}", 0.50))
                    widget.chroma_params_frame.setVisible(widget.chk_chroma_enabled.isChecked())

                    widget.chk_luma_enabled.setChecked(s.get(f"vlayer_luma_enabled_{layer_num}", False))
                    widget.spn_luma_threshold.setValue(s.get(f"vlayer_luma_threshold_{layer_num}", 0.10))
                    widget.spn_luma_tolerance.setValue(s.get(f"vlayer_luma_tolerance_{layer_num}", 0.05))
                    widget.spn_luma_softness.setValue(s.get(f"vlayer_luma_softness_{layer_num}", 0.05))
                    widget.luma_params_frame.setVisible(widget.chk_luma_enabled.isChecked())
                    widget.color_panel.set_config(s.get(f"vlayer_color_grade_{layer_num}"))
                    from core.video_processor import LayerMaskConfig
                    _vm = LayerMaskConfig.from_dict(s.get(f"vlayer_mask_{layer_num}"))
                    widget.chk_mask_enabled.setChecked(_vm.enabled)
                    widget.btn_mask_ellipse.setChecked(_vm.enabled and _vm.shape != "rect")
                    widget.btn_mask_rect.setChecked(_vm.enabled and _vm.shape == "rect")
                    widget.set_mask_geometry(_vm.cx, _vm.cy, _vm.rx, _vm.ry)
                    widget.spn_mask_feather.setValue(_vm.feather)
                    widget.spn_mask_opacity.setValue(_vm.mask_opacity)
                    widget.spn_mask_expansion.setValue(_vm.expansion)
                    widget.chk_mask_inverted.setChecked(_vm.inverted)
                    widget.mask_params_frame.setVisible(_vm.enabled)
                    widget.set_mask_mode_checked(False)
                finally:
                    widget._loading = False
                widget._update_speed_visibility()
                widget._refresh_section_badges()

            # Restore active mode tab
            active_tab_mode = s.get("active_tab_mode", "sub")
            if active_tab_mode == "video":
                self._on_mode_video_clicked()
            else:
                self._on_mode_sub_clicked()

            # Restore active presets and layer tabs (block signals so customized style isn't overwritten)
            active_preset_name = s.get("active_preset_name", "")
            if active_preset_name:
                idx = self.cmb_preset.findText(active_preset_name)
                if idx >= 0:
                    self.cmb_preset.blockSignals(True)
                    self.cmb_preset.setCurrentIndex(idx)
                    self.cmb_preset.blockSignals(False)

            if hasattr(self, "layer_tab_widget"):
                self.layer_tab_widget.setCurrentIndex(0)
            if hasattr(self, "video_tab_widget"):
                self.video_tab_widget.setCurrentIndex(0)
            if hasattr(self, "inspector_tab_widget"):
                self.inspector_tab_widget.setCurrentIndex(1 if active_tab_mode == "video" else 0)

            # setCurrentIndex is a no-op when the index is unchanged, so sync each
            # preview's crop-edit state to the active layer's restored toggle here.
            if hasattr(self, "video_layout_preview") and self.video_layer_widgets:
                _vi = self.video_tab_widget.currentIndex()
                if 0 <= _vi < len(self.video_layer_widgets):
                    self.video_layout_preview.set_crop_mode(self.video_layer_widgets[_vi].btn_crop_mode.isChecked())
                    if hasattr(self.video_layout_preview, "set_mask_mode"):
                        self.video_layout_preview.set_mask_mode(False)
            if hasattr(self, "preview_widget") and self.logo_layers:
                _li = self.layer_tab_widget.currentIndex()
                if 0 <= _li < len(self.logo_layers) and hasattr(self.preview_widget, "set_crop_mode"):
                    self.preview_widget.set_crop_mode(self.logo_layers[_li].btn_crop_mode.isChecked())
                    if hasattr(self.preview_widget, "set_mask_mode"):
                        self.preview_widget.set_mask_mode(False)

            # Auto-scan if files already set
            if self.pick_audio.selected_files() and self.pick_srt.selected_files():
                self._scan_pairs()

            # Restore selected rows in tables
            selected_audio_row = s.get("selected_audio_row", -1)
            if selected_audio_row >= 0 and selected_audio_row < self.pair_table.rowCount():
                self.pair_table.selectRow(selected_audio_row)

            selected_video_row = s.get("selected_video_row", -1)
            if selected_video_row >= 0 and selected_video_row < self.vid_batch_table.rowCount():
                self.vid_batch_table.selectRow(selected_video_row)
        finally:
            self._loading_state = False

        # One consolidated preview refresh after bulk restore (no spurious save timer)
        saved_active_preset = self._active_preset
        self._on_style_changed(self.style_panel.get_style())
        self._active_preset = saved_active_preset
        self._on_bg_zoom_changed(self.spn_bg_zoom.value(), save=False)
        self._on_bg_blur_changed(self.spn_bg_blur.value(), save=False)
        self._on_bg_color_grade_changed(save=False)
        self._update_logo_preview_frames(save=False)
        self._on_video_layer_changed(save=False)
        self._on_resolution_changed()

    def _auto_export_json(self):
        if not self._pairs:
            return
        data = {
            "folders": {
                "bg_folder": self.pick_bg.value(),
                "bg_files": self.pick_bg.selected_files(),
                "audio_files": self.pick_audio.selected_files(),
                "srt_files": self.pick_srt.selected_files(),
                "output_folder": self.pick_output.value(),
            },
            "subtitle": self.style_panel.get_style().to_dict(),
            "render": {
                "codec": self.cmb_codec.currentData() or CODECS[0][1],
                "slow_min": self.spn_slow_min.value(),
                "slow_max": self.spn_slow_max.value(),
                "bg_zoom": self.spn_bg_zoom.value(),
                "bg_blur": self.spn_bg_blur.value(),
                "bg_color_grade": self.bg_color_panel.get_config().to_dict() if hasattr(self, "bg_color_panel") else None,
            },
            "pairs": [
                {
                    "index": p.index,
                    "audio": p.audio_path,
                    "srt": p.srt_path,
                    "matched": p.matched,
                    "error": p.error,
                }
                for p in self._pairs
            ],
        }
        try:
            with open(EXPORT_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _serialize_workspace_state(self) -> dict:
        style = self.style_panel.get_style()
        settings_dict = {
            "bg_folder": self.pick_bg.value(),
            "bg_files": self.pick_bg.selected_files(),
            "audio_files": self.pick_audio.selected_files(),
            "srt_files": self.pick_srt.selected_files(),
            "output_folder": self.pick_output.value(),
            "vid_src_folder": self.pick_vid_src.value(),
            "vid_src_files": self.pick_vid_src.selected_files(),
            "vid_bg_folder": self.pick_vid_bg.value(),
            "vid_bg_files": self.pick_vid_bg.selected_files(),
            "font_name": style.font_name,
            "font_size": style.font_size,
            "font_bold": style.font_bold,
            "font_italic": style.font_italic,
            "font_color": style.font_color,
            "stroke_color": style.stroke_color,
            "stroke_width": style.stroke_width,
            "stroke_enabled": style.stroke_enabled,
            "bg_color": style.bg_color,
            "bg_opacity": style.bg_opacity,
            "bg_padding_x": style.bg_padding_x,
            "bg_padding_y": style.bg_padding_y,
            "bg_corner_radius": style.bg_corner_radius,
            "bg_enabled": style.bg_enabled,
            "shadow_color": style.shadow_color,
            "shadow_opacity": style.shadow_opacity,
            "shadow_angle": style.shadow_angle,
            "shadow_distance": style.shadow_distance,
            "shadow_blur": style.shadow_blur,
            "shadow_enabled": style.shadow_enabled,
            "outline_size": style.bg_padding_x,  # legacy alias
            "margin_v": style.margin_v,
            "margin_l": style.margin_l,
            "margin_r": style.margin_r,
            "one_word_enabled": style.one_word_enabled,
            "one_word_max_words": style.one_word_max_words,
            "one_word_uppercase": style.one_word_uppercase,
            "one_word_strip_punct": style.one_word_strip_punct,
            "one_word_audio_sync": style.one_word_audio_sync,
            "word_caption_mode": style.word_caption_mode,
            "word_group_max_words": style.word_group_max_words,
            "word_highlight_color": style.word_highlight_color,
            "word_highlight_bg_enabled": style.word_highlight_bg_enabled,
            "word_highlight_bg_color": style.word_highlight_bg_color,
            "word_dim_unspoken": style.word_dim_unspoken,
            "word_highlight_latest": style.word_highlight_latest,
            "word_accumulate_fixed_pos": style.word_accumulate_fixed_pos,
            "resolution": self.cmb_resolution.currentIndex(),
            "slow_min": self.spn_slow_min.value(),
            "slow_max": self.spn_slow_max.value(),
            "bg_zoom": self.spn_bg_zoom.value(),
            "bg_blur": self.spn_bg_blur.value(),
            "bg_color_grade": self.bg_color_panel.get_config().to_dict() if hasattr(self, "bg_color_panel") else None,
            "codec": self.cmb_codec.currentData() or CODECS[0][1],
            "fps": self.cmb_fps.currentData(),
            "use_gpu": True,
            "subtitle_alignment": style.alignment,
            "max_concurrent_renders": (
                self._prev_concurrent_before_ut
                if (hasattr(self, "chk_ultra_turbo") and self.chk_ultra_turbo.isChecked())
                else self.spn_concurrent.value()
            ),
            "ultra_turbo": bool(self.chk_ultra_turbo.isChecked()) if hasattr(self, "chk_ultra_turbo") else False,
        }

        # Save logo settings (5 layers)
        for idx, ctrl in enumerate(self.logo_layers):
            layer_num = idx + 1
            cfg_obj = ctrl.get_config()
            settings_dict[f"logo_enabled_{layer_num}"] = cfg_obj.enabled
            settings_dict[f"logo_source_type_{layer_num}"] = ctrl.cmb_source_type.currentIndex()
            settings_dict[f"logo_path_{layer_num}"] = ctrl.edit_path.text()
            settings_dict[f"logo_position_{layer_num}"] = ctrl.cmb_pos.currentIndex()
            settings_dict[f"logo_size_{layer_num}"] = cfg_obj.size
            settings_dict[f"logo_opacity_{layer_num}"] = int(cfg_obj.opacity * 100)
            settings_dict[f"logo_margin_t_{layer_num}"] = cfg_obj.margin_t
            settings_dict[f"logo_margin_b_{layer_num}"] = cfg_obj.margin_b
            settings_dict[f"logo_margin_l_{layer_num}"] = cfg_obj.margin_l
            settings_dict[f"logo_margin_r_{layer_num}"] = cfg_obj.margin_r
            settings_dict[f"logo_crop_t_{layer_num}"] = cfg_obj.crop_t
            settings_dict[f"logo_crop_b_{layer_num}"] = cfg_obj.crop_b
            settings_dict[f"logo_crop_l_{layer_num}"] = cfg_obj.crop_l
            settings_dict[f"logo_crop_r_{layer_num}"] = cfg_obj.crop_r
            settings_dict[f"logo_crop_mode_{layer_num}"] = ctrl.btn_crop_mode.isChecked()
            settings_dict[f"logo_speed_{layer_num}"] = ctrl.spn_speed.value()
            settings_dict[f"logo_blur_{layer_num}"] = ctrl.spn_blur.value()
            settings_dict[f"logo_chroma_enabled_{layer_num}"] = ctrl.chk_chroma_enabled.isChecked()
            settings_dict[f"logo_chroma_sim_{layer_num}"] = ctrl.spn_chroma_sim.value()
            settings_dict[f"logo_chroma_blend_{layer_num}"] = ctrl.spn_chroma_blend.value()
            settings_dict[f"logo_chroma_color_{layer_num}"] = ctrl.chroma_key_color
            settings_dict[f"logo_chroma_spill_{layer_num}"] = ctrl.spn_chroma_spill.value()
            settings_dict[f"logo_luma_enabled_{layer_num}"] = ctrl.chk_luma_enabled.isChecked()
            settings_dict[f"logo_luma_threshold_{layer_num}"] = ctrl.spn_luma_threshold.value()
            settings_dict[f"logo_luma_tolerance_{layer_num}"] = ctrl.spn_luma_tolerance.value()
            settings_dict[f"logo_luma_softness_{layer_num}"] = ctrl.spn_luma_softness.value()
            settings_dict[f"logo_color_grade_{layer_num}"] = ctrl.color_panel.get_config().to_dict()
            settings_dict[f"logo_mask_{layer_num}"] = cfg_obj.mask.to_dict() if cfg_obj.mask else {}

        # Save Edit Video layers (5 layers)
        for idx, widget in enumerate(self.video_layer_widgets):
            layer_num = idx + 1
            cfg_obj = widget.get_config()
            settings_dict[f"vlayer_enabled_{layer_num}"] = cfg_obj.enabled
            settings_dict[f"vlayer_source_type_{layer_num}"] = widget.cmb_source_type.currentIndex()
            settings_dict[f"vlayer_path_{layer_num}"] = widget.edit_path.text()
            settings_dict[f"vlayer_position_{layer_num}"] = widget.cmb_pos.currentIndex()
            settings_dict[f"vlayer_size_{layer_num}"] = cfg_obj.size
            settings_dict[f"vlayer_opacity_{layer_num}"] = int(cfg_obj.opacity * 100)
            settings_dict[f"vlayer_margin_t_{layer_num}"] = cfg_obj.margin_t
            settings_dict[f"vlayer_margin_b_{layer_num}"] = cfg_obj.margin_b
            settings_dict[f"vlayer_margin_l_{layer_num}"] = cfg_obj.margin_l
            settings_dict[f"vlayer_margin_r_{layer_num}"] = cfg_obj.margin_r
            settings_dict[f"vlayer_crop_t_{layer_num}"] = cfg_obj.crop_t
            settings_dict[f"vlayer_crop_b_{layer_num}"] = cfg_obj.crop_b
            settings_dict[f"vlayer_crop_l_{layer_num}"] = cfg_obj.crop_l
            settings_dict[f"vlayer_crop_r_{layer_num}"] = cfg_obj.crop_r
            settings_dict[f"vlayer_crop_mode_{layer_num}"] = widget.btn_crop_mode.isChecked()
            settings_dict[f"vlayer_speed_{layer_num}"] = widget.spn_speed.value()
            settings_dict[f"vlayer_blur_{layer_num}"] = widget.spn_blur.value()
            settings_dict[f"vlayer_chroma_enabled_{layer_num}"] = widget.chk_chroma_enabled.isChecked()
            settings_dict[f"vlayer_chroma_sim_{layer_num}"] = widget.spn_chroma_sim.value()
            settings_dict[f"vlayer_chroma_blend_{layer_num}"] = widget.spn_chroma_blend.value()
            settings_dict[f"vlayer_chroma_color_{layer_num}"] = widget.chroma_key_color
            settings_dict[f"vlayer_chroma_spill_{layer_num}"] = widget.spn_chroma_spill.value()
            settings_dict[f"vlayer_luma_enabled_{layer_num}"] = widget.chk_luma_enabled.isChecked()
            settings_dict[f"vlayer_luma_threshold_{layer_num}"] = widget.spn_luma_threshold.value()
            settings_dict[f"vlayer_luma_tolerance_{layer_num}"] = widget.spn_luma_tolerance.value()
            settings_dict[f"vlayer_luma_softness_{layer_num}"] = widget.spn_luma_softness.value()
            settings_dict[f"vlayer_color_grade_{layer_num}"] = widget.color_panel.get_config().to_dict()
            settings_dict[f"vlayer_mask_{layer_num}"] = cfg_obj.mask.to_dict() if cfg_obj.mask else {}

        # Collect unchecked audio files from pair_table
        unchecked_audio_files = []
        for row in range(self.pair_table.rowCount()):
            item = self.pair_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Unchecked:
                path = item.data(Qt.ItemDataRole.UserRole)
                if path:
                    unchecked_audio_files.append(path)
                    
        # Collect unchecked video files from vid_batch_table
        unchecked_video_files = []
        for row in range(self.vid_batch_table.rowCount()):
            item = self.vid_batch_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Unchecked:
                path = item.data(Qt.ItemDataRole.UserRole)
                if path:
                    unchecked_video_files.append(path)

        settings_dict["unchecked_audio_files"] = unchecked_audio_files
        settings_dict["unchecked_video_files"] = unchecked_video_files
        settings_dict["active_tab_mode"] = "video" if self.btn_tab_video.isChecked() else "sub"
        settings_dict["active_preset_name"] = self.cmb_preset.currentText()
        settings_dict["selected_audio_row"] = self.pair_table.currentRow()
        settings_dict["selected_video_row"] = self.vid_batch_table.currentRow()
        settings_dict["active_logo_tab"] = self.layer_tab_widget.currentIndex() if hasattr(self, "layer_tab_widget") else 0
        settings_dict["active_video_tab"] = self.video_tab_widget.currentIndex() if hasattr(self, "video_tab_widget") else 0
        settings_dict["active_inspector_tab"] = self.inspector_tab_widget.currentIndex() if hasattr(self, "inspector_tab_widget") else 0

        # Legacy fallback
        if self.logo_layers:
            layer1 = self.logo_layers[0].get_config()
            settings_dict["logo_path"] = layer1.path
            settings_dict["logo_files"] = [layer1.path] if layer1.path else []
            settings_dict["logo_position"] = layer1.position
            settings_dict["logo_size"] = layer1.size
            settings_dict["logo_opacity"] = int(layer1.opacity * 100)

        return settings_dict

    def _save_settings(self):
        settings_dict = self._serialize_workspace_state()
        # Remove per-layer configurations and temporary project paths from global settings.json
        keys_to_remove = [k for k in settings_dict if k.startswith("vlayer_") or k.startswith("logo_")]
        project_keys = [
            "audio_files", "srt_files", "vid_src_files", "vid_bg_files",
            "unchecked_audio_files", "unchecked_video_files",
            "bg_folder", "audio_folder", "srt_folder", "output_folder",
            "vid_src_folder", "vid_bg_folder", "vid_output_folder",
            "selected_audio_row", "selected_video_row", "bg_files",
            "logo_path", "logo_files"
        ]
        for key in project_keys + keys_to_remove:
            settings_dict.pop(key, None)

        settings_dict["ui_theme"] = str(getattr(self, "_ui_theme", "dark") or "dark")
        settings_dict["auto_check_updates"] = bool(getattr(self, "_auto_check_updates", True))
        settings_dict["update_last_check_ts"] = int(getattr(self, "_update_last_check_ts", 0) or 0)
        settings_dict["update_skipped_version"] = str(getattr(self, "_update_skipped_version", "") or "")

        cfg.save(settings_dict)
        self._auto_export_json()

    def _save_project_file(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Lưu dự án", "", "EncoMie Project files (*.emie);;JSON files (*.json)"
        )
        if not path:
            return
        state = self._serialize_workspace_state()
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            self._log_debug(f"Saved project file to {path}")
            QMessageBox.information(self, "Lưu dự án", "Đã lưu dự án thành công!")
        except Exception as e:
            self._log_debug(f"Failed to save project file: {e}")
            QMessageBox.critical(self, "Lỗi", f"Không thể lưu dự án: {e}")

    def _load_project_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Mở dự án", "", "EncoMie Project files (*.emie);;JSON files (*.json)"
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                state = json.load(f)
            self._apply_workspace_state(state)
            self._log_debug(f"Loaded project file from {path}")
            QMessageBox.information(self, "Mở dự án", "Đã tải dự án thành công!")
        except Exception as e:
            self._log_debug(f"Failed to load project file: {e}")
            QMessageBox.critical(self, "Lỗi", f"Không thể mở dự án: {e}")

    def _export_json(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Xuất lựa chọn ra JSON", "selections.json",
            "JSON files (*.json)"
        )
        if not path:
            return

        matched_pairs = [
            {
                "index": p.index,
                "audio": p.audio_path,
                "srt": p.srt_path,
                "matched": p.matched,
                "error": p.error,
            }
            for p in self._pairs
        ]

        data = {
            "folders": {
                "bg_folder": self.pick_bg.value(),
                "bg_files": self.pick_bg.selected_files(),
                "audio_files": self.pick_audio.selected_files(),
                "srt_files": self.pick_srt.selected_files(),
                "output_folder": self.pick_output.value(),
            },
            "subtitle": self.style_panel.get_style().to_dict(),
            "render": {
                "codec": self.cmb_codec.currentData() or CODECS[0][1],
                "slow_min": self.spn_slow_min.value(),
                "slow_max": self.spn_slow_max.value(),
                "bg_zoom": self.spn_bg_zoom.value(),
                "bg_blur": self.spn_bg_blur.value(),
                "bg_color_grade": self.bg_color_panel.get_config().to_dict() if hasattr(self, "bg_color_panel") else None,
            },
            "pairs": matched_pairs,
        }

        try:
            import json
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self.statusBar().showMessage(f"Đã xuất ra {path}", 5000)
            self._log(f"📤 Đã xuất lựa chọn ra {path}")
        except Exception as e:
            QMessageBox.critical(self, "Lỗi xuất JSON", str(e))

    # ------------------------------------------------------------------
    # Logic
    # ------------------------------------------------------------------

    def _check_deps(self):
        task = _DepsCheckTask()
        task.signals.done.connect(self._on_deps_checked)
        self._bg_pool.start(task)

    def _on_deps_checked(self, has_ffmpeg: bool, has_ffprobe: bool):
        if getattr(self, "_closing", False):
            return
        issues = []
        if not has_ffmpeg:
            issues.append("• FFmpeg không tìm thấy — hãy cài FFmpeg và thêm vào PATH")
        if not has_ffprobe:
            issues.append("• FFprobe không tìm thấy — thường đi kèm FFmpeg")
        if issues:
            QMessageBox.warning(self, "Thiếu phụ thuộc", "\n".join(issues))

    def _on_file_selection_change(self, _value):
        if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
            self._stop_one_word_preview()
        self._log_debug(
            f"File selection changed | bg={len(self.pick_bg.selected_files())} | media={len(self.pick_audio.selected_files())} | srt={len(self.pick_srt.selected_files())}"
        )
        if self.pick_audio.selected_files() and self.pick_srt.selected_files():
            self._scan_pairs()

    def _scan_pairs(self):
        media_files = self.pick_audio.selected_files()
        srt_files = self.pick_srt.selected_files()
        self._log_debug(f"Scanning pairs | media_files={len(media_files)} | srt_files={len(srt_files)}")
        if not media_files or not srt_files:
            self._log_debug("Scan skipped because media or srt list is empty")
            return

        self.lbl_pair_summary.setText("Đang quét…")
        try:
            pairs = build_pairs(media_files, srt_files)
            self._log_debug(f"Built {len(pairs)} pairs successfully")
            self._on_pairs_ready(pairs)
        except Exception as e:
            self._log_debug(f"Pair scan failed: {e}")
            self.lbl_pair_summary.setText(f"Lỗi: {e}")

    def _on_pairs_ready(self, pairs: list[FilePair]):
        self._pairs = pairs
        unchecked_audios = getattr(self, "_unchecked_audio_files", set())
        self.pair_table.load_pairs(pairs, unchecked_audios)
        
        total = len(pairs)
        matched_clean = sum(1 for p in pairs if p.matched and not p.error)
        mismatched = sum(1 for p in pairs if p.matched and p.error == "Lệch file")
        missing = sum(1 for p in pairs if not p.matched)

        summary = f"Tìm thấy {total} file  —  {matched_clean} khớp ✓"
        if mismatched:
            summary += f"  —  {mismatched} lệch file ⚠️"
        if missing:
            summary += f"  —  {missing} thiếu tệp ✗"

        self._log_debug(f"Pair summary: {summary}")
        self.lbl_pair_summary.setText(summary)
        self._auto_export_json()

        # Automatically select the first row to trigger the preview
        if total > 0:
            self.pair_table.selectRow(0)

    # ------------------------------------------------------------------
    # Subtitle editor integration (Phase 1 + Phase 4)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Preset management (Phase 3)
    # ------------------------------------------------------------------

    def _load_presets(self):
        """Load style presets into the combo box."""
        self._presets = StylePresetService.load_all()
        self.cmb_preset.blockSignals(True)
        self.cmb_preset.clear()
        for p in self._presets:
            self.cmb_preset.addItem(p.name)
        self.cmb_preset.blockSignals(False)

    def _on_preset_changed(self, index: int):
        """Apply selected preset to the style panel."""
        if index < 0 or index >= len(self._presets):
            return
        preset = self._presets[index]
        self.style_panel.load_from_style(preset)
        if hasattr(self.style_panel, "_cmb_preset"):
            self.style_panel._cmb_preset.setCurrentText(preset.name)
        self._active_preset = preset

    def _on_delete_preset_inline(self):
        """Delete current preset from both editor and main preset list."""
        name = self.style_panel._cmb_preset.currentText()
        if not name:
            return
        if name in self.style_panel.PRESETS_BUILTIN:
            QMessageBox.information(
                self, "Xóa preset",
                "Preset mặc định không thể xóa."
            )
            return
        self.style_panel._delete_preset()
        idx = self.cmb_preset.findText(name)
        if idx >= 0:
            self.cmb_preset.removeItem(idx)

    def _on_reset_defaults_inline(self):
        """Reset current preset back to built-in default."""
        self.style_panel._reset_defaults()
        self.cmb_preset.setCurrentText("Classic")
        if hasattr(self.style_panel, "_on_changed"):
            self.style_panel._on_changed()

    def _on_save_preset(self):
        """Save current style as a new preset."""
        from PyQt6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(
            self, "Luu Preset Style", "Ten preset moi:",
            text=self.style_panel.get_style().name
        )
        if not ok or not name.strip():
            return
        from dataclasses import replace as _dc_replace
        style = self.style_panel.get_style()
        preset = _dc_replace(style, name=name.strip())
        self._presets = StylePresetService.add_preset(preset)
        self.cmb_preset.addItem(name.strip())
        self.cmb_preset.setCurrentIndex(self.cmb_preset.count() - 1)

    # ------------------------------------------------------------------
    # Render config
    # ------------------------------------------------------------------

    def _build_config(self) -> RenderConfig:
        codec_val = self.cmb_codec.currentData() or CODECS[0][1]
        res_val = self.cmb_resolution.currentText().split(" ")[0]
        fps_val = str(self.cmb_fps.currentData() or "30")
        
        if self.btn_tab_video.isChecked():
            # Edit Video mode configurations
            configs = []
            for ctrl in self.video_layer_widgets:
                configs.append(ctrl.get_config())
                
            return RenderConfig(
                bg_folder="",
                bg_videos=self.pick_vid_bg.selected_files(),
                audio_folder="",
                srt_folder="",
                output_folder=self.pick_output.value(),
                subtitle_style=SubtitleStyle(font_size=0, stroke_enabled=False, bg_enabled=False),
                slow_min=self.spn_slow_min.value(),
                slow_max=self.spn_slow_max.value(),
                bg_zoom=self.spn_bg_zoom.value(),
                bg_blur=self.spn_bg_blur.value(),
                bg_color_grade=self.bg_color_panel.get_config() if hasattr(self, "bg_color_panel") else None,
                codec=codec_val,
                use_gpu=any(t in codec_val for t in ("nvenc", "_qsv", "_amf")),
                logo_path=None,
                layers=configs,
                resolution=res_val,
                fps=fps_val,
                max_concurrent_renders=(
                    1 if (hasattr(self, "chk_ultra_turbo") and self.chk_ultra_turbo.isChecked())
                    else self.spn_concurrent.value()
                ),
                ultra_turbo=bool(self.chk_ultra_turbo.isChecked()) if hasattr(self, "chk_ultra_turbo") else False,
            )
        else:
            preset = self.style_panel.get_style()
            style = SubtitleStyle.from_preset(preset)
            
            configs = []
            for ctrl in self.logo_layers:
                configs.append(ctrl.get_config())
                
            layer1 = configs[0] if configs else None
            
            return RenderConfig(
                bg_folder=self.pick_bg.value(),
                bg_videos=self.pick_bg.selected_files(),
                audio_folder=self.pick_audio.value(),
                srt_folder=self.pick_srt.value(),
                output_folder=self.pick_output.value(),
                subtitle_style=style,
                slow_min=self.spn_slow_min.value(),
                slow_max=self.spn_slow_max.value(),
                bg_zoom=self.spn_bg_zoom.value(),
                bg_blur=self.spn_bg_blur.value(),
                bg_color_grade=self.bg_color_panel.get_config() if hasattr(self, "bg_color_panel") else None,
                codec=codec_val,
                use_gpu=any(t in codec_val for t in ("nvenc", "_qsv", "_amf")),
                logo_path=layer1.path if (layer1 and layer1.enabled) else None,
                logo_position=layer1.position if layer1 else 0,
                logo_size=layer1.size if layer1 else 100,
                logo_opacity=layer1.opacity if layer1 else 0.8,
                layers=configs,
                resolution=res_val,
                fps=fps_val,
                max_concurrent_renders=(
                    1 if (hasattr(self, "chk_ultra_turbo") and self.chk_ultra_turbo.isChecked())
                    else self.spn_concurrent.value()
                ),
                ultra_turbo=bool(self.chk_ultra_turbo.isChecked()) if hasattr(self, "chk_ultra_turbo") else False,
            )

    def _apply_ultra_turbo_ui_lock(self, enabled: bool) -> None:
        """Lock concurrency spinbox to 1 when Ultra Turbo is active; restore previous value when off."""
        if not hasattr(self, "spn_concurrent"):
            return
        if enabled:
            if self.spn_concurrent.isEnabled():
                self._prev_concurrent_before_ut = self.spn_concurrent.value()
            self.spn_concurrent.blockSignals(True)
            self.spn_concurrent.setValue(1)
            self.spn_concurrent.blockSignals(False)
            self.spn_concurrent.setEnabled(False)
            self.spn_concurrent.setToolTip("Ultra Turbo khóa cứng 1 luồng duy nhất để dồn 100% tài nguyên.")
        else:
            self.spn_concurrent.setEnabled(True)
            prev = max(1, min(8, int(getattr(self, "_prev_concurrent_before_ut", 2) or 2)))
            self.spn_concurrent.blockSignals(True)
            self.spn_concurrent.setValue(prev)
            self.spn_concurrent.blockSignals(False)
            self.spn_concurrent.setToolTip("")

    def _on_ultra_turbo_toggled(self, checked: bool) -> None:
        if checked and not getattr(self, "_loading_state", False):
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Cảnh Báo Chế Độ ⚡ Ultra Turbo")
            box.setText("<b>Bật chế độ ⚡ Ultra Turbo (Tốc độ tối đa)?</b>")
            box.setInformativeText(
                "• Mở khóa <b>100% CPU</b> "
                "• Khóa cứng <b>1 luồng</b> và chỉ duy nhất <b>1 tiến trình FFmpeg toàn máy</b> được dùng Ultra Turbo cùng lúc.<br><br>"
                "<b>⚠️ Lưu ý:</b> Nhiệt độ CPU/GPU sẽ tăng cao, quạt quay mạnh (đặc biệt trên laptop mỏng) "
                "và các ứng dụng chạy song song (trình duyệt, OBS, họp online...) có thể bị chậm hoặc giật trong lúc render."
            )
            btn_ok = box.addButton("⚡ Bật Ultra Turbo", QMessageBox.ButtonRole.AcceptRole)
            btn_cancel = box.addButton("Hủy", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_cancel)
            box.exec()
            if box.clickedButton() is not btn_ok:
                self.chk_ultra_turbo.blockSignals(True)
                self.chk_ultra_turbo.setChecked(False)
                self.chk_ultra_turbo.blockSignals(False)
                return

        self._apply_ultra_turbo_ui_lock(bool(checked))
        if not getattr(self, "_loading_state", False) and hasattr(self, "_save_timer"):
            self._save_timer.start(500)

    def _validate(self) -> bool:
        errs = []
        if not self.pick_output.value():
            errs.append("• Chưa chọn thư mục Output (ở tab Cài đặt xuất)")

        if self.btn_tab_video.isChecked():
            # Validate Edit Video mode
            if not self.pick_vid_src.value():
                errs.append("• Chưa chọn thư mục video nguồn để scale")
            if not self._pairs:
                errs.append("• Chưa có video nào trong danh sách (hãy quét lại)")
        else:
            # Validate Edit Sub mode
            if not self.pick_bg.value() and not self.pick_bg.selected_files():
                errs.append("• Chưa chọn Video nền hoặc folder chứa video nền")
            if not self.pick_audio.selected_files():
                errs.append("• Chưa chọn file media nguồn")
            if not self.pick_srt.selected_files():
                errs.append("• Chưa chọn file Subtitle SRT")
            if not self._pairs:
                errs.append("• Chưa có file nào được ghép (hãy quét lại)")
            matched = [p for p in self._pairs if p.matched]
            if not matched:
                errs.append("• Không có cặp file audio+SRT hợp lệ nào")
                
        if errs:
            QMessageBox.warning(self, "Chưa đủ thông tin", "\n".join(errs))
            return False
        return True

    def _start_render(self):
        if getattr(self, "_hard_maintenance_active", False):
            QMessageBox.warning(
                self,
                "Hệ Thống Đang Bảo Trì",
                f"Tạm khóa xuất video mới do hệ thống đang bảo trì (HARD).\n{getattr(self, '_hard_maintenance_msg', '')}",
            )
            return
        if getattr(self, "_render_auth_pending", False):
            return
        if self._worker is not None and self._worker.isRunning():
            return
        if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
            self._stop_one_word_preview()

        self._render_auth_pending = True
        self._render_btn_prev_text = self.btn_render.text()
        self.btn_render.setEnabled(False)
        self.btn_render.setText("Đang xác thực...")

        task = _LicenseCheckTask(
            self.license_manager,
            force_refresh=True,
            epoch=self._license_epoch,
            shutdown_event=self._shutdown_event,
        )
        task.signals.result.connect(self._on_render_license_checked)
        self._bg_pool.start(task)

    def _on_render_license_checked(self, info, epoch: int | None = None):
        self._render_auth_pending = False
        prev_text = getattr(self, "_render_btn_prev_text", "Xuất video") or "Xuất video"
        if hasattr(self, "btn_render"):
            self.btn_render.setText(prev_text)

        if getattr(self, "_closing", False):
            return
        if epoch is not None and epoch != getattr(self, "_license_epoch", 0):
            if hasattr(self, "btn_render"):
                self.btn_render.setEnabled(True)
            return
        if getattr(self, "_license_dialog_open", False):
            if hasattr(self, "btn_render"):
                self.btn_render.setEnabled(True)
            if info is not None and not getattr(info, "is_valid", False) and info.status != LicenseStatus.SERVER_ERROR:
                self._mandatory_license_pending = True
            return

        if info is None:
            info = LicenseInfo(status=LicenseStatus.SERVER_ERROR)

        if info.status != LicenseStatus.SERVER_ERROR:
            self._license_info = info
            self._apply_entitlements_to_ui(info)
            if hasattr(self, "_update_license_badge"):
                self._update_license_badge(info)

        if info.status == LicenseStatus.SECURITY_VIOLATION:
            if hasattr(self, "btn_render"):
                self.btn_render.setEnabled(True)
            self._handle_security_violation_info(info)
            return

        if not info.is_valid:
            if hasattr(self, "btn_render"):
                self.btn_render.setEnabled(True)
            QMessageBox.warning(
                self,
                "Bản Quyền Hết Hạn / Không Hợp Lệ",
                "Không thể thực hiện tác vụ: Bản quyền ứng dụng đã hết hạn hoặc bị thu hồi.\nVui lòng gia hạn key mới."
            )
            self._show_license_window(mandatory=True)
            return

        self._continue_start_render()

    def _continue_start_render(self):
        if not self._validate():
            self.btn_render.setEnabled(True)
            return

        self._save_timer.stop()
        self._save_settings()

        config = self._build_config()

        # Clamp output to what the signed license token actually permits.
        from core.entitlements import apply_to_render_config
        _wanted_gpu = bool(getattr(config, "use_gpu", False))
        ent = apply_to_render_config(config, getattr(self, "_license_info", None))
        if _wanted_gpu and not ent.gpu:
            self._on_log("[Bản quyền] Gói hiện tại không hỗ trợ tăng tốc GPU - đã chuyển về CPU encoder.")

        os.makedirs(config.output_folder, exist_ok=True)
        # Filter matching pairs based on active tab and checked rows
        matched_pairs = []
        table = self.vid_batch_table if self.btn_tab_video.isChecked() else self.pair_table
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                if row < len(self._pairs):
                    p = self._pairs[row]
                    if p.matched:
                        matched_pairs.append(p)

        if not matched_pairs:
            self.btn_render.setEnabled(True)
            QMessageBox.warning(self, "Cảnh báo", "Bạn chưa chọn bất kỳ video nào để render!")
            return

        self._worker = RenderWorker(matched_pairs, config, self)
        self._worker.progress.connect(self._on_progress)
        self._worker.log_line.connect(self._on_log)
        self._worker.pair_done.connect(self._on_pair_done)
        self._worker.pair_error.connect(self._on_pair_error)
        self._worker.all_done.connect(self._on_all_done)
        self._worker.license_expired.connect(self._on_render_license_expired)
        self._worker.quota_exceeded.connect(self._on_render_quota_exceeded)
        self._worker.stopped.connect(self._on_stopped)
        self._worker.paused.connect(self._on_paused)
        self._worker.resumed.connect(self._on_resumed)

        self.btn_render.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self._set_pause_button_paused(False)
        self.btn_stop.setEnabled(True)
        self.progress_bar.setValue(0)
        self.log_text.clear()
        self._log(f"Bắt đầu render {len(matched_pairs)} video...")
        self._log(f"Codec: {config.codec}  |  GPU: {config.use_gpu}")
        self._log("-" * 60)

        self._worker.start()

    def _set_pause_button_paused(self, paused: bool):
        import ui.theme as _theme
        from ui.icons import get_icon
        self._render_paused = paused
        if paused:
            self.btn_pause.setText("Tiếp tục")
            self.btn_pause.setIcon(get_icon("play", color=_theme.C_ACCENT, active_color=_theme.C_ACCENT_HOVER, disabled_color=_theme.C_TEXT_DIM, size=12))
        else:
            self.btn_pause.setText("Tạm dừng")
            self.btn_pause.setIcon(get_icon("pause", color=_theme.C_TEXT, active_color=_theme.C_TEXT, disabled_color=_theme.C_TEXT_DIM, size=12))

    def _toggle_pause_render(self):
        if not self._worker:
            return
        if not getattr(self, "_render_paused", False):
            self._worker.pause()
        else:
            self._worker.resume()

    def _stop_render(self):
        if self._worker:
            self._worker.abort()
            self.btn_pause.setEnabled(False)
            self.btn_stop.setEnabled(False)
            self.lbl_status.setText("Đang dừng…")

    def _on_paused(self):
        self._set_pause_button_paused(True)
        self.lbl_status.setText("Đã tạm dừng")
        self._log("--- Render tạm dừng ---")

    def _on_resumed(self):
        self._set_pause_button_paused(False)
        self.lbl_status.setText("Đang tiếp tục render…")
        self._log("--- Render tiếp tục ---")

    def _on_progress(self, pct: float, msg: str):
        self.progress_bar.setValue(round(pct))
        self.lbl_status.setText(msg)

    def _on_log(self, line: str):
        # Only show meaningful lines (filter out very verbose FFmpeg stats)
        if any(k in line for k in ["frame=", "fps=", "bitrate=", "speed="]):
            return  # skip per-frame stats spam; progress bar handles it
        self._log(line)

    def _log(self, text: str):
        self.log_text.appendPlainText(text)
        sb = self.log_text.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_pair_done(self, index: str, output: str):
        self._log(f"✓ [{index}] Xong → {Path(output).name}")

    def _on_pair_error(self, index: str, error: str):
        self._log(f"✗ [{index}] Lỗi: {error}")

    def _on_all_done(self, success: int, errors: int):
        self._sync_render_btn_maintenance_lock()
        self.btn_pause.setEnabled(False)
        self._set_pause_button_paused(False)
        self.btn_stop.setEnabled(False)
        self.progress_bar.setValue(100)
        msg = f"Hoàn thành! {success} video thành công"
        if errors:
            msg += f", {errors} lỗi"
        self.lbl_status.setText(msg)
        self._log("=" * 60)
        self._log(msg)
        QMessageBox.information(self, "Hoàn thành", msg)

    def _on_stopped(self):
        self._sync_render_btn_maintenance_lock()
        self.btn_pause.setEnabled(False)
        self._set_pause_button_paused(False)
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText("Đã dừng")
        self._log("--- Render bị dừng bởi người dùng ---")

    def _on_render_license_expired(self, msg: str):
        self._sync_render_btn_maintenance_lock()
        self.btn_pause.setEnabled(False)
        self._set_pause_button_paused(False)
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText("Tạm dừng render do hết hạn bản quyền")
        self._log("=" * 60)
        self._log(f"⚠️ {msg}")
        QMessageBox.warning(
            self,
            "Bản Quyền Hết Hạn",
            f"{msg}\nVui lòng kích hoạt key mới để tiếp tục render các video còn lại."
        )
        self._show_license_window(mandatory=True)

    def _on_render_quota_exceeded(self, msg: str):
        self._sync_render_btn_maintenance_lock()
        self.btn_pause.setEnabled(False)
        self._set_pause_button_paused(False)
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText("Tạm dừng render do đạt giới hạn gói Free")
        self._log("=" * 60)
        self._log(f"⚠️ {msg}")
        QMessageBox.information(self, "Đã Đạt Giới Hạn Gói Free", msg)

    def _on_refresh_preview_frame(self):
        """Extract a frame asynchronously from the first selected video and set it as preview background."""
        video_files = self.pick_bg.selected_files()
        if not hasattr(self, "preview_widget"):
            return
        if not video_files:
            self.preview_widget.set_frame(None)
            if hasattr(self, "bg_color_panel"):
                self.bg_color_panel.set_histogram_image(None)
            return
        path = video_files[0]
        if not os.path.exists(path) or path.lower().endswith(_AUDIO_ONLY_EXTS):
            self.preview_widget.set_frame(None)
            if hasattr(self, "bg_color_panel"):
                self.bg_color_panel.set_histogram_image(None)
            return
        if not hasattr(self, "_video_frame_cache"):
            self._video_frame_cache = {}
        if path in self._video_frame_cache:
            img_cached = self._video_frame_cache[path]
            self.preview_widget.set_frame(img_cached)
            if hasattr(self, "bg_color_panel"):
                self.bg_color_panel.set_histogram_image(img_cached)
            return
        if path in self.running_extractions:
            return
        self.running_extractions.add(path)
        task = FrameExtractTask(path)
        task.signals.loaded.connect(self._on_sub_preview_frame_loaded)
        self.frame_pool.start(task)

    def _on_sub_preview_frame_loaded(self, path: str, image: QImage):
        self.running_extractions.discard(path)
        if getattr(self, "_closing", False):
            return
        if image and not image.isNull():
            self._add_frame_to_cache(path, image)
            video_files = self.pick_bg.selected_files()
            if video_files and video_files[0] == path and hasattr(self, "preview_widget"):
                img_out = self._video_frame_cache.get(path, image)
                self.preview_widget.set_frame(img_out)
                if hasattr(self, "bg_color_panel"):
                    self.bg_color_panel.set_histogram_image(img_out)

    def _on_pair_selection_changed(self):
        """Update preview background and subtitle text when a pair is selected in the table."""
        if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
            self._stop_one_word_preview()
        selected_ranges = self.pair_table.selectedRanges()
        if not selected_ranges:
            return
        row = selected_ranges[0].topRow()
        if row < 0 or row >= len(self._pairs):
            return

        pair = self._pairs[row]
        if not pair.matched:
            return

        # 1. Load SRT file to preview
        if pair.srt_path and os.path.exists(pair.srt_path):
            self.style_panel.reload_srt(pair.srt_path)

        # 2. Extract a frame from the first background video as preview
        self._on_refresh_preview_frame()

    def _on_first_sub_to_zero(self):
        """Shift the entire subtitle timeline so the first subtitle starts at 0s."""
        srt_files = self.pick_srt.selected_files()
        if not srt_files:
            QMessageBox.information(self, "Dời về 0s", "Chưa có file SRT nào được chọn.")
            return

        reply = QMessageBox.question(
            self, "Dời về 0s",
            f"Shift toàn bộ timeline của {len(srt_files)} file SRT về 0s?\n"
            "Thời gian bắt đầu đầu tiên sẽ được trừ đi khỏi mọi subtitle.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        changed = 0
        total_offset_ms = 0
        errors = []
        for path in srt_files:
            try:
                entries = SrtService.parse(path)
                if not entries:
                    errors.append(f"{Path(path).name}: file rỗng")
                    continue
                self._timing_undo[path] = entries[:]
                new_entries, offset_ms = SrtService.shift_to_zero(entries)
                SrtService.write(path, new_entries)
                changed += 1
                total_offset_ms = offset_ms  # same for all files in the set
            except Exception as e:
                errors.append(f"{Path(path).name}: {e}")

        if changed:
            self.btn_undo_timing.setEnabled(True)
            offset_s = total_offset_ms / 1000.0
            QMessageBox.information(
                self, "Dời về 0s",
                f"Shifted subtitle timeline by -{offset_s:.3f} seconds.\n"
                f"Đã xử lý {changed} file."
            )
            self._scan_pairs()
            if srt_files:
                self.style_panel.reload_srt_entries(srt_files[0])
        elif errors:
            QMessageBox.warning(self, "Dời về 0s", f"Lỗi: {', '.join(errors)}")
        self._log(f"[Timing] Shift to 0s: {changed} file, offset=-{total_offset_ms}ms")

    def _on_undo_timing(self):
        """Restore SRT files to their state before the last timing change."""
        if not self._timing_undo:
            return
        reply = QMessageBox.question(
            self, "Hoàn tác", f"Hoàn tác {len(self._timing_undo)} file về trạng thái trước đó?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        restored = 0
        errors = []
        for path, entries in self._timing_undo.items():
            try:
                SrtService.write(path, entries)
                restored += 1
            except Exception as e:
                errors.append(f"{Path(path).name}: {e}")

        self._timing_undo.clear()
        self.btn_undo_timing.setEnabled(False)

        msg = f"Đã khôi phục {restored} file."
        if errors:
            msg += f"\nLỗi: {', '.join(errors)}"
        QMessageBox.information(self, "Hoàn tác", msg)
        self._log(f"[Thời gian] Hoàn tác: {restored} file khôi phục")

    def _sync_preview_guides(self, inspector_idx: int):
        """Hide layer borders/handles on Export tab (idx == 2) for a clean WYSIWYG preview."""
        show_guides = (inspector_idx != 2)
        if hasattr(self, "preview_widget") and hasattr(self.preview_widget, "set_show_guides"):
            self.preview_widget.set_show_guides(show_guides)
        if hasattr(self, "video_layout_preview") and hasattr(self.video_layout_preview, "set_show_guides"):
            self.video_layout_preview.set_show_guides(show_guides)

    def _on_inspector_tab_clicked(self, idx: int):
        self.inspector_tab_widget.setCurrentIndex(idx)
        for i, btn in enumerate(self.inspector_tab_buttons):
            btn.setChecked(i == idx)
        self._sync_preview_guides(idx)

    # ------------------------------------------------------------------
    # Edit Video Interactive Event Slots
    # ------------------------------------------------------------------

    def _on_mode_sub_clicked(self):
        self.btn_tab_sub.setChecked(True)
        self.btn_tab_video.setChecked(False)
        
        self.left_sub_container.setVisible(True)
        self.left_video_container.setVisible(False)
        self.middle_sub_container.setVisible(True)
        self.middle_video_container.setVisible(False)
        
        # Show SRT picker in Edit Sub mode
        self.pick_srt.setVisible(True)
        
        self.layer_tab_widget.setVisible(True)
        self.video_tab_widget.setVisible(False)
        
        # Show all 3 tabs: Phụ đề / Layer / Cài đặt xuất
        self.inspector_tab_buttons[0].setVisible(True)  # Phụ đề
        self.inspector_tab_widget.setTabVisible(0, True)  # tab_sub
        
        # Switch to Phụ đề tab
        self.inspector_tab_widget.setCurrentIndex(0)
        for i, btn in enumerate(self.inspector_tab_buttons):
            btn.setChecked(i == 0)
        self._sync_preview_guides(0)
        
        self._scan_pairs()

    def _on_mode_video_clicked(self):
        if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
            self._stop_one_word_preview()
        self.btn_tab_sub.setChecked(False)
        self.btn_tab_video.setChecked(True)
        
        self.left_sub_container.setVisible(False)
        self.left_video_container.setVisible(True)
        self.middle_sub_container.setVisible(False)
        self.middle_video_container.setVisible(True)
        
        self.layer_tab_widget.setVisible(False)
        self.video_tab_widget.setVisible(True)
        
        # Hide SRT picker in Edit Video mode (video has no subtitles)
        self.pick_srt.setVisible(False)
        
        # Hide Phụ đề tab (only Layer / Cài đặt xuất)
        self.inspector_tab_buttons[0].setVisible(False)  # Phụ đề
        self.inspector_tab_widget.setTabVisible(0, False)  # tab_sub
        
        # Switch to Layer tab (index 1 in original, which is index 0 after hiding)
        self.inspector_tab_widget.setCurrentIndex(1)
        for i, btn in enumerate(self.inspector_tab_buttons):
            btn.setChecked(i == 1)
        self._sync_preview_guides(1)
        
        self._on_video_layer_changed()
        self._scan_video_batch()

    def _on_video_selection_change(self, _val):
        self._scan_video_batch()

    def _scan_video_batch(self):
        src_files = self.pick_vid_src.selected_files()
        if not src_files and self.pick_vid_src.value():
            folder_path = self.pick_vid_src.value()
            if os.path.isdir(folder_path):
                exts = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}
                src_files = []
                try:
                    for entry in os.scandir(folder_path):
                        if entry.is_file() and Path(entry.name).suffix.lower() in exts:
                            src_files.append(entry.path)
                except Exception:
                    pass
                src_files = sorted(list(set(src_files)))

        self._pairs = []
        self.vid_batch_table.blockSignals(True)
        try:
            self.vid_batch_table.setRowCount(0)
            
            if not src_files:
                self.lbl_vid_summary.setText("Tìm thấy 0 video")
                return

            unchecked_video_files = getattr(self, "_unchecked_video_files", set())
            for idx, file_path in enumerate(src_files):
                row = self.vid_batch_table.rowCount()
                self.vid_batch_table.insertRow(row)
                
                item_idx = QTableWidgetItem(str(idx + 1))
                item_idx.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item_idx.setFlags(item_idx.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item_idx.setData(Qt.ItemDataRole.UserRole, file_path)
                
                if file_path in unchecked_video_files:
                    item_idx.setCheckState(Qt.CheckState.Unchecked)
                else:
                    item_idx.setCheckState(Qt.CheckState.Checked)
                self.vid_batch_table.setItem(row, 0, item_idx)
                
                item_name = QTableWidgetItem(os.path.basename(file_path))
                item_name.setToolTip(file_path)
                self.vid_batch_table.setItem(row, 1, item_name)
                item_resolution = QTableWidgetItem("1280x720 (16:9)")
                item_resolution.setToolTip("1280x720 (16:9)")
                self.vid_batch_table.setItem(row, 2, item_resolution)
                
                item_status = QTableWidgetItem("Sẵn sàng")
                item_status.setToolTip("Sẵn sàng")
                item_status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item_status.setForeground(QColor("#2563eb"))
                self.vid_batch_table.setItem(row, 3, item_status)

                self._pairs.append(FilePair(
                    index=str(idx + 1),
                    audio_path=file_path,
                    srt_path="",
                    matched=True
                ))

            self.lbl_vid_summary.setText(f"Tìm thấy {len(src_files)} video — {len(src_files)} sẵn sàng")
        finally:
            self.vid_batch_table.blockSignals(False)

        if src_files:
            self.vid_batch_table.selectRow(0)

    def _on_video_batch_selection_changed(self):
        self._update_video_preview_frames()

    def _on_video_layer_changed(self, save: bool = True):
        """Build layer configs and pass them to VideoLayoutPreview."""
        if getattr(self, "_loading_state", False):
            return
        if not hasattr(self, "video_layout_preview") or not hasattr(self, "video_layer_widgets"):
            return
        
        configs = {}
        for idx, widget in enumerate(self.video_layer_widgets):
            layer_num = idx + 1
            configs[layer_num] = widget.get_config()
            active = configs[layer_num].enabled
            self.video_tab_widget.setTabText(idx, f"L{layer_num}")
            self.video_tab_widget.setTabToolTip(
                idx, f"Layer {layer_num}{' (đang bật)' if active else ''}"
            )

        self.video_layout_preview.set_configs(configs)
        self._update_video_preview_frames()
        if save:
            self._save_timer.start(1000)

    def _update_video_preview_frames(self):
        if not hasattr(self, "video_layout_preview") or not hasattr(self, "video_layer_widgets"):
            return

        if not hasattr(self, "_video_frame_cache"):
            self._video_frame_cache = {}

        def get_cached_frame(path):
            if not path or not os.path.exists(path):
                return None
            lower_path = path.lower()
            if lower_path.endswith(_AUDIO_ONLY_EXTS):
                return None
            if path in self._video_frame_cache:
                return self._video_frame_cache[path]

            if any(lower_path.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".bmp", ".webp")):
                img = QImage(path)
                if not img.isNull():
                    self._add_frame_to_cache(path, img)
                    return self._video_frame_cache[path]
                return None

            # Asynchronous extraction for videos to prevent UI freezing
            if path in self.running_extractions:
                return None

            self.running_extractions.add(path)
            task = FrameExtractTask(path)
            task.signals.loaded.connect(self._on_frame_loaded)
            self.frame_pool.start(task)
            return None

        # 1. Update background frame
        bg_files = self.pick_vid_bg.selected_files()
        bg_img = None
        if bg_files:
            bg_img = get_cached_frame(bg_files[0])
        self.video_layout_preview.set_bg_image(bg_img)
        if hasattr(self, "bg_color_panel"):
            self.bg_color_panel.set_histogram_image(bg_img)

        # 2. Update each of the 5 layers
        for idx, widget in enumerate(self.video_layer_widgets):
            layer_num = idx + 1
            cfg_obj = widget.get_config()
            
            layer_img = None
            if cfg_obj.enabled:
                src_idx = widget.cmb_source_type.currentIndex()
                if src_idx == 0:  # Video nền (Background video)
                    bg_files = self.pick_vid_bg.selected_files()
                    if bg_files:
                        layer_img = get_cached_frame(bg_files[0])
                elif src_idx == 1:  # Theo danh sách chạy (Video nguồn)
                    selected_ranges = self.vid_batch_table.selectedRanges()
                    if selected_ranges:
                        row = selected_ranges[0].topRow()
                        if 0 <= row < len(self._pairs):
                            batch_video_path = self._pairs[row].audio_path
                            layer_img = get_cached_frame(batch_video_path)
                else:  # File tĩnh (Static file)
                    static_path = widget.edit_path.text().strip()
                    if static_path:
                        layer_img = get_cached_frame(static_path)
            
            self.video_layout_preview.set_layer_image(layer_num, layer_img)
            widget.set_curve_histogram(layer_img)

    _FRAME_CACHE_MAX = 16
    _FRAME_CACHE_DIM = (960, 540)  # preview only; ~2 MB/frame vs ~3.7 MB at 720p

    def _add_frame_to_cache(self, path: str, img: QImage):
        if not img or img.isNull():
            return
        mw, mh = self._FRAME_CACHE_DIM
        if img.width() > mw or img.height() > mh:
            img = img.scaled(mw, mh, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._video_frame_cache[path] = img
        while len(self._video_frame_cache) > self._FRAME_CACHE_MAX:
            self._video_frame_cache.pop(next(iter(self._video_frame_cache)), None)

    def _on_frame_loaded(self, path: str, image: QImage):
        self.running_extractions.discard(path)
        if getattr(self, "_closing", False):
            return
        if image and not image.isNull():
            self._add_frame_to_cache(path, image)
            self._update_video_preview_frames()

    # ---- Shared preview-layer signal helpers ----

    @staticmethod
    def _set_spin_quiet(spin, value):
        spin.blockSignals(True)
        spin.setValue(value)
        spin.blockSignals(False)

    def _select_layer_tab(self, tab_widget, layers, index: int):
        if 1 <= index <= len(layers):
            if hasattr(self, "_layer_scope_stack") and hasattr(self, "_btn_scope_layers"):
                self._btn_scope_layers.setChecked(True)
                self._layer_scope_stack.setCurrentIndex(1)
            tab_widget.setCurrentIndex(index - 1)

    def _apply_layer_moved(self, layers, index: int, t: int, b: int, l: int, r: int, on_changed):
        if not (1 <= index <= len(layers)):
            return
        widget = layers[index - 1]
        self._set_spin_quiet(widget.spn_margin_t, t)
        self._set_spin_quiet(widget.spn_margin_b, b)
        self._set_spin_quiet(widget.spn_margin_l, l)
        self._set_spin_quiet(widget.spn_margin_r, r)
        on_changed()

    def _apply_layer_resized(self, layers, index: int, scale_pct: int, on_changed):
        if not (1 <= index <= len(layers)):
            return
        widget = layers[index - 1]
        self._set_spin_quiet(widget.spn_size, scale_pct)
        on_changed()

    def _apply_layer_cropped(self, layers, index: int, t: int, b: int, l: int, r: int, on_changed):
        if not (1 <= index <= len(layers)):
            return
        widget = layers[index - 1]
        self._set_spin_quiet(widget.spn_crop_t, t)
        self._set_spin_quiet(widget.spn_crop_b, b)
        self._set_spin_quiet(widget.spn_crop_l, l)
        self._set_spin_quiet(widget.spn_crop_r, r)
        on_changed()

    def _apply_layer_color_picked(self, layers, layer_num: int, color_hex: str, on_changed):
        if 1 <= layer_num <= len(layers):
            layers[layer_num - 1].set_chroma_color(color_hex)
            on_changed()

    def _sync_preview_on_tab_change(self, preview_attr: str, layers_attr: str, index: int):
        if not hasattr(self, preview_attr) or not hasattr(self, layers_attr):
            return
        preview = getattr(self, preview_attr)
        layers = getattr(self, layers_attr)
        preview.select_layer(index + 1)
        if 0 <= index < len(layers):
            preview.set_crop_mode(layers[index].btn_crop_mode.isChecked())
            if hasattr(preview, "set_mask_mode"):
                preview.set_mask_mode(
                    layers[index].btn_mask_mode.isChecked() and layers[index].chk_mask_enabled.isChecked()
                )

    def _sync_layer_mask_toggle(self, tab_widget, layers, preview, enabled: bool):
        sender_widget = self.sender()
        if not sender_widget:
            return
        current_idx = tab_widget.currentIndex()
        if 0 <= current_idx < len(layers) and sender_widget == layers[current_idx]:
            if hasattr(preview, "set_mask_mode"):
                preview.set_mask_mode(enabled and sender_widget.chk_mask_enabled.isChecked())
        for widget in layers:
            if widget != sender_widget and widget.btn_mask_mode.isChecked():
                widget.set_mask_mode_checked(False)
                widget._refresh_section_badges()

    def _apply_layer_mask_changed(self, layers, index: int, cx: float, cy: float, rx: float, ry: float, on_changed):
        if 1 <= index <= len(layers):
            layers[index - 1].set_mask_geometry(cx, cy, rx, ry)
            on_changed()

    def _sync_layer_crop_toggle(self, tab_widget, layers, preview, enabled: bool, reset_text: str | None = None):
        sender_widget = self.sender()
        if not sender_widget:
            return
        current_idx = tab_widget.currentIndex()
        if 0 <= current_idx < len(layers) and sender_widget == layers[current_idx]:
            preview.set_crop_mode(enabled)
        for widget in layers:
            if widget != sender_widget and widget.btn_crop_mode.isChecked():
                widget.btn_crop_mode.blockSignals(True)
                widget.btn_crop_mode.setChecked(False)
                if reset_text is not None:
                    widget.btn_crop_mode.setText(reset_text)
                widget.btn_crop_mode.blockSignals(False)

    # ---- Video layer preview slots ----

    def _on_preview_layer_selected(self, index: int):
        self._select_layer_tab(self.video_tab_widget, self.video_layer_widgets, index)

    def _on_preview_layer_moved(self, index: int, t: int, b: int, l: int, r: int):
        self._apply_layer_moved(self.video_layer_widgets, index, t, b, l, r, self._on_video_layer_changed)

    def _on_preview_layer_resized(self, index: int, scale_pct: int):
        self._apply_layer_resized(self.video_layer_widgets, index, scale_pct, self._on_video_layer_changed)

    def _on_preview_layer_cropped(self, index: int, t: int, b: int, l: int, r: int):
        self._apply_layer_cropped(self.video_layer_widgets, index, t, b, l, r, self._on_video_layer_changed)

    def _on_eyedropper_requested(self, layer_num: int):
        if hasattr(self, "video_layout_preview"):
            self.video_layout_preview.select_layer(layer_num)
            self.video_layout_preview.set_eyedropper_active(True)

    def _on_preview_color_picked(self, layer_num: int, color_hex: str):
        self._apply_layer_color_picked(self.video_layer_widgets, layer_num, color_hex, self._on_video_layer_changed)

    def _on_video_tab_changed(self, index: int):
        self._sync_preview_on_tab_change("video_layout_preview", "video_layer_widgets", index)

    def _on_video_layer_crop_toggled(self, enabled: bool):
        self._sync_layer_crop_toggle(
            self.video_tab_widget, self.video_layer_widgets, self.video_layout_preview,
            enabled, reset_text="Bật Crop Mode",
        )

    def _on_video_layer_mask_toggled(self, enabled: bool):
        self._sync_layer_mask_toggle(
            self.video_tab_widget, self.video_layer_widgets, self.video_layout_preview, enabled,
        )

    def _on_preview_layer_mask_changed(self, index: int, cx: float, cy: float, rx: float, ry: float):
        self._apply_layer_mask_changed(self.video_layer_widgets, index, cx, cy, rx, ry, self._on_video_layer_changed)

    # ---- Logo layer preview slots ----

    def _on_logo_eyedropper_requested(self, layer_num: int):
        if hasattr(self, "preview_widget"):
            self.preview_widget.set_eyedropper_active(layer_num)

    def _on_logo_preview_color_picked(self, layer_num: int, color_hex: str):
        self._apply_layer_color_picked(self.logo_layers, layer_num, color_hex, self._on_logo_settings_changed)

    def _on_logo_preview_layer_selected(self, index: int):
        self._select_layer_tab(self.layer_tab_widget, self.logo_layers, index)

    def _on_logo_preview_layer_moved(self, index: int, t: int, b: int, l: int, r: int):
        self._apply_layer_moved(self.logo_layers, index, t, b, l, r, self._on_logo_settings_changed)

    def _on_logo_preview_layer_resized(self, index: int, scale_pct: int):
        self._apply_layer_resized(self.logo_layers, index, scale_pct, self._on_logo_settings_changed)

    def _on_logo_preview_layer_cropped(self, index: int, t: int, b: int, l: int, r: int):
        self._apply_layer_cropped(self.logo_layers, index, t, b, l, r, self._on_logo_settings_changed)

    def _on_logo_tab_changed(self, index: int):
        self._sync_preview_on_tab_change("preview_widget", "logo_layers", index)

    def _on_logo_crop_toggled(self, enabled: bool):
        self._sync_layer_crop_toggle(
            self.layer_tab_widget, self.logo_layers, self.preview_widget, enabled,
        )

    def _on_logo_mask_toggled(self, enabled: bool):
        self._sync_layer_mask_toggle(
            self.layer_tab_widget, self.logo_layers, self.preview_widget, enabled,
        )

    def _on_logo_preview_layer_mask_changed(self, index: int, cx: float, cy: float, rx: float, ry: float):
        self._apply_layer_mask_changed(self.logo_layers, index, cx, cy, rx, ry, self._on_logo_settings_changed)

    def _pair_select_all(self):
        for row in range(self.pair_table.rowCount()):
            item = self.pair_table.item(row, 0)
            if item and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)

    def _pair_deselect_all(self):
        for row in range(self.pair_table.rowCount()):
            item = self.pair_table.item(row, 0)
            if item and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Unchecked)

    def _vid_select_all(self):
        for row in range(self.vid_batch_table.rowCount()):
            item = self.vid_batch_table.item(row, 0)
            if item and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)

    def _vid_deselect_all(self):
        for row in range(self.vid_batch_table.rowCount()):
            item = self.vid_batch_table.item(row, 0)
            if item and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Unchecked)

    def _on_table_item_changed(self, item):
        if item.column() != 0:
            return
        table = self.sender()
        if not table:
            return
        table.blockSignals(True)
        try:
            selected_ranges = table.selectedRanges()
            if selected_ranges:
                state = item.checkState()
                clicked_row = item.row()
                
                # Check if clicked row is part of the selected ranges
                in_selection = False
                for r in selected_ranges:
                    if r.topRow() <= clicked_row <= r.bottomRow():
                        in_selection = True
                        break
                        
                if in_selection:
                    for r in selected_ranges:
                        for row in range(r.topRow(), r.bottomRow() + 1):
                            idx_item = table.item(row, 0)
                            if idx_item and idx_item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                                idx_item.setCheckState(state)
        finally:
            table.blockSignals(False)

    # ------------------------------------------------------------------
    # One-Word Caption 60s Real-Time Play Preview
    # ------------------------------------------------------------------

    def _resolve_one_word_preview_pair(self) -> tuple[str, str]:
        """Return (audio_path, srt_path) for the currently selected or first matched pair."""
        selected = self.pair_table.selectedRanges() if hasattr(self, "pair_table") else []
        if selected:
            row = selected[0].topRow()
            if 0 <= row < len(self._pairs):
                pair = self._pairs[row]
                if pair.audio_path and pair.srt_path:
                    return pair.audio_path, pair.srt_path
        for pair in getattr(self, "_pairs", []):
            if pair.audio_path and pair.srt_path and os.path.exists(pair.audio_path) and os.path.exists(pair.srt_path):
                return pair.audio_path, pair.srt_path
        auds = self.pick_audio.selected_files() if hasattr(self, "pick_audio") else []
        srts = self.pick_srt.selected_files() if hasattr(self, "pick_srt") else []
        return (auds[0] if auds else ""), (srts[0] if srts else "")

    @staticmethod
    def _fmt_mmss(ms: int) -> str:
        s = max(0, int(ms // 1000))
        return f"{s // 60}:{s % 60:02d}"

    def _toggle_one_word_preview(self):
        if getattr(self, "_ow_playing", False) or getattr(self, "_ow_preparing", False):
            self._stop_one_word_preview()
            return

        from core.entitlements import Entitlements
        if not Entitlements.from_license(getattr(self, "_license_info", None)).one_word_caption:
            QMessageBox.information(
                self,
                "Tính Năng Gói Pro",
                "One-Word Caption và nghe thử 60s chỉ khả dụng trên gói EncoMie Pro.\n"
                "Vui lòng nâng cấp hoặc kích hoạt License Pro để sử dụng tính năng này.",
            )
            return

        style = self.style_panel.get_style()
        if not style.one_word_enabled:
            return

        audio_path, srt_path = self._resolve_one_word_preview_pair()
        if not audio_path or not os.path.exists(audio_path) or not srt_path or not os.path.exists(srt_path):
            QMessageBox.information(
                self,
                "Nghe thử 60s",
                "Vui lòng chọn ít nhất 1 cặp file Audio và SRT để nghe thử One-Word Caption.",
            )
            return

        try:
            from PyQt6.QtCore import QUrl
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        except Exception as exc:
            QMessageBox.warning(self, "Nghe thử 60s", f"Không thể khởi tạo trình phát âm thanh QtMultimedia: {exc}")
            return

        try:
            st_a = os.stat(audio_path)
            st_s = os.stat(srt_path)
            wbw_mode = str(getattr(style, "word_caption_mode", "one_word") or "one_word")
            group_max = int(getattr(style, "word_group_max_words", 0) or 0)
            wav_key = (os.path.abspath(audio_path), st_a.st_mtime_ns, st_a.st_size)
            cues_key = (
                wav_key,
                os.path.abspath(srt_path), st_s.st_mtime_ns, st_s.st_size,
                wbw_mode,
                group_max if wbw_mode in ("highlight", "accumulate") else style.one_word_max_words,
                style.one_word_audio_sync,
            )
            need_cues = (self._ow_cache_key != cues_key)
            need_wav = (
                getattr(self, "_ow_wav_key", None) != wav_key
                or not self._ow_temp_wav
                or not os.path.exists(self._ow_temp_wav)
            )

            if not need_cues and not need_wav:
                self._start_ow_playback()
                return

            if need_wav and self._ow_player is not None:
                # Release Windows file handle on QMediaPlayer before replacing WAV
                self._ow_player.stop()
                self._ow_player.setSource(QUrl())

            import threading
            cancel_ev = threading.Event()
            prev_cancel = getattr(self, "_ow_prep_cancel", None)
            if prev_cancel is not None:
                prev_cancel.set()
            self._ow_prep_cancel = cancel_ev

            self._ow_prep_seq += 1
            seq = self._ow_prep_seq
            self._ow_preparing = True
            self.btn_ow_play.setEnabled(True)
            self.btn_ow_play.setText("■ Hủy chuẩn bị...")

            task = _OwPrepTask(
                seq=seq,
                audio_path=audio_path,
                srt_path=srt_path,
                max_words=style.one_word_max_words,
                audio_sync=style.one_word_audio_sync,
                need_cues=need_cues,
                cues_key=cues_key,
                need_wav=need_wav,
                wav_path=self._ow_temp_wav,
                wav_key=wav_key,
                cancel_event=cancel_ev,
                mode=wbw_mode,
                group_max_words=group_max,
            )
            task.signals.ready.connect(self._on_ow_prep_ready)
            task.signals.failed.connect(self._on_ow_prep_failed)
            self._bg_pool.start(task)
        except Exception as exc:
            self._stop_one_word_preview()
            QMessageBox.warning(self, "Nghe thử 60s", f"Lỗi chuẩn bị nghe thử: {exc}")

    def _on_ow_prep_ready(self, seq: int, payload: dict):
        created_wav = payload.get("created_wav", "")
        if getattr(self, "_closing", False) or seq != self._ow_prep_seq:
            if created_wav and created_wav != getattr(self, "_ow_temp_wav", ""):
                try:
                    if os.path.exists(created_wav):
                        os.unlink(created_wav)
                except OSError:
                    pass
                _OW_TEMP_WAV_PATHS.discard(created_wav)
            return
        self._ow_preparing = False
        if payload.get("cues_key") is not None:
            self._ow_mode = payload.get("mode", "one_word")
            self._ow_cues = payload.get("cues") or []
            self._ow_groups = payload.get("groups") or []
            self._ow_starts = payload.get("starts") or []
            self._ow_cache_key = payload["cues_key"]
        if payload.get("wav_key") is not None:
            old_wav = getattr(self, "_ow_temp_wav", "")
            new_wav = payload.get("wav_path", "")
            if old_wav and old_wav != new_wav:
                try:
                    if os.path.exists(old_wav):
                        os.unlink(old_wav)
                except OSError:
                    pass
                _OW_TEMP_WAV_PATHS.discard(old_wav)
            self._ow_temp_wav = new_wav
            self._ow_wav_key = payload["wav_key"]
        try:
            self._start_ow_playback()
        except Exception as exc:
            self._stop_one_word_preview()
            QMessageBox.warning(self, "Nghe thử 60s", f"Lỗi chuẩn bị nghe thử: {exc}")

    def _on_ow_prep_failed(self, seq: int, err_msg: str):
        if getattr(self, "_closing", False) or seq != self._ow_prep_seq:
            return
        self._ow_preparing = False
        self._stop_one_word_preview()
        QMessageBox.warning(self, "Nghe thử 60s", f"Lỗi chuẩn bị nghe thử: {err_msg}")

    def _start_ow_playback(self):
        from core.entitlements import Entitlements
        if not Entitlements.from_license(getattr(self, "_license_info", None)).one_word_caption:
            self._stop_one_word_preview()
            return
        from PyQt6.QtCore import QUrl
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

        if self._ow_player is None:
            self._ow_audio_output = QAudioOutput(self)
            self._ow_audio_output.setVolume(1.0)
            self._ow_player = QMediaPlayer(self)
            self._ow_player.setAudioOutput(self._ow_audio_output)
            self._ow_player.errorOccurred.connect(self._on_ow_player_error)
        if hasattr(self._ow_player, "isAvailable") and not self._ow_player.isAvailable():
            raise RuntimeError("Thiếu plugin Qt6 Multimedia (multimedia backend) trong bản đóng gói.")

        self._ow_player.stop()
        self._ow_player.setSource(QUrl.fromLocalFile(self._ow_temp_wav))
        self._ow_duration_ms = 60000
        self._ow_last_time_str = ""
        self.sld_ow_seek.setRange(0, self._ow_duration_ms)
        self.sld_ow_seek.setValue(0)
        self.sld_ow_seek.setEnabled(True)
        self._ow_playing = True
        self.btn_ow_play.setText("■ Dừng")
        self.btn_ow_play.setEnabled(True)
        self._ow_player.play()
        self._ow_timer.start()

    def _on_ow_player_error(self, error, error_string: str = ""):
        if getattr(self, "_ow_playing", False):
            self._stop_one_word_preview()
            QMessageBox.warning(self, "Nghe thử 60s", f"Lỗi phát âm thanh: {error_string or error}")

    def _lookup_ow_word(self, pos_ms: int) -> str:
        if not self._ow_cues:
            return ""
        import bisect
        idx = bisect.bisect_right(self._ow_starts, pos_ms) - 1
        if idx < 0:
            return ""
        s_ms, e_ms, raw_txt = self._ow_cues[idx]
        if s_ms <= pos_ms < e_ms:
            from core.word_aligner import format_caption_text
            style = getattr(self.preview_widget, "_style", None)
            return format_caption_text(
                raw_txt,
                uppercase=bool(getattr(style, "one_word_uppercase", True)),
                strip_punct=bool(getattr(style, "one_word_strip_punct", True)),
            )
        return ""

    def _apply_ow_preview_at(self, pos_ms: int):
        mode = getattr(self, "_ow_mode", "one_word")
        if mode in ("highlight", "accumulate"):
            groups = getattr(self, "_ow_groups", None) or []
            if not groups:
                self.preview_widget.set_override_cue({})
                return
            import bisect
            idx = bisect.bisect_right(self._ow_starts, pos_ms) - 1
            if idx < 0 or idx >= len(groups):
                self.preview_widget.set_override_cue({})
                return
            g_start, g_end, g_words = groups[idx]
            if not (g_start <= pos_ms <= g_end) or not g_words:
                self.preview_widget.set_override_cue({})
                return
            raw_active = 0
            for wi, (ws, _we, _wt) in enumerate(g_words):
                if pos_ms >= ws:
                    raw_active = wi
            from core.word_aligner import format_caption_text
            style = getattr(self.preview_widget, "_style", None)
            upper = bool(getattr(style, "one_word_uppercase", False))
            strip = bool(getattr(style, "one_word_strip_punct", False))
            live_mode = str(getattr(style, "word_caption_mode", mode) or mode)
            if live_mode not in ("highlight", "accumulate"):
                live_mode = mode
            fmt_words: list[str] = []
            mapped_active = 0
            for wi, (_ws, _we, raw_wt) in enumerate(g_words):
                ft = format_caption_text(raw_wt, uppercase=upper, strip_punct=strip)
                if not ft:
                    continue
                if wi <= raw_active:
                    mapped_active = len(fmt_words)
                fmt_words.append(ft)
            if not fmt_words:
                self.preview_widget.set_override_cue({})
                return
            self.preview_widget.set_override_cue({
                "words": fmt_words,
                "active_idx": mapped_active,
                "mode": live_mode,
            })
        else:
            self.preview_widget.set_override_text(self._lookup_ow_word(pos_ms))

    def _on_ow_preview_tick(self):
        if not self._ow_playing or self._ow_player is None:
            return
        status_name = self._ow_player.mediaStatus().name
        if status_name in ("EndOfMedia", "InvalidMedia"):
            self._stop_one_word_preview()
            return
        dur = self._ow_player.duration()
        if dur > 0:
            eff_dur = min(60000, int(dur))
            if eff_dur != self._ow_duration_ms:
                self._ow_duration_ms = eff_dur
                self.sld_ow_seek.setRange(0, eff_dur)
        pos = int(self._ow_player.position())
        if pos >= self._ow_duration_ms or (
            self._ow_player.playbackState().name == "StoppedState" and pos > 0
        ):
            self._stop_one_word_preview()
            return
        if not self.sld_ow_seek.isSliderDown():
            self.sld_ow_seek.setValue(pos)
        time_str = f"{self._fmt_mmss(pos)} / {self._fmt_mmss(self._ow_duration_ms)}"
        if time_str != self._ow_last_time_str:
            self._ow_last_time_str = time_str
            self.lbl_ow_time.setText(time_str)
        self._apply_ow_preview_at(pos)

    def _on_ow_seek_moved(self, pos_ms: int):
        if self._ow_player is not None and self._ow_playing:
            self._ow_player.setPosition(int(pos_ms))
            time_str = f"{self._fmt_mmss(pos_ms)} / {self._fmt_mmss(self._ow_duration_ms)}"
            if time_str != self._ow_last_time_str:
                self._ow_last_time_str = time_str
                self.lbl_ow_time.setText(time_str)
            self._apply_ow_preview_at(int(pos_ms))

    def _stop_one_word_preview(self, cleanup_temp: bool = False):
        self._ow_prep_seq = getattr(self, "_ow_prep_seq", 0) + 1
        prev_cancel = getattr(self, "_ow_prep_cancel", None)
        if prev_cancel is not None:
            prev_cancel.set()
            self._ow_prep_cancel = None
        self._ow_preparing = False
        self._ow_playing = False
        if hasattr(self, "_ow_timer"):
            self._ow_timer.stop()
        if getattr(self, "_ow_player", None) is not None:
            try:
                self._ow_player.stop()
                if cleanup_temp:
                    from PyQt6.QtCore import QUrl
                    self._ow_player.setSource(QUrl())
            except Exception:
                pass
        if hasattr(self, "preview_widget") and hasattr(self.preview_widget, "set_override_text"):
            self.preview_widget.set_override_text(None)
        if hasattr(self, "btn_ow_play"):
            self.btn_ow_play.setText("▶ Nghe thử 60s")
            self.btn_ow_play.setEnabled(True)
        if hasattr(self, "sld_ow_seek"):
            self.sld_ow_seek.setValue(0)
            self.sld_ow_seek.setEnabled(False)
        if hasattr(self, "lbl_ow_time"):
            self._ow_last_time_str = "0:00 / 1:00"
            self.lbl_ow_time.setText("0:00 / 1:00")
        if cleanup_temp and getattr(self, "_ow_temp_wav", ""):
            tmp_path = self._ow_temp_wav
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            _OW_TEMP_WAV_PATHS.discard(tmp_path)
            self._ow_temp_wav = ""
            self._ow_wav_key = None
            self._ow_cache_key = None

    def closeEvent(self, event):
        self._closing = True
        if hasattr(self, "_shutdown_event"):
            self._shutdown_event.set()
        for timer_attr in ("_save_timer", "_bg_probe_timer", "_license_timer", "_maint_timer", "_ow_timer"):
            timer = getattr(self, timer_attr, None)
            if timer is not None:
                timer.stop()
        self._stop_one_word_preview(cleanup_temp=False)
        self._save_settings()
        self.frame_pool.clear()
        self._bg_pool.clear()
        self.frame_pool.waitForDone(1000)
        self._bg_pool.waitForDone(1000)
        upd_thread = getattr(self, "_update_check_thread", None)
        if upd_thread is not None and upd_thread.isRunning():
            try:
                upd_thread.result_ready.disconnect()
            except (TypeError, RuntimeError):
                pass
            upd_thread.wait(2000)
        self._stop_one_word_preview(cleanup_temp=True)
        if self._worker and self._worker.isRunning():
            self._worker.abort()
            self._worker.wait(3000)
        event.accept()
