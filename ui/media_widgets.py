"""Reusable media selection, pair-table, and background video frame extraction helpers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from PyQt6.QtCore import QObject, QRunnable, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from core.app_paths import get_ffmpeg_path, get_ffprobe_path
from core.video_processor import FilePair
from ui.theme import (
    C_ACCENT,
    C_BG,
    C_BORDER,
    C_CONTROL_BORDER,
    C_DANGER,
    C_ELEVATED_BG,
    C_HOVER,
    C_RAISED_BG,
    C_SUCCESS,
    C_TEXT,
    C_TEXT_MUTED,
    C_WARNING,
)


class FolderPicker(QWidget):
    """A label + line edit + browse button row."""

    def __init__(self, label: str, placeholder: str = "", parent=None):
        super().__init__(parent)
        self._mode = "folder"
        self._selected_files: list[str] = []
        self._file_filter = "All files (*.*)"
        self._dialog_title = "Chọn file"

        self.setStyleSheet(
            f"FolderPicker {{ background-color: {C_BG}; border: 1px solid {C_BORDER}; border-radius: 5px; padding: 3px 5px; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 4, 7, 4)
        lay.setSpacing(7)

        self.lbl = QLabel(label, self)
        self.lbl.setMinimumWidth(max(58, self.lbl.sizeHint().width() + 4))
        self.lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.lbl.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {C_TEXT_MUTED}; background: transparent; border: none;")

        self.edit = QLineEdit(self)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setReadOnly(True)
        self.edit.textChanged.connect(self.edit.setToolTip)
        self.edit.setMinimumWidth(84)
        self.edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.edit.setStyleSheet(
            f"QLineEdit {{ font-size: 11px; padding: 4px 8px; background-color: {C_ELEVATED_BG}; "
            f"border: 1px solid {C_CONTROL_BORDER}; border-radius: 4px; color: {C_TEXT}; }}"
        )

        self.btn = QPushButton("Chọn", self)
        self.btn.setMinimumWidth(56)
        self.btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn.setStyleSheet(
            f"QPushButton {{ font-size: 11px; padding: 4px 8px; background-color: {C_RAISED_BG}; "
            f"border: 1px solid {C_CONTROL_BORDER}; border-radius: 4px; color: {C_TEXT}; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {C_HOVER}; border-color: {C_ACCENT}; color: {C_ACCENT}; }}"
        )
        self.btn.clicked.connect(self._browse)

        lay.addWidget(self.lbl)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.btn)

    def set_mode(self, mode: str):
        self._mode = mode
        if mode == "files":
            self._selected_files = []

    def set_file_dialog(self, dialog_title: str, file_filter: str):
        self._dialog_title = dialog_title
        self._file_filter = file_filter

    def _browse(self):
        current = self.edit.text() or os.path.expanduser("~")
        if self._mode == "files":
            if self._selected_files:
                current = str(Path(self._selected_files[0]).parent)
            elif current and Path(current).exists() and Path(current).is_file():
                current = str(Path(current).parent)
            files, _ = QFileDialog.getOpenFileNames(
                self,
                self._dialog_title,
                current,
                self._file_filter,
            )
            if files:
                self._selected_files = files
                if len(files) == 1:
                    self.edit.setText(Path(files[0]).name)
                else:
                    self.edit.setText(f"Đã chọn {len(files)} file")
                if hasattr(self, "_callback"):
                    self._callback(files)
            return

        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục", current)
        if folder:
            self.edit.setText(folder)
            if hasattr(self, "_callback"):
                self._callback(folder)

    def set_callback(self, fn):
        self._callback = fn

    def value(self) -> str:
        try:
            return self.edit.text()
        except Exception:
            return ""

    def set_value(self, v: str):
        try:
            self.edit.setText(v)
        except Exception:
            pass

    def selected_files(self) -> list[str]:
        return list(self._selected_files)

    def set_selected_files(self, files: list[str]):
        self._selected_files = list(files)
        try:
            if not files:
                self.edit.clear()
            elif len(files) == 1:
                self.edit.setText(Path(files[0]).name)
            else:
                self.edit.setText(f"Đã chọn {len(files)} file")
        except Exception:
            pass


class PairTable(QTableWidget):
    """Table showing matched audio↔SRT file pairs."""

    COLS = ["#", "MEDIA", "PHỤ ĐỀ", "TRẠNG THÁI"]

    def __init__(self, parent=None):
        super().__init__(0, len(self.COLS), parent)
        self.setHorizontalHeaderLabels(self.COLS)
        header_tips = ("Số thứ tự", "Tệp audio hoặc video", "Tệp phụ đề SRT", "Trạng thái ghép cặp")
        for column, tip in enumerate(header_tips):
            self.horizontalHeaderItem(column).setToolTip(tip)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(26)
        hdr = self.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.setStretchLastSection(False)
        hdr.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setColumnWidth(0, 42)
        self.setColumnWidth(3, 100)

    def load_pairs(self, pairs: list[FilePair], unchecked_paths: set = None):
        if unchecked_paths is None:
            unchecked_paths = set()
        self.blockSignals(True)
        try:
            self.setRowCount(0)
            for pair in pairs:
                row = self.rowCount()
                self.insertRow(row)

                try:
                    idx_num = int(pair.index)
                    idx_str = str(idx_num)
                except (ValueError, TypeError):
                    idx_str = str(pair.index)

                item_idx = self._cell(idx_str, center=True, checkable=pair.matched)
                if pair.audio_path:
                    item_idx.setData(Qt.ItemDataRole.UserRole, pair.audio_path)
                if pair.audio_path in unchecked_paths:
                    item_idx.setCheckState(Qt.CheckState.Unchecked)
                self.setItem(row, 0, item_idx)

                import ui.theme as _theme
                item_audio = self._cell(Path(pair.audio_path).name if pair.audio_path else "—")
                item_audio.setForeground(QColor(_theme.C_TEXT))
                self.setItem(row, 1, item_audio)

                item_srt = self._cell(Path(pair.srt_path).name if pair.srt_path else "—")
                item_srt.setForeground(QColor(_theme.C_TEXT_MUTED))
                self.setItem(row, 2, item_srt)

                if not pair.audio_path:
                    status_text = "Thiếu media"
                    status_kind = "danger"
                elif not pair.srt_path:
                    status_text = "Thiếu SRT"
                    status_kind = "danger"
                elif pair.error == "Lệch file":
                    status_text = "Lệch file"
                    status_kind = "warning"
                elif pair.matched:
                    status_text = "Khớp"
                    status_kind = "success"
                else:
                    status_text = f"{pair.error}"
                    status_kind = "danger"

                status_color_map = {
                    "success": _theme.C_SUCCESS,
                    "warning": _theme.C_WARNING,
                    "danger": _theme.C_DANGER,
                }
                status_item = self._cell(status_text, center=True)
                status_item.setData(Qt.ItemDataRole.UserRole + 1, status_kind)
                status_item.setForeground(QColor(status_color_map[status_kind]))
                self.setItem(row, 3, status_item)
        finally:
            self.blockSignals(False)

    def retheme_items(self) -> None:
        """Re-apply foreground colors on existing table cells after a live theme change."""
        import ui.theme as _theme
        status_color_map = {
            "success": _theme.C_SUCCESS,
            "warning": _theme.C_WARNING,
            "danger": _theme.C_DANGER,
        }
        for row in range(self.rowCount()):
            item_audio = self.item(row, 1)
            if item_audio is not None:
                item_audio.setForeground(QColor(_theme.C_TEXT))
            item_srt = self.item(row, 2)
            if item_srt is not None:
                item_srt.setForeground(QColor(_theme.C_TEXT_MUTED))
            status_item = self.item(row, 3)
            if status_item is not None:
                kind = status_item.data(Qt.ItemDataRole.UserRole + 1)
                if kind in status_color_map:
                    status_item.setForeground(QColor(status_color_map[kind]))

    @staticmethod
    def _cell(text: str, center: bool = False, checkable: bool = False) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setToolTip(text)
        if center:
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if checkable:
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
        return item


def _extract_video_frame(video_path: str, timestamp: str | None = None) -> QImage | None:
    """
    Extract a single frame from a video file using ffmpeg piped directly to stdout
    as BMP (zero temp files). Returns a QImage, or None on failure.
    Uses the middle of the video by default (more representative than start).
    """
    if not os.path.exists(video_path):
        return None

    ffmpeg_path = get_ffmpeg_path()
    ffprobe_path = get_ffprobe_path()
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    try:
        if timestamp is None:
            probe_result = subprocess.run(
                [
                    ffprobe_path, "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    video_path,
                ],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                creationflags=creationflags,
            )
            try:
                duration = float(probe_result.stdout.strip())
                timestamp = duration / 2.0 if duration > 0 else 0.0
            except (ValueError, OSError):
                timestamp = 5.0

        cmd = [
            ffmpeg_path,
            "-v", "error",
            "-ss", str(timestamp),
            "-i", video_path,
            "-frames:v", "1",
            "-f", "image2pipe",
            "-vcodec", "bmp",
            "-",
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=30,
            creationflags=creationflags,
        )
        if result.returncode != 0 or not result.stdout:
            return None

        img = QImage()
        if not img.loadFromData(result.stdout, "BMP") or img.isNull():
            return None
        return img
    except Exception:
        return None


class FrameExtractSignals(QObject):
    loaded = pyqtSignal(str, QImage)  # path, image


class FrameExtractTask(QRunnable):
    def __init__(self, video_path: str):
        super().__init__()
        self.video_path = video_path
        self.signals = FrameExtractSignals()

    def run(self):
        img = QImage()
        try:
            extracted = _extract_video_frame(self.video_path)
            if extracted is not None and not extracted.isNull():
                img = extracted
        except Exception:
            img = QImage()
        finally:
            try:
                self.signals.loaded.emit(self.video_path, img)
            except RuntimeError:
                pass
