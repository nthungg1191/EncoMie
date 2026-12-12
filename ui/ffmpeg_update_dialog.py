"""
PyQt6 dialog for checking FFmpeg hardware compatibility and installing
a verified FFmpeg component package (Ed25519 manifest + SHA-256).
"""

from __future__ import annotations

import shutil
import threading
from typing import Callable, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from core.ffmpeg_manager import FFmpegHealth, install_ffmpeg_package
from core.updater import FFmpegPackageInfo, UpdateCancelledError
from ui import theme as _theme


class _FFmpegInstallWorker(QThread):
    progress = pyqtSignal(int, int)
    stage = pyqtSignal(str)
    succeeded = pyqtSignal(str)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(
        self,
        pkg: FFmpegPackageInfo,
        manifest_token: str,
        cancel_event: threading.Event,
        is_render_active: Optional[Callable[[], bool]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._pkg = pkg
        self._manifest_token = manifest_token
        self._cancel_event = cancel_event
        self._is_render_active = is_render_active

    def run(self):
        try:
            installed = install_ffmpeg_package(
                self._pkg,
                manifest_token=self._manifest_token,
                progress_cb=lambda done, total: self.progress.emit(done, total),
                stage_cb=lambda msg: self.stage.emit(msg),
                cancel_event=self._cancel_event,
                is_render_active=self._is_render_active,
            )
            self.succeeded.emit(str(installed))
        except UpdateCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class FFmpegUpdateDialog(QDialog):
    """Modal dialog presenting FFmpeg health status and optional one-click verified install."""

    installed_successfully = pyqtSignal()

    def __init__(
        self,
        health: FFmpegHealth,
        pkg: Optional[FFmpegPackageInfo] = None,
        *,
        manifest_token: str = "",
        is_render_active: Optional[Callable[[], bool]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._health = health
        self._pkg = pkg
        self._manifest_token = manifest_token
        self._is_render_active = is_render_active
        self._cancel_event = threading.Event()
        self._worker: Optional[_FFmpegInstallWorker] = None
        self._installing = False

        self.setWindowTitle("Kiểm Tra FFmpeg & Tăng Tốc Phần Cứng")
        self.setMinimumWidth(480)
        self.setModal(True)

        self._build_ui()
        self._apply_theme()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        title_map = {
            "missing": "Thiếu hoặc lỗi bộ xử lý FFmpeg",
            "upgrade_gpu": "Đã có bản FFmpeg hỗ trợ tăng tốc GPU Vulkan",
            "outdated": "Đã có phiên bản FFmpeg mới hơn",
            "ok": "FFmpeg đang tương thích tốt với máy của bạn",
        }
        self._lbl_title = QLabel(title_map.get(self._health.status, "Trạng thái FFmpeg"))
        self._lbl_title.setStyleSheet("font-size: 15px; font-weight: 700;")
        lay.addWidget(self._lbl_title)

        resolved_display = self._health.ffmpeg_path
        if resolved_display == "ffmpeg":
            which_ff = shutil.which("ffmpeg")
            resolved_display = f"{which_ff} (từ Windows PATH)" if which_ff else "Không tìm thấy"
        info_lines = [
            f"• Đường dẫn đang dùng: {resolved_display}",
            f"• Phiên bản hiện tại: {self._health.version or 'Chưa cài / không xác định'} ({self._health.build_type})",
            f"• Tăng tốc GPU Vulkan (libplacebo + gblur_vulkan): {'Đã bật' if (self._health.has_libplacebo and self._health.has_gblur_vulkan) else 'Chưa có'}",
            f"• Đánh giá: {self._health.reason_vi}",
        ]
        if self._pkg is not None:
            mb = self._pkg.size / (1024 * 1024)
            info_lines.append(f"• Gói nâng cấp sẵn có: FFmpeg {self._pkg.version} Full ({mb:.1f} MB, xác thực SHA-256)")

        self._lbl_info = QLabel("\n".join(info_lines))
        self._lbl_info.setWordWrap(True)
        self._lbl_info.setStyleSheet("font-size: 12px; line-height: 1.4;")
        lay.addWidget(self._lbl_info)

        self._lbl_stage = QLabel("")
        self._lbl_stage.setWordWrap(True)
        self._lbl_stage.setVisible(False)
        lay.addWidget(self._lbl_stage)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setVisible(False)
        self._progress.setFixedHeight(16)
        lay.addWidget(self._progress)

        btn_row = QHBoxLayout()
        btn_row.addStretch()

        self._btn_close = QPushButton("Đóng" if not self._health.needs_action else "Để sau")
        self._btn_close.clicked.connect(self._on_close_or_cancel)
        btn_row.addWidget(self._btn_close)

        self._btn_install = QPushButton("Tải & Cài Đặt Ngay")
        self._btn_install.setObjectName("PrimaryBtn")
        can_install = self._pkg is not None and self._health.needs_action
        self._btn_install.setVisible(can_install)
        self._btn_install.clicked.connect(self._start_install)
        btn_row.addWidget(self._btn_install)

        lay.addLayout(btn_row)

    def _apply_theme(self) -> None:
        t = _theme.LIGHT_PALETTE if _theme.is_light_theme() else _theme.DARK_PALETTE
        self.setStyleSheet(
            f"QDialog {{ background: {t['C_BG']}; color: {t['C_TEXT']}; }}"
            f"QLabel {{ color: {t['C_TEXT']}; background: transparent; }}"
            f"QPushButton {{ background: {t['C_ELEVATED_BG']}; color: {t['C_TEXT']}; border: 1px solid {t['C_BORDER']}; border-radius: 6px; padding: 6px 14px; font-weight: 600; }}"
            f"QPushButton:hover {{ border-color: {t['C_ACCENT']}; }}"
            f"QPushButton#PrimaryBtn {{ background: {t['C_ACCENT']}; color: {t['C_ACCENT_TEXT']}; border: none; }}"
            f"QPushButton#PrimaryBtn:hover {{ background: {t['C_ACCENT_HOVER']}; }}"
            f"QProgressBar {{ background: {t['C_ELEVATED_BG']}; border: 1px solid {t['C_BORDER']}; border-radius: 6px; text-align: center; color: {t['C_TEXT']}; }}"
            f"QProgressBar::chunk {{ background: {t['C_ACCENT']}; border-radius: 5px; }}"
        )

    def _start_install(self) -> None:
        if self._pkg is None or self._installing:
            return
        self._installing = True
        self._cancel_event.clear()
        self._btn_install.setEnabled(False)
        self._btn_close.setText("Hủy tải")
        self._lbl_stage.setVisible(True)
        self._lbl_stage.setText("Đang bắt đầu tải gói FFmpeg...")
        self._progress.setVisible(True)
        self._progress.setValue(0)

        w = _FFmpegInstallWorker(
            self._pkg,
            self._manifest_token,
            self._cancel_event,
            is_render_active=self._is_render_active,
            parent=self,
        )
        w.progress.connect(self._on_progress)
        w.stage.connect(self._lbl_stage.setText)
        w.succeeded.connect(self._on_succeeded)
        w.failed.connect(self._on_failed)
        w.cancelled.connect(self._on_cancelled)
        self._worker = w
        w.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            pct = min(100, int(done * 100 / total))
            self._progress.setValue(pct)
            self._lbl_stage.setText(
                f"Đang tải FFmpeg {self._pkg.version}: {done/(1024*1024):.1f} / {total/(1024*1024):.1f} MB ({pct}%)"
            )

    def _on_succeeded(self, _path: str) -> None:
        from core.ffmpeg_manager import reload_runtime_ffmpeg_paths

        reload_runtime_ffmpeg_paths()
        self._installing = False
        self._progress.setValue(100)
        self._lbl_stage.setText("✅ Đã cài đặt thành công FFmpeg mới! Tính năng tăng tốc GPU đã sẵn sàng ngay lập tức.")
        self._btn_install.setVisible(False)
        self._btn_close.setText("Hoàn tất")
        self._btn_close.setEnabled(True)
        self.installed_successfully.emit()

    def _on_failed(self, err: str) -> None:
        self._installing = False
        self._lbl_stage.setText(f"❌ Cài đặt thất bại: {err}")
        self._btn_install.setEnabled(True)
        self._btn_close.setText("Đóng")
        self._btn_close.setEnabled(True)

    def _on_cancelled(self) -> None:
        self._installing = False
        self._lbl_stage.setText("Đã hủy tải FFmpeg.")
        self._btn_install.setEnabled(True)
        self._btn_close.setText("Đóng")
        self._btn_close.setEnabled(True)

    def _on_close_or_cancel(self) -> None:
        if self._installing:
            self._cancel_event.set()
            self._btn_close.setEnabled(False)
            self._lbl_stage.setText("Đang hủy...")
        else:
            self.accept()

    def reject(self) -> None:
        if self._installing and self._worker is not None and self._worker.isRunning():
            self._on_close_or_cancel()
            return
        super().reject()

    def closeEvent(self, event) -> None:
        if self._installing and self._worker is not None and self._worker.isRunning():
            self._cancel_event.set()
            self._btn_close.setEnabled(False)
            self._lbl_stage.setText("Đang dừng an toàn trước khi đóng...")
            event.ignore()
            return
        super().closeEvent(event)
