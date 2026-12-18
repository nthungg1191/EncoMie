"""
PyQt6 License Dialogs for EncoMie Desktop App.
Provides activation input dialog and license info status dialog.
"""

from datetime import datetime

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QMessageBox, QFrame, QProgressBar
)
from PyQt6.QtCore import QThread, pyqtSignal

from core.license_manager import LicenseManager, LicenseStatus, LicenseInfo


class ActivateWorker(QThread):
    finished_signal = pyqtSignal(object)

    def __init__(self, manager: LicenseManager, key: str):
        super().__init__()
        self.manager = manager
        self.key = key

    def run(self):
        try:
            info = self.manager.activate(self.key)
        except Exception as exc:
            info = LicenseInfo(
                status=LicenseStatus.SERVER_ERROR,
                raw_data={"error": {"message": str(exc)}},
            )
        self.finished_signal.emit(info)


class _DeactivateWorker(QThread):
    finished_signal = pyqtSignal(bool)

    def __init__(self, manager: LicenseManager):
        super().__init__()
        self.manager = manager

    def run(self):
        ok = False
        try:
            ok = bool(self.manager.deactivate())
        except Exception:
            ok = False
        self.finished_signal.emit(ok)


class LicenseWindow(QDialog):
    """
    Activation Dialog for entering and activating License Keys.
    """

    def __init__(self, manager: LicenseManager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.result_info: LicenseInfo | None = None
        self.activated_info: LicenseInfo | None = None
        self._worker: ActivateWorker | None = None
        self._init_ui()

    def _init_ui(self):
        self.setWindowTitle("Kích Hoạt Bản Quyền - EncoMie")
        self.setMinimumSize(420, 300)
        self.resize(480, 320)
        from ui.theme import apply_dark_titlebar
        self.setStyleSheet("""
            QDialog {
                background-color: #111214;
                color: #eceef2;
                font-family: 'Plus Jakarta Sans', 'Segoe UI', sans-serif;
            }
            QLabel {
                color: #eceef2;
            }
            QLineEdit {
                background-color: #131417;
                border: 1px solid #31343d;
                border-radius: 5px;
                padding: 10px 14px;
                color: #e5993e;
                font-family: 'IBM Plex Mono', 'Consolas', monospace;
                font-size: 14px;
                font-weight: bold;
            }
            QLineEdit:focus {
                border: 1px solid #e5993e;
            }
            QPushButton#btnActivate {
                background-color: #e5993e;
                color: #111214;
                border: none;
                border-radius: 5px;
                padding: 11px 20px;
                font-size: 13px;
                font-weight: 700;
            }
            QPushButton#btnActivate:hover {
                background-color: #f0a850;
            }
            QPushButton#btnCancel {
                background-color: #212328;
                color: #9499a6;
                border: 1px solid #31343d;
                border-radius: 5px;
                padding: 11px 20px;
                font-size: 12.5px;
            }
            QPushButton#btnCancel:hover {
                background-color: #2a2d34;
                color: #eceef2;
            }
            QProgressBar {
                border: none;
                background-color: #18191c;
                height: 4px;
                border-radius: 2px;
            }
            QProgressBar::chunk {
                background-color: #e5993e;
            }
        """)
        apply_dark_titlebar(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        # Header Title
        import ui.theme as _theme
        title_lbl = QLabel("Vui Lòng Nhập License Key", self)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet(f"font-size: 18px; font-weight: bold; color: {_theme.C_TEXT};")
        layout.addWidget(title_lbl)

        desc_lbl = QLabel("Nhập mã kích hoạt của bạn (Ví dụ: ENCO-XXXX-XXXX-XXXX)", self)
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet("font-size: 12px; color: #94a3b8;")
        layout.addWidget(desc_lbl)

        # Key Input
        self.key_edit = QLineEdit(self)
        self.key_edit.setPlaceholderText("ENCO-XXXX-XXXX-XXXX")
        self.key_edit.setMaxLength(36)
        layout.addWidget(self.key_edit)

        # Status / Error Label
        self.status_lbl = QLabel("", self)
        self.status_lbl.setStyleSheet("font-size: 12px; color: #ef4444;")
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)

        # Progress Bar (hidden by default)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        layout.addStretch()

        # Buttons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)

        self.btn_cancel = QPushButton("Hủy", self)
        self.btn_cancel.setObjectName("btnCancel")
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel)

        self.btn_activate = QPushButton("Kích Hoạt", self)
        self.btn_activate.setObjectName("btnActivate")
        self.btn_activate.clicked.connect(self._start_activation)
        btn_layout.addWidget(self.btn_activate)

        layout.addLayout(btn_layout)
        _theme.retheme_widget_tree(self, include_root=True)

    def _start_activation(self):
        if self._worker is not None and self._worker.isRunning():
            return
        key = self.key_edit.text().strip()
        if not key:
            self.status_lbl.setText("Vui lòng nhập License Key.")
            return

        self.status_lbl.setText("")
        self.btn_activate.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.progress_bar.setVisible(True)

        self._worker = ActivateWorker(self.manager, key)
        self.worker = self._worker
        self._worker.finished_signal.connect(self._on_activation_finished)
        self._worker.start()

    def _on_activation_finished(self, info: LicenseInfo):
        if self._worker is not None:
            self._worker.wait(2000)
        self.progress_bar.setVisible(False)
        self.btn_activate.setEnabled(True)
        self.btn_cancel.setEnabled(True)

        if info is None:
            self.status_lbl.setText("Không thể kết nối đến máy chủ xác thực. Vui lòng kiểm tra lại mạng.")
            return

        if info.is_valid or info.status == LicenseStatus.VALID:
            self.result_info = info
            self.activated_info = info
            QMessageBox.information(
                self,
                "Thành Công",
                "Kích hoạt bản quyền ứng dụng EncoMie thành công!"
            )
            self.accept()
        elif info.status == LicenseStatus.REVOKED:
            self.status_lbl.setText("License key này đã bị thu hồi.")
        elif info.status == LicenseStatus.EXPIRED:
            self.status_lbl.setText("License key này đã hết hạn sử dụng.")
        elif info.status == LicenseStatus.SERVER_ERROR:
            self.status_lbl.setTextFormat(Qt.TextFormat.PlainText)
            raw = info.raw_data if isinstance(getattr(info, "raw_data", None), dict) else {}
            err_obj = raw.get("error") if isinstance(raw.get("error"), dict) else {}
            if err_obj.get("code") == "MAINTENANCE":
                m_msg = " ".join(
                    str(err_obj.get("message") or "Hệ thống đang bảo trì. Vui lòng thử lại sau.").split()
                )[:240]
                details = err_obj.get("details") if isinstance(err_obj.get("details"), dict) else {}
                eta = " ".join(str(details.get("eta") or "").split())[:64]
                if eta:
                    m_msg = f"{m_msg} (Dự kiến xong: {eta})"
                self.status_lbl.setText(f"🛠️ {m_msg}")
            else:
                self.status_lbl.setText("Không thể kết nối đến máy chủ xác thực. Vui lòng kiểm tra lại mạng.")
        else:
            raw = info.raw_data if isinstance(getattr(info, "raw_data", None), dict) else {}
            err_obj = raw.get("error") if isinstance(raw.get("error"), dict) else {}
            msg = err_obj.get("message") or "License Key không hợp lệ hoặc đã dùng ở máy khác."
            self.status_lbl.setText(str(msg))

    def reject(self):
        if self._worker is not None and self._worker.isRunning():
            return
        super().reject()

    def closeEvent(self, event):
        if self._worker is not None and self._worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)


class LicenseInfoDialog(QDialog):
    """
    Dialog displaying active license information and Machine HWID.
    """

    def __init__(self, manager: LicenseManager, info: LicenseInfo, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.info = info
        self.deactivated = False
        self._worker: _DeactivateWorker | None = None
        self._init_ui()

    def _init_ui(self):
        self.setWindowTitle("Thông Tin Bản Quyền - EncoMie Pro")
        self.setMinimumSize(420, 390)
        self.resize(480, 430)
        from ui.theme import apply_dark_titlebar
        self.setStyleSheet("""
            QDialog {
                background-color: #111214;
                color: #eceef2;
                font-family: 'Plus Jakarta Sans', 'Segoe UI', sans-serif;
            }
            QLabel {
                color: #eceef2;
                font-size: 13px;
            }
            QFrame#infoFrame {
                background-color: #18191c;
                border: 1px solid #26282e;
                border-radius: 6px;
            }
            QPushButton#btnDeactivate {
                background-color: rgba(217, 92, 92, 0.14);
                border: 1px solid rgba(217, 92, 92, 0.40);
                color: #ef8686;
                border-radius: 5px;
                padding: 9px 18px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton#btnDeactivate:hover {
                background-color: #d95c5c;
                color: #ffffff;
            }
            QPushButton#btnClose {
                background-color: #e5993e;
                color: #111214;
                border: none;
                border-radius: 5px;
                padding: 9px 24px;
                font-weight: 700;
                font-size: 12px;
            }
            QPushButton#btnClose:hover {
                background-color: #f0a850;
            }
        """)
        apply_dark_titlebar(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        header_lay = QHBoxLayout()
        icon_lbl = QLabel("🛡️", self)
        icon_lbl.setMinimumWidth(36)
        icon_lbl.setToolTip("Bản quyền ứng dụng")
        icon_lbl.setStyleSheet("font-size: 24px;")
        header_lay.addWidget(icon_lbl)

        import ui.theme as _theme
        title = QLabel("Thông Tin Bản Quyền Ứng Dụng", self)
        title.setWordWrap(True)
        title.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {_theme.C_TEXT};")
        header_lay.addWidget(title)
        header_lay.addStretch()
        layout.addLayout(header_lay)

        frame = QFrame(self)
        frame.setObjectName("infoFrame")
        f_lay = QVBoxLayout(frame)
        f_lay.setContentsMargins(18, 16, 18, 16)
        f_lay.setSpacing(12)

        key_val = getattr(self.info, 'key', '') or 'Chưa xác định'
        
        # Determine status icon, text & color dynamically based on LicenseStatus
        status_enum = getattr(self.info, 'status', None)
        if self.info.is_valid or status_enum == LicenseStatus.VALID:
            status_icon = "🟢"
            status_display = "Hợp Lệ (Active)"
            status_color = "#10b981"  # Emerald Green
        elif status_enum == LicenseStatus.EXPIRED:
            status_icon = "🟠"
            status_display = "Đã Hết Hạn (Expired)"
            status_color = "#f97316"  # Vibrant Orange
        elif status_enum == LicenseStatus.REVOKED:
            status_icon = "🔴"
            status_display = "Đã Thu Hồi (Revoked)"
            status_color = "#ef4444"  # Bright Red
        elif status_enum == LicenseStatus.SECURITY_VIOLATION:
            status_icon = "⚠️"
            status_display = "Vi Phạm Bảo Mật (Security Alert)"
            status_color = "#dc2626"  # Dark Red
        elif status_enum == LicenseStatus.NOT_FOUND:
            status_icon = "⚪"
            status_display = "Chưa Kích Hoạt (Not Activated)"
            status_color = _theme.C_TEXT_MUTED
        elif status_enum == LicenseStatus.SERVER_ERROR:
            status_icon = "🟡"
            status_display = "Không Thể Kết Nối Máy Chủ"
            status_color = "#b45309" if _theme.is_light_theme() else "#eab308"
        else:
            status_icon = "🔴"
            status_display = "Không Hợp Lệ (Invalid)"
            status_color = "#ef4444"  # Red
        
        # Format Dates
        created_val = "Không xác định"
        if getattr(self.info, 'created_at', None):
            created_val = self.info.created_at.strftime("%d/%m/%Y")
        elif self.info.raw_data.get("created_at"):
            try:
                dt = datetime.fromisoformat(self.info.raw_data["created_at"].replace("Z", "+00:00"))
                created_val = dt.strftime("%d/%m/%Y")
            except Exception:
                pass

        expires_val = "Vĩnh viễn (Lifetime)"
        if getattr(self.info, 'expires_at', None):
            expires_val = self.info.expires_at.strftime("%d/%m/%Y")
        elif self.info.raw_data.get("expires_at"):
            try:
                dt = datetime.fromisoformat(self.info.raw_data["expires_at"].replace("Z", "+00:00"))
                expires_val = dt.strftime("%d/%m/%Y")
            except Exception:
                pass

        max_devices_val = getattr(self.info, 'max_devices', 1) or 1
        machine_id_val = getattr(self.info, 'machine_id', '') or ''
        machine_preview = f"{machine_id_val[:8]}...{machine_id_val[-4:]}" if len(machine_id_val) > 12 else (machine_id_val or "Chưa bind")

        # Plan / gói bản quyền (từ features trong token đã ký, không phải từ is_valid)
        plan_val = (getattr(self.info, 'plan', '') or '').lower()
        plan_icon, plan_display, plan_color = {
            'pro': ("💎", "Pro", "#2563eb" if _theme.is_light_theme() else "#3b82f6"),
        }.get(plan_val, ("🆓", "Free", _theme.C_TEXT_MUTED))
        features = getattr(self.info, 'features', None) or {}
        feature_bits = []
        if features.get("gpu"):
            feature_bits.append("Tăng tốc GPU")
        max_layers = features.get("max_layers")
        if max_layers:
            feature_bits.append(f"{max_layers} layer")
        max_videos = features.get("max_videos")
        if max_videos is not None and max_videos >= 0:
            try:
                from core.render_quota import today_count
                _k = getattr(self.info, "key", "") or ""
                feature_bits.append(f"{today_count(_k)}/{max_videos} video hôm nay")
            except Exception:
                feature_bits.append(f"{max_videos} video/ngày")
        plan_suffix = f" &nbsp;<font color='#64748b' style='font-size: 11px;'>({', '.join(feature_bits)})</font>" if feature_bits else ""

        key_color = "#0284c7" if _theme.is_light_theme() else "#38bdf8"
        val_color = _theme.C_TEXT
        muted_color = _theme.C_TEXT_MUTED
        info_lines = [
            f"<b>🔑 Mã License Key:</b> &nbsp;<font color='{key_color}' style='font-family: monospace; font-size: 14px;'>{key_val}</font>",
            f"<b>{status_icon} Trạng thái:</b> &nbsp;<font color='{status_color}'><b>{status_display}</b></font>",
            f"<b>{plan_icon} Gói:</b> &nbsp;<font color='{plan_color}'><b>{plan_display}</b></font>{plan_suffix}",
            f"<b>📅 Ngày bắt đầu:</b> &nbsp;<font color='{val_color}'>{created_val}</font>",
            f"<b>⏳ Ngày hết hạn:</b> &nbsp;<font color='#d97706'><b>{expires_val}</b></font>",
            f"<b>🖥️ Số thiết bị tối đa:</b> &nbsp;<font color='{val_color}'>{max_devices_val} Máy</font>",
            f"<b>🆔 Mã máy (HWID):</b> &nbsp;<font color='{muted_color}' style='font-family: monospace;'>{machine_preview}</font>",
        ]
        for text in info_lines:
            label = QLabel(text)
            label.setWordWrap(True)
            f_lay.addWidget(label)

        layout.addWidget(frame)

        btn_lay = QHBoxLayout()
        self.btn_deact = QPushButton("Hủy Kích Hoạt Máy", self)
        self.btn_deact.setObjectName("btnDeactivate")
        self.btn_deact.clicked.connect(self._deactivate)
        btn_lay.addWidget(self.btn_deact)

        btn_lay.addStretch()

        self.btn_close = QPushButton("Đóng", self)
        self.btn_close.setObjectName("btnClose")
        self.btn_close.clicked.connect(self.accept)
        btn_lay.addWidget(self.btn_close)

        layout.addLayout(btn_lay)
        _theme.retheme_widget_tree(self, include_root=True)

    def _deactivate(self):
        if self._worker is not None and self._worker.isRunning():
            return
        reply = QMessageBox.question(
            self,
            "Xác Nhận Hủy Kích Hoạt",
            "Bạn có chắc chắn muốn hủy kích hoạt bản quyền trên máy tính này?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.btn_deact.setEnabled(False)
            self.btn_close.setEnabled(False)
            self.btn_deact.setText("Đang hủy kích hoạt...")
            self._worker = _DeactivateWorker(self.manager)
            self._worker.finished_signal.connect(self._on_deactivate_finished)
            self._worker.start()

    def _on_deactivate_finished(self, _ok: bool):
        if self._worker is not None:
            self._worker.wait(2000)
        self.deactivated = True
        QMessageBox.information(self, "Đã Hủy", "Bản quyền đã được hủy kích hoạt thành công!")
        self.accept()

    def reject(self):
        if self._worker is not None and self._worker.isRunning():
            return
        super().reject()

    def closeEvent(self, event):
        if self._worker is not None and self._worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)
