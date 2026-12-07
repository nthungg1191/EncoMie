"""
Compact Lumetri Color (Lite) panel (Pro) — shared by Background and Layers L1-L5.

Header toggle enables/collapses the body. Inside:
  - 1-click Preset pills (Default, Dark Horror, Noir B&W, Cold Night, Warm Cinema)
  - Compact sub-tabs: Basic Correction | Curves (M/R/G/B) [| Vignette]
  - Double-click any slider to reset it to its neutral default.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.color_lut import LUMETRI_PRESETS, LUMETRI_PRESET_MAP
from core.video_processor import ColorGrade
from ui.curve_editor import CurveEditor

_CHANNELS = [("m", "Master"), ("r", "R"), ("g", "G"), ("b", "B")]

_SLIDER_QSS = (
    "QSlider::groove:horizontal { height: 4px; background: #2a2d34; border-radius: 2px; }"
    "QSlider::sub-page:horizontal { background: #e5993e; border-radius: 2px; }"
    "QSlider::handle:horizontal { background: #e5993e; border: 2px solid #111214;"
    " width: 10px; height: 10px; margin: -4px 0; border-radius: 7px; }"
    "QSlider::handle:horizontal:hover { background: #f0a850; }"
    "QSlider::handle:horizontal:disabled { background: #555966; }"
)


class _ResettableSlider(QSlider):
    """Horizontal slider that resets to `default_value` on double-click."""

    def __init__(self, default_value: int, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._default_value = default_value
        self.setStyleSheet(_SLIDER_QSS)
        self.setFixedHeight(18)

    def mouseDoubleClickEvent(self, event):
        if self.isEnabled():
            self.setValue(self._default_value)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _SliderRow(QWidget):
    """Compact labeled slider with live value readout and double-click reset."""

    valueChanged = pyqtSignal(float)

    def __init__(
        self,
        label: str,
        min_val: float,
        max_val: float,
        default_val: float,
        *,
        scale: float = 1.0,
        fmt=None,
        parent=None,
    ):
        super().__init__(parent)
        self._scale = float(scale)
        self._default_val = float(default_val)
        self._fmt = fmt or (lambda v: f"{v:+.0f}" if v != 0 else "0")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        self._lbl = QLabel(label, self)
        self._lbl.setStyleSheet("font-size: 10px; color: #9499a6; border: none;")
        top.addWidget(self._lbl, 1)

        self._val_lbl = QLabel(self._fmt(default_val), self)
        self._val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._val_lbl.setStyleSheet("font-size: 10px; color: #eceef2; font-family: Consolas, monospace; border: none;")
        top.addWidget(self._val_lbl, 0)
        lay.addLayout(top)

        self._slider = _ResettableSlider(int(round(default_val * self._scale)), self)
        self._slider.setRange(int(round(min_val * self._scale)), int(round(max_val * self._scale)))
        self._slider.setValue(int(round(default_val * self._scale)))
        self._slider.setToolTip("Double-click để đưa về mặc định")
        self._slider.valueChanged.connect(self._on_raw_changed)
        lay.addWidget(self._slider)

    def _on_raw_changed(self, raw: int):
        v = raw / self._scale
        self._val_lbl.setText(self._fmt(v))
        self.valueChanged.emit(v)

    def value(self) -> float:
        return self._slider.value() / self._scale

    def set_value(self, v: float):
        raw = int(round(float(v) * self._scale))
        self._slider.blockSignals(True)
        self._slider.setValue(raw)
        self._slider.blockSignals(False)
        self._val_lbl.setText(self._fmt(self.value()))

    def reset(self):
        self.set_value(self._default_val)


class ColorGradePanel(QWidget):
    changed = pyqtSignal()
    beforeAfterToggled = pyqtSignal(bool)

    def __init__(
        self,
        parent=None,
        *,
        show_vignette: bool = False,
        show_before_after: bool = False,
        title: str = "Màu sắc (Lumetri)",
    ):
        super().__init__(parent)
        self._locked = False
        self._desired_enabled = False
        self._show_vignette = bool(show_vignette)
        self._show_before_after = bool(show_before_after)
        self._title = title
        self._active_preset = ""
        self._suppress_signals = False
        self._preset_buttons: dict[str, QPushButton] = {}
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # Header row: [x] Màu sắc (Lumetri) [PRO]  ...  [Đặt lại]
        head = QHBoxLayout()
        head.setSpacing(5)
        self.chk_enabled = QCheckBox(self._title)
        self.chk_enabled.setStyleSheet("font-size: 11px; font-weight: bold;")
        self.chk_enabled.toggled.connect(self._on_toggle)
        head.addWidget(self.chk_enabled)

        self._pro_badge = QLabel("PRO")
        self._pro_badge.setStyleSheet(
            "font-size: 9px; font-weight: 700; color: #e5993e; background: #382c1e;"
            " border: 1px solid #6e4e24; border-radius: 3px; padding: 1px 4px;"
        )
        head.addWidget(self._pro_badge)
        head.addStretch(1)

        self.btn_reset = QPushButton("Đặt lại")
        self.btn_reset.setFixedHeight(20)
        self.btn_reset.setStyleSheet("font-size: 10px; padding: 0 7px;")
        self.btn_reset.clicked.connect(self._reset_all)
        head.addWidget(self.btn_reset)
        root.addLayout(head)

        # Compact Free-tier notice (hidden when Pro)
        self._lock_banner = QLabel("Tính năng gói Pro — nâng cấp để mở chỉnh màu Lumetri.")
        self._lock_banner.setWordWrap(True)
        self._lock_banner.setStyleSheet(
            "font-size: 10px; color: #d8b482; background: #241c14;"
            " border: 1px solid #594122; border-radius: 4px; padding: 5px 7px;"
        )
        self._lock_banner.setVisible(False)
        root.addWidget(self._lock_banner)

        # Collapsible body
        self._body = QWidget()
        body = QVBoxLayout(self._body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)

        # 1-click Presets grid (2 rows, wraps cleanly even on narrow 1100x650)
        preset_head = QHBoxLayout()
        preset_head.setContentsMargins(0, 0, 0, 0)
        preset_head.setSpacing(4)
        lbl_p = QLabel("Preset nhanh:")
        lbl_p.setStyleSheet("font-size: 10px; color: #9499a6; border: none;")
        preset_head.addWidget(lbl_p)
        preset_head.addStretch(1)
        if self._show_before_after:
            self.btn_before_after = QPushButton("Trước / Sau")
            self.btn_before_after.setCheckable(True)
            self.btn_before_after.setFixedHeight(20)
            self.btn_before_after.setToolTip("So sánh ảnh nền gốc (trái) và ảnh đã chỉnh màu (phải)")
            self.btn_before_after.setStyleSheet(
                "QPushButton { font-size: 10px; padding: 0 7px; border: 1px solid #31343d;"
                " border-radius: 3px; background: #212328; color: #9499a6; }"
                "QPushButton:checked { background: #382c1e; color: #e5993e; border-color: #e5993e; font-weight: 700; }"
            )
            self.btn_before_after.toggled.connect(self.beforeAfterToggled.emit)
            preset_head.addWidget(self.btn_before_after)
        else:
            self.btn_before_after = None
        body.addLayout(preset_head)

        preset_grid = QGridLayout()
        preset_grid.setContentsMargins(0, 0, 0, 0)
        preset_grid.setHorizontalSpacing(4)
        preset_grid.setVerticalSpacing(4)
        for idx, p in enumerate(LUMETRI_PRESETS):
            btn = QPushButton(p["label"])
            btn.setCheckable(True)
            btn.setFixedHeight(22)
            btn.setStyleSheet(
                "QPushButton { font-size: 10px; padding: 0 5px; border: 1px solid #31343d;"
                " border-radius: 3px; background: #131417; color: #9499a6; }"
                "QPushButton:hover { border-color: #5c6270; color: #eceef2; }"
                "QPushButton:checked { background: #382c1e; color: #e5993e; border-color: #e5993e; font-weight: 700; }"
            )
            pid = p["id"]
            btn.clicked.connect(lambda _c, k=pid: self.apply_preset(k))
            self._preset_buttons[pid] = btn
            row, col = divmod(idx, 3)
            preset_grid.addWidget(btn, row, col)
        body.addLayout(preset_grid)

        # Compact sub-tabs: Cơ bản | Curves [| Vignette]
        sub_bar = QFrame()
        sub_bar.setStyleSheet("QFrame { background: #131417; border: 1px solid #26282e; border-radius: 4px; }")
        sub_lay = QHBoxLayout(sub_bar)
        sub_lay.setContentsMargins(2, 2, 2, 2)
        sub_lay.setSpacing(2)
        self._subtab_group = QButtonGroup(self)
        self._subtab_group.setExclusive(True)
        self._stack = QStackedWidget()

        tab_specs = [("Cơ bản", 0), ("Curves", 1)]
        if self._show_vignette:
            tab_specs.append(("Vignette", 2))
        for label, idx in tab_specs:
            tb = QPushButton(label)
            tb.setCheckable(True)
            tb.setFixedHeight(22)
            tb.setStyleSheet(
                "QPushButton { font-size: 10px; font-weight: 600; border: none; border-radius: 3px;"
                " background: transparent; color: #9499a6; padding: 0 6px; }"
                "QPushButton:checked { background: #e5993e; color: #111214; font-weight: 700; }"
            )
            tb.clicked.connect(lambda _c, i=idx: self._stack.setCurrentIndex(i))
            self._subtab_group.addButton(tb, idx)
            sub_lay.addWidget(tb, 1)
            if idx == 0:
                tb.setChecked(True)
        body.addWidget(sub_bar)

        # -- Page 0: Basic Correction --
        p_basic = QWidget()
        b_lay = QVBoxLayout(p_basic)
        b_lay.setContentsMargins(0, 2, 0, 0)
        b_lay.setSpacing(4)
        self.sl_exposure = _SliderRow(
            "Phơi sáng (Exposure)", -2.5, 2.0, 0.0, scale=20.0,
            fmt=lambda v: f"{v:+.2f}" if abs(v) > 1e-4 else "0.00",
        )
        self.sl_contrast = _SliderRow("Tương phản (Contrast)", -60, 80, 0.0)
        self.sl_highlights = _SliderRow("Vùng sáng (Highlights)", -100, 100, 0.0)
        self.sl_shadows = _SliderRow("Vùng tối (Shadows)", -100, 100, 0.0)
        self.sl_saturation = _SliderRow(
            "Bão hòa (Saturation)", 0, 200, 100.0, fmt=lambda v: f"{v:.0f} %",
        )
        self.sl_temperature = _SliderRow("Nhiệt màu (Temp)", -100, 100, 0.0)
        for sl in (
            self.sl_exposure,
            self.sl_contrast,
            self.sl_highlights,
            self.sl_shadows,
            self.sl_saturation,
            self.sl_temperature,
        ):
            sl.valueChanged.connect(self._on_param_edited)
            b_lay.addWidget(sl)
        b_lay.addStretch(1)
        self._stack.addWidget(p_basic)

        # -- Page 1: Curves (reuses existing CurveEditor) --
        p_curves = QWidget()
        c_lay = QVBoxLayout(p_curves)
        c_lay.setContentsMargins(0, 2, 0, 0)
        c_lay.setSpacing(4)
        ch_row = QHBoxLayout()
        ch_row.setSpacing(3)
        self._ch_group = QButtonGroup(self)
        self._ch_group.setExclusive(True)
        for key, label in _CHANNELS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setFixedHeight(20)
            b.setStyleSheet(
                "QPushButton { font-size: 10px; padding: 0 6px; border: 1px solid #31343d;"
                " border-radius: 3px; background: #131417; color: #9499a6; }"
                "QPushButton:checked { background: #e5993e; color: #111214; border-color: #e5993e; font-weight: 700; }"
            )
            b.clicked.connect(lambda _c, k=key: self._editor.set_channel(k))
            self._ch_group.addButton(b)
            ch_row.addWidget(b)
            if key == "m":
                b.setChecked(True)
        ch_row.addStretch(1)
        self._btn_reset_ch = QPushButton("Xóa kênh")
        self._btn_reset_ch.setFixedHeight(20)
        self._btn_reset_ch.setStyleSheet("font-size: 10px; padding: 0 6px;")
        self._btn_reset_ch.clicked.connect(self._reset_channel)
        ch_row.addWidget(self._btn_reset_ch)
        c_lay.addLayout(ch_row)

        self._editor = CurveEditor()
        self._editor.changed.connect(self._on_param_edited)
        c_lay.addWidget(self._editor)

        hint = QLabel("Chạm đường cong để thêm điểm · kéo ra ngoài để xóa")
        hint.setStyleSheet("font-size: 9px; color: #8e8e93;")
        c_lay.addWidget(hint)
        c_lay.addStretch(1)
        self._stack.addWidget(p_curves)

        # -- Page 2: Vignette (instantiated only when enabled to avoid orphaned widgets) --
        self.sl_vig_amount = None
        self.sl_vig_midpoint = None
        self.sl_vig_feather = None
        if self._show_vignette:
            p_vig = QWidget()
            v_lay = QVBoxLayout(p_vig)
            v_lay.setContentsMargins(0, 2, 0, 0)
            v_lay.setSpacing(6)
            self.sl_vig_amount = _SliderRow(
                "Tối 4 góc (Amount)", 0, 100, 0.0, fmt=lambda v: f"{v:.0f} %", parent=p_vig,
            )
            self.sl_vig_midpoint = _SliderRow(
                "Độ lan (Midpoint)", 15, 85, 50.0, fmt=lambda v: f"{v:.0f} %", parent=p_vig,
            )
            self.sl_vig_feather = _SliderRow(
                "Độ mềm viền (Feather)", 15, 100, 75.0, fmt=lambda v: f"{v:.0f} %", parent=p_vig,
            )
            for sl in (self.sl_vig_amount, self.sl_vig_midpoint, self.sl_vig_feather):
                sl.valueChanged.connect(self._on_param_edited)
                v_lay.addWidget(sl)
            v_hint = QLabel("Tối 4 góc áp dụng trực tiếp trên nền (trước Overlay & Phụ đề).", p_vig)
            v_hint.setWordWrap(True)
            v_hint.setStyleSheet("font-size: 9px; color: #8e8e93;")
            v_lay.addWidget(v_hint)
            v_lay.addStretch(1)
            self._stack.addWidget(p_vig)

        body.addWidget(self._stack)
        root.addWidget(self._body)
        self._body.setVisible(False)
        self._sync_preset_buttons()

    # -- internal helpers -----------------------------------------------
    def _sync_preset_buttons(self):
        for pid, btn in self._preset_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(pid == self._active_preset)
            btn.blockSignals(False)

    def _on_toggle(self, on: bool):
        if not self._locked:
            self._desired_enabled = bool(on)
        self._body.setVisible(on and not self._locked)
        if not on and self.btn_before_after is not None and self.btn_before_after.isChecked():
            self.btn_before_after.setChecked(False)
        if not self._suppress_signals:
            self.changed.emit()

    def _on_param_edited(self, *_args):
        if self._suppress_signals or self._locked:
            return
        self._active_preset = "custom"
        self._sync_preset_buttons()
        self.changed.emit()

    def apply_preset(self, preset_id: str):
        if self._locked:
            return
        p = LUMETRI_PRESET_MAP.get(preset_id)
        if not p:
            return
        self._suppress_signals = True
        try:
            self._active_preset = preset_id
            self.sl_exposure.set_value(p["exposure"])
            self.sl_contrast.set_value(p["contrast"])
            self.sl_highlights.set_value(p["highlights"])
            self.sl_shadows.set_value(p["shadows"])
            self.sl_saturation.set_value(p["saturation"])
            self.sl_temperature.set_value(p["temperature"])
            self._editor.set_curves({
                "m": p["curve_m"],
                "r": p["curve_r"],
                "g": p["curve_g"],
                "b": p["curve_b"],
            })
            if self._show_vignette and self.sl_vig_amount is not None:
                self.sl_vig_amount.set_value(p["vignette_amount"])
                self.sl_vig_midpoint.set_value(p["vignette_midpoint"])
                self.sl_vig_feather.set_value(p["vignette_feather"])
            if preset_id == "default" and self.btn_before_after is not None and self.btn_before_after.isChecked():
                self.btn_before_after.setChecked(False)
            if preset_id != "default" and not self.chk_enabled.isChecked():
                self.chk_enabled.setChecked(True)
                self._desired_enabled = True
            self._sync_preset_buttons()
        finally:
            self._suppress_signals = False
        self.changed.emit()

    def _reset_all(self):
        self.apply_preset("default")

    def _reset_channel(self):
        if self._locked:
            return
        self._editor.reset_channel()

    # -- public API -----------------------------------------------------
    def is_locked(self) -> bool:
        return self._locked

    def set_histogram_image(self, img):
        self._editor.set_histogram_image(img)

    def set_locked(self, locked: bool):
        self._locked = bool(locked)
        self.chk_enabled.setEnabled(not self._locked)
        self.btn_reset.setEnabled(not self._locked)
        self._body.setEnabled(not self._locked)
        self._editor.set_locked(self._locked)
        self._lock_banner.setVisible(self._locked)
        self._suppress_signals = True
        try:
            if self._locked:
                self.chk_enabled.setChecked(False)
                if self.btn_before_after is not None:
                    self.btn_before_after.setChecked(False)
                self._body.setVisible(False)
                self.setToolTip("Lumetri Color chỉ có ở gói Pro")
            else:
                self.setToolTip("")
                self.chk_enabled.setChecked(bool(self._desired_enabled))
                self._body.setVisible(self.chk_enabled.isChecked())
        finally:
            self._suppress_signals = False

    def get_config(self) -> ColorGrade:
        c = self._editor.curves()
        return ColorGrade(
            enabled=self.chk_enabled.isChecked() and not self._locked,
            preset=self._active_preset,
            exposure=self.sl_exposure.value(),
            contrast=self.sl_contrast.value(),
            highlights=self.sl_highlights.value(),
            shadows=self.sl_shadows.value(),
            saturation=self.sl_saturation.value(),
            temperature=self.sl_temperature.value(),
            curve_m=c["m"],
            curve_r=c["r"],
            curve_g=c["g"],
            curve_b=c["b"],
            vignette_amount=self.sl_vig_amount.value() if (self._show_vignette and self.sl_vig_amount is not None) else 0.0,
            vignette_midpoint=self.sl_vig_midpoint.value() if (self._show_vignette and self.sl_vig_midpoint is not None) else 50.0,
            vignette_feather=self.sl_vig_feather.value() if (self._show_vignette and self.sl_vig_feather is not None) else 75.0,
        )

    def set_config(self, cg):
        if cg is None:
            cg = ColorGrade()
        elif not isinstance(cg, ColorGrade):
            cg = ColorGrade.from_dict(cg)
        self._suppress_signals = True
        try:
            self._active_preset = getattr(cg, "preset", "") or ""
            self._desired_enabled = bool(cg.enabled)
            self.chk_enabled.setChecked(self._desired_enabled and not self._locked)
            self.sl_exposure.set_value(cg.exposure)
            self.sl_contrast.set_value(cg.contrast)
            self.sl_highlights.set_value(cg.highlights)
            self.sl_shadows.set_value(cg.shadows)
            self.sl_saturation.set_value(cg.saturation)
            self.sl_temperature.set_value(cg.temperature)
            self._editor.set_curves({
                "m": cg.curve_m,
                "r": cg.curve_r,
                "g": cg.curve_g,
                "b": cg.curve_b,
            })
            if self._show_vignette and self.sl_vig_amount is not None:
                self.sl_vig_amount.set_value(cg.vignette_amount)
                self.sl_vig_midpoint.set_value(cg.vignette_midpoint)
                self.sl_vig_feather.set_value(cg.vignette_feather)
            self._body.setVisible(self.chk_enabled.isChecked() and not self._locked)
            self._sync_preset_buttons()
        finally:
            self._suppress_signals = False


LumetriColorPanel = ColorGradePanel
