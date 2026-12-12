"""Dark Studio Carbon Auto-Update Dialog and background download worker for EncoMie."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.updater import (
    UpdateCancelledError,
    UpdateError,
    UpdateManifest,
    UpdateSecurityError,
    download_update_zip,
    is_install_dir_writable,
    prepare_and_launch_updater,
    safe_extract_zip,
    updates_root_dir,
)
from ui.theme import (
    C_ACCENT,
    C_ACCENT_DIM,
    C_ACCENT_HOVER,
    C_BG,
    C_BORDER,
    C_CONTROL_BORDER,
    C_DANGER,
    C_ELEVATED_BG,
    C_HOVER,
    C_RAISED_BG,
    C_TEXT,
    C_TEXT_DIM,
    C_TEXT_MUTED,
    C_WARNING,
    C_WELL,
    apply_dark_titlebar,
    translate_qss_for_theme,
)

logger = logging.getLogger(__name__)

# Keep strong references to background download threads until finished so closing
# the dialog during a stalled network call never triggers Qt's abort-on-destroy.
_ACTIVE_DOWNLOAD_THREADS: set[QThread] = set()


class _UpdateDownloadThread(QThread):
    """Background worker that downloads, verifies, and safely extracts an update package."""

    progress = pyqtSignal(int, str)
    finished_ready = pyqtSignal(object)  # staging_dir: Path
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, manifest: UpdateManifest, parent: Optional[QWidget] = None):
        super().__init__(None)
        self._manifest = manifest
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal the in-progress download/extraction to stop cleanly."""
        self._cancel_event.set()

    def run(self) -> None:
        try:
            root = updates_root_dir()
            zip_path = root / f"EncoMie-{self._manifest.version}.zip"
            staging_dir = root / f"staging_{self._manifest.version}"

            last_pct = -1

            def _on_progress(downloaded: int, total: int) -> None:
                nonlocal last_pct
                if total > 0:
                    dl_pct = min(100, int(downloaded * 100 / total))
                    bar_pct = min(90, int(downloaded * 90 / total))
                    if dl_pct != last_pct or downloaded >= total:
                        last_pct = dl_pct
                        dl_mb = downloaded / (1024 * 1024)
                        tot_mb = total / (1024 * 1024)
                        self.progress.emit(
                            bar_pct,
                            f"Đang tải xuống... {dl_mb:.1f} / {tot_mb:.1f} MB ({dl_pct}%)",
                        )
                else:
                    dl_mb = downloaded / (1024 * 1024)
                    self.progress.emit(0, f"Đang tải xuống... {dl_mb:.1f} MB")

            self.progress.emit(0, "Đang kết nối máy chủ tải xuống...")
            download_update_zip(
                self._manifest,
                zip_path,
                progress_cb=_on_progress,
                cancel_event=self._cancel_event,
            )

            if self._cancel_event.is_set():
                raise UpdateCancelledError("Update download cancelled")

            self.progress.emit(92, "Đang giải nén và xác thực gói cập nhật...")
            extracted_dir = safe_extract_zip(
                zip_path,
                staging_dir,
                expected_exe_sha256=self._manifest.app_package.exe_sha256,
                cancel_event=self._cancel_event,
            )

            if self._cancel_event.is_set():
                raise UpdateCancelledError("Update download cancelled")

            self.progress.emit(100, "Đã xác thực xong — đang khởi chạy trình cập nhật...")
            self.finished_ready.emit(extracted_dir)
        except UpdateCancelledError:
            self.cancelled.emit()
        except UpdateSecurityError as exc:
            logger.warning("[UpdateDialog] Security verification failed: %s", exc)
            self.failed.emit(f"Xác thực bảo mật gói cập nhật thất bại: {exc}")
        except UpdateError as exc:
            logger.warning("[UpdateDialog] Update download/extract error: %s", exc)
            self.failed.emit(f"Không thể tải hoặc giải nén bản cập nhật: {exc}")
        except Exception as exc:
            logger.exception("[UpdateDialog] Unexpected error during update download")
            self.failed.emit(f"Lỗi không xác định khi cập nhật: {exc}")


class UpdateDialog(QDialog):
    """Dark Studio Carbon dialog displaying update details, changelog, and download progress."""

    def __init__(
        self,
        manifest: UpdateManifest,
        *,
        current_version: str,
        is_render_busy_cb: Callable[[], bool],
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._manifest = manifest
        self._current_version = current_version
        self._is_render_busy_cb = is_render_busy_cb
        self._download_thread: Optional[_UpdateDownloadThread] = None
        self._needs_elevation: bool = False
        self._titlebar_applied: bool = False

        self.update_launched: bool = False
        self.skipped_version: str = ""

        self.setWindowTitle("Cập nhật EncoMie")
        self.setModal(True)
        self.setMinimumWidth(500)
        self.resize(516, 440)
        self.setStyleSheet(translate_qss_for_theme(self._build_stylesheet()))

        self._build_ui()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._titlebar_applied:
            self._titlebar_applied = True
            apply_dark_titlebar(self)

    def _build_stylesheet(self) -> str:
        return f"""
            QDialog {{
                background-color: {C_WELL};
                color: {C_TEXT};
                font-family: "Plus Jakarta Sans", "Be Vietnam Pro", "Segoe UI", sans-serif;
                font-size: 12px;
            }}
            QFrame#UpdateCard {{
                background-color: {C_BG};
                border: 1px solid {C_BORDER};
                border-radius: 8px;
            }}
            QFrame#ChangelogBox {{
                background-color: {C_ELEVATED_BG};
                border: 1px solid {C_BORDER};
                border-radius: 6px;
            }}
            QScrollArea#ChangelogScroll {{
                background-color: transparent;
                border: none;
            }}
            QScrollArea#ChangelogScroll > QWidget > QWidget {{
                background-color: transparent;
            }}
            QLabel#BadgeNormal {{
                background-color: {C_ACCENT_DIM};
                color: {C_ACCENT};
                border: 1px solid rgba(229, 153, 62, 0.45);
                border-radius: 4px;
                padding: 3px 9px;
                font-size: 11px;
                font-weight: 700;
            }}
            QLabel#BadgeMandatory {{
                background-color: rgba(217, 92, 92, 0.16);
                color: #f08a8a;
                border: 1px solid rgba(217, 92, 92, 0.48);
                border-radius: 4px;
                padding: 3px 9px;
                font-size: 11px;
                font-weight: 700;
            }}
            QLabel#VersionLabel {{
                color: {C_TEXT};
                font-size: 15px;
                font-weight: 700;
            }}
            QLabel#MetaLabel {{
                color: {C_TEXT_MUTED};
                font-size: 11.5px;
                padding: 0px 4px;
            }}
            QLabel#SectionTitle {{
                color: {C_TEXT_MUTED};
                font-size: 11.5px;
                font-weight: 600;
                padding: 0px 4px;
            }}
            QLabel#ChangelogText {{
                color: {C_TEXT};
                font-size: 12px;
                line-height: 1.45;
            }}
            QLabel#WarningBanner {{
                background-color: rgba(212, 155, 56, 0.14);
                border: 1px solid rgba(212, 155, 56, 0.45);
                border-radius: 6px;
                color: {C_WARNING};
                padding: 8px 10px;
                font-size: 11.5px;
            }}
            QLabel#ErrorBanner {{
                background-color: rgba(217, 92, 92, 0.14);
                border: 1px solid rgba(217, 92, 92, 0.45);
                border-radius: 6px;
                color: #f08a8a;
                padding: 8px 10px;
                font-size: 11.5px;
            }}
            QLabel#ProgressStatus {{
                color: {C_TEXT_MUTED};
                font-size: 11.5px;
            }}
            QProgressBar#UpdateProgress {{
                background-color: {C_ELEVATED_BG};
                border: 1px solid {C_CONTROL_BORDER};
                border-radius: 4px;
                height: 10px;
                text-align: center;
            }}
            QProgressBar#UpdateProgress::chunk {{
                background-color: {C_ACCENT};
                border-radius: 3px;
            }}
            QPushButton {{
                background-color: {C_RAISED_BG};
                border: 1px solid {C_CONTROL_BORDER};
                border-radius: 5px;
                padding: 7px 14px;
                color: {C_TEXT};
                font-weight: 600;
                font-size: 12px;
                min-height: 18px;
            }}
            QPushButton:hover {{
                background-color: {C_HOVER};
                border-color: #454954;
            }}
            QPushButton:pressed {{
                background-color: {C_ELEVATED_BG};
            }}
            QPushButton:disabled {{
                background-color: #16171a;
                border-color: {C_BORDER};
                color: {C_TEXT_DIM};
            }}
            QPushButton#PrimaryUpdateBtn {{
                background-color: {C_ACCENT};
                border: 1px solid {C_ACCENT};
                color: {C_WELL};
                font-weight: 700;
            }}
            QPushButton#PrimaryUpdateBtn:hover {{
                background-color: {C_ACCENT_HOVER};
                border-color: {C_ACCENT_HOVER};
                color: {C_WELL};
            }}
            QPushButton#PrimaryUpdateBtn:disabled {{
                background-color: {C_ACCENT_DIM};
                border-color: {C_BORDER};
                color: {C_TEXT_DIM};
            }}
            QPushButton#SkipVersionBtn {{
                background-color: transparent;
                border: 1px solid transparent;
                color: {C_TEXT_MUTED};
                font-weight: 500;
                padding: 7px 10px;
            }}
            QPushButton#SkipVersionBtn:hover {{
                color: {C_TEXT};
                background-color: {C_RAISED_BG};
                border-color: {C_BORDER};
            }}
            QPushButton#SkipVersionBtn:disabled {{
                color: {C_TEXT_DIM};
                background-color: transparent;
                border-color: transparent;
            }}
        """

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)

        card = QFrame()
        card.setObjectName("UpdateCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(12)

        # Header row: badge + size
        header_row = QHBoxLayout()
        header_row.setSpacing(10)

        badge_text = "Cập nhật bắt buộc" if self._manifest.mandatory else "Cập nhật mới"
        self.lbl_badge = QLabel(badge_text)
        self.lbl_badge.setObjectName(
            "BadgeMandatory" if self._manifest.mandatory else "BadgeNormal"
        )
        header_row.addWidget(self.lbl_badge, 0, Qt.AlignmentFlag.AlignLeft)

        size_mb = self._manifest.app_package.size / (1024 * 1024)
        self.lbl_size = QLabel(f"{size_mb:.1f} MB")
        self.lbl_size.setObjectName("MetaLabel")
        self.lbl_size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header_row.addWidget(self.lbl_size, 1)
        card_layout.addLayout(header_row)

        # Version transition title
        self.lbl_version = QLabel(
            f"EncoMie v{self._current_version}  →  v{self._manifest.version}"
        )
        self.lbl_version.setObjectName("VersionLabel")
        self.lbl_version.setWordWrap(True)
        card_layout.addWidget(self.lbl_version)

        if self._manifest.published_at:
            pub_date = self._manifest.published_at.strip()[:10]
            lbl_date = QLabel(f"Ngày phát hành: {pub_date}")
            lbl_date.setObjectName("MetaLabel")
            card_layout.addWidget(lbl_date)

        # Changelog section
        lbl_changelog_title = QLabel("Những thay đổi trong phiên bản này:")
        lbl_changelog_title.setObjectName("SectionTitle")
        card_layout.addWidget(lbl_changelog_title)

        changelog_box = QFrame()
        changelog_box.setObjectName("ChangelogBox")
        box_layout = QVBoxLayout(changelog_box)
        box_layout.setContentsMargins(2, 2, 2, 2)
        box_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("ChangelogScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumHeight(130)
        scroll.setMaximumHeight(210)

        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(12, 10, 12, 10)
        scroll_layout.setSpacing(6)

        items = [line.strip() for line in self._manifest.changelog_vi if line and line.strip()]
        if not items:
            items = ["Cải thiện hiệu năng, độ ổn định và sửa lỗi."]

        for item in items:
            bullet = item if item.startswith(("•", "-", "*")) else f"•  {item}"
            lbl = QLabel(bullet)
            lbl.setObjectName("ChangelogText")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            scroll_layout.addWidget(lbl)

        scroll_layout.addStretch(1)
        scroll.setWidget(scroll_content)
        box_layout.addWidget(scroll)
        card_layout.addWidget(changelog_box, 1)

        # Inline warning / error banner (hidden until needed)
        self.lbl_banner = QLabel("")
        self.lbl_banner.setObjectName("WarningBanner")
        self.lbl_banner.setWordWrap(True)
        self.lbl_banner.setVisible(False)
        card_layout.addWidget(self.lbl_banner)

        # Progress container (hidden until downloading)
        self.progress_container = QWidget()
        prog_layout = QVBoxLayout(self.progress_container)
        prog_layout.setContentsMargins(0, 2, 0, 2)
        prog_layout.setSpacing(6)

        self.lbl_progress = QLabel("")
        self.lbl_progress.setObjectName("ProgressStatus")
        self.lbl_progress.setWordWrap(True)
        prog_layout.addWidget(self.lbl_progress)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("UpdateProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        prog_layout.addWidget(self.progress_bar)

        self.progress_container.setVisible(False)
        card_layout.addWidget(self.progress_container)

        outer.addWidget(card, 1)

        # Action button row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_skip = QPushButton("Bỏ qua bản này")
        self.btn_skip.setObjectName("SkipVersionBtn")
        self.btn_skip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_skip.clicked.connect(self._on_skip_clicked)
        if self._manifest.mandatory:
            self.btn_skip.setVisible(False)
        btn_row.addWidget(self.btn_skip)

        btn_row.addStretch(1)

        self.btn_later = QPushButton("Thoát ứng dụng" if self._manifest.mandatory else "Để sau")
        self.btn_later.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_later.clicked.connect(self._on_later_or_cancel_clicked)
        btn_row.addWidget(self.btn_later)

        self.btn_update = QPushButton("Cập nhật ngay")
        self.btn_update.setObjectName("PrimaryUpdateBtn")
        self.btn_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update.setDefault(True)
        self.btn_update.clicked.connect(self._on_update_clicked)
        btn_row.addWidget(self.btn_update)

        outer.addLayout(btn_row)

    def _show_banner(self, message: str, *, is_error: bool = False) -> None:
        self.lbl_banner.setObjectName("ErrorBanner" if is_error else "WarningBanner")
        # Re-polish so QSS updates when switching between WarningBanner and ErrorBanner
        self.lbl_banner.style().unpolish(self.lbl_banner)
        self.lbl_banner.style().polish(self.lbl_banner)
        self.lbl_banner.setText(message)
        self.lbl_banner.setVisible(True)

    def _hide_banner(self) -> None:
        self.lbl_banner.setVisible(False)
        self.lbl_banner.setText("")

    def _set_downloading_state(self, downloading: bool) -> None:
        self.btn_update.setEnabled(not downloading)
        if not self._manifest.mandatory:
            self.btn_skip.setEnabled(not downloading)
        if downloading:
            self.btn_later.setText("Hủy tải")
            self.btn_later.setVisible(True)
            self.btn_later.setEnabled(True)
            self.progress_container.setVisible(True)
        else:
            self.btn_later.setText("Thoát ứng dụng" if self._manifest.mandatory else "Để sau")
            self.btn_later.setVisible(True)
            self.btn_later.setEnabled(True)

    def _is_downloading(self) -> bool:
        return self._download_thread is not None and self._download_thread.isRunning()

    def _on_update_clicked(self) -> None:
        if self._is_downloading():
            return

        self._hide_banner()

        try:
            if self._is_render_busy_cb():
                self._show_banner(
                    "Đang có video render — vui lòng đợi render xong rồi cập nhật.",
                    is_error=False,
                )
                return
        except Exception as exc:
            logger.warning("[UpdateDialog] Render busy check failed: %s", exc)

        self._needs_elevation = False
        if not is_install_dir_writable():
            reply = QMessageBox.question(
                self,
                "Cần quyền Quản trị viên (UAC)",
                "Thư mục cài đặt EncoMie yêu cầu quyền Quản trị viên (Administrator) "
                "để cập nhật tệp.\n\nBạn có muốn tiếp tục với quyền Quản trị viên (UAC) không?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            self._needs_elevation = True

        self.progress_bar.setValue(0)
        self.lbl_progress.setText("Đang khởi tạo quá trình tải xuống...")
        self._set_downloading_state(True)

        worker = _UpdateDownloadThread(self._manifest)
        _ACTIVE_DOWNLOAD_THREADS.add(worker)
        worker.finished.connect(lambda w=worker: _ACTIVE_DOWNLOAD_THREADS.discard(w))
        worker.progress.connect(self._on_download_progress)
        worker.finished_ready.connect(self._on_download_ready)
        worker.failed.connect(self._on_download_failed)
        worker.cancelled.connect(self._on_download_cancelled)
        worker.finished.connect(self._on_thread_finished)
        self._download_thread = worker
        worker.start()

    def _on_download_progress(self, percent: int, status_text: str) -> None:
        self.progress_bar.setValue(max(0, min(100, int(percent))))
        self.lbl_progress.setText(status_text)

    def _on_download_ready(self, staging_dir: object) -> None:
        if not self.isVisible():
            return
        # Final render-busy guard right before launching external updater
        try:
            if self._is_render_busy_cb():
                self._set_downloading_state(False)
                self.progress_container.setVisible(False)
                self._show_banner(
                    "Đang có video render — vui lòng đợi render xong rồi cập nhật.",
                    is_error=False,
                )
                return
        except Exception:
            pass

        try:
            prepare_and_launch_updater(
                self._manifest,
                Path(staging_dir),
                current_version=self._current_version,
                elevate=self._needs_elevation,
            )
        except UpdateError as exc:
            self._set_downloading_state(False)
            self.progress_container.setVisible(False)
            err_text = str(exc)
            if "EncomieUpdater.exe" in err_text and "not found" in err_text.lower():
                friendly = (
                    "Không tìm thấy tệp EncomieUpdater.exe trong thư mục cài đặt "
                    "(chỉ hỗ trợ tự động cài đặt trên bản phát hành đóng gói)."
                )
            else:
                friendly = f"Không thể khởi chạy trình cập nhật: {err_text}"
            self._show_banner(friendly, is_error=True)
            return
        except Exception as exc:
            logger.exception("[UpdateDialog] Unexpected error launching updater")
            self._set_downloading_state(False)
            self.progress_container.setVisible(False)
            self._show_banner(f"Không thể khởi chạy trình cập nhật: {exc}", is_error=True)
            return

        self.update_launched = True
        self.accept()

    def _on_download_failed(self, error_msg: str) -> None:
        self._set_downloading_state(False)
        self.progress_container.setVisible(False)
        self._show_banner(error_msg, is_error=True)

    def _on_download_cancelled(self) -> None:
        self._set_downloading_state(False)
        self.progress_container.setVisible(False)
        self._show_banner("Đã hủy tải bản cập nhật.", is_error=False)

    def _on_thread_finished(self) -> None:
        if self._download_thread is not None:
            self._download_thread.deleteLater()
            self._download_thread = None

    def _on_later_or_cancel_clicked(self) -> None:
        if self._is_downloading():
            self.btn_later.setEnabled(False)
            self.lbl_progress.setText("Đang hủy tải xuống...")
            if self._download_thread is not None:
                self._download_thread.cancel()
            return
        self.reject()

    def _on_skip_clicked(self) -> None:
        if self._is_downloading() or self._manifest.mandatory:
            return
        self.skipped_version = self._manifest.version
        self.reject()

    def _stop_download_thread_safely(self) -> None:
        worker = self._download_thread
        if worker is not None:
            for sig in (worker.progress, worker.finished_ready, worker.failed, worker.cancelled):
                try:
                    sig.disconnect()
                except Exception:
                    pass
            if worker.isRunning():
                worker.cancel()
                worker.wait(5000)
            self._download_thread = None

    def keyPressEvent(self, event) -> None:
        if self._manifest.mandatory and event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)

    def reject(self) -> None:
        self._stop_download_thread_safely()
        super().reject()

    def closeEvent(self, event) -> None:
        self._stop_download_thread_safely()
        super().closeEvent(event)
