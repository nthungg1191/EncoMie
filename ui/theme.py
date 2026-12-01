"""Centralized Dark Studio Carbon theme palette, spinbox icon lookup, and QSS builders."""

from __future__ import annotations

import ctypes
import sys

from core.app_paths import get_resource_path

# Broadcast Carbon + Tungsten Amber Design Tokens
C_WELL           = "#111214"  # Reference monitor surround
C_BG             = "#18191c"  # Docked desk panels & dialogs
C_SECTION_BG     = "#18191c"  # Flat docked sections
C_ELEVATED_BG    = "#131417"  # Sunken inputs, spinboxes, queue rows
C_RAISED_BG      = "#212328"  # Interactive buttons & raised surfaces
C_HOVER          = "#2a2d34"
C_BORDER         = "#26282e"  # Hairline structural dividers
C_CONTROL_BORDER = "#31343d"  # Input & button borders
C_SECTION_BORDER = "#26282e"

C_ACCENT         = "#e5993e"  # Tungsten Tally Amber (primary CTA & active tally)
C_ACCENT_HOVER   = "#f0a850"
C_ACCENT_DIM     = "#382c1e"
C_SUCCESS        = "#4ea87a"
C_WARNING        = "#d49b38"
C_DANGER         = "#d95c5c"

C_TEXT           = "#eceef2"
C_TEXT_MUTED     = "#9499a6"
C_TEXT_DIM       = "#636875"
C_PREVIEW_BG     = "#111214"
C_PREVIEW_BORDER = "#26282e"


def apply_dark_titlebar(widget) -> bool:
    """Enable native Windows 10/11 dark window title bar via DwmSetWindowAttribute."""
    if not sys.platform.startswith("win"):
        return False
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        dwmapi = ctypes.windll.dwmapi
        value = ctypes.c_int(1)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+ / Win11), 19 = older Win10
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if res == 0:
                return True
    except Exception:
        pass
    return False


def get_spinbox_icons() -> dict[str, str]:
    """Resolve dark-theme spinbox up/down arrow icon paths (PNG preferred over SVG)."""
    up_path = get_resource_path("Asset/Img/spin_up_dark.png")
    if not up_path.exists():
        up_path = get_resource_path("Asset/Img/spin_up.png")
    if not up_path.exists():
        up_path = get_resource_path("Asset/Img/spin_up.svg")

    down_path = get_resource_path("Asset/Img/spin_down_dark.png")
    if not down_path.exists():
        down_path = get_resource_path("Asset/Img/spin_down.png")
    if not down_path.exists():
        down_path = get_resource_path("Asset/Img/spin_down.svg")

    up_hover_path = get_resource_path("Asset/Img/spin_up_dark_hover.png")
    if not up_hover_path.exists():
        up_hover_path = get_resource_path("Asset/Img/spin_up_hover.png")

    down_hover_path = get_resource_path("Asset/Img/spin_down_dark_hover.png")
    if not down_hover_path.exists():
        down_hover_path = get_resource_path("Asset/Img/spin_down_hover.png")

    up_icon = str(up_path).replace("\\", "/")
    down_icon = str(down_path).replace("\\", "/")
    up_hover_icon = str(up_hover_path).replace("\\", "/") if up_hover_path.exists() else up_icon
    down_hover_icon = str(down_hover_path).replace("\\", "/") if down_hover_path.exists() else down_icon

    return {
        "up": up_icon,
        "down": down_icon,
        "up_hover": up_hover_icon,
        "down_hover": down_hover_icon,
    }


def spinbox_arrows_qss(
    *,
    button_width: int = 18,
    button_height: int = 13,
    button_bg: str = C_RAISED_BG,
    border_color: str = C_BORDER,
    divider_color: str = C_BORDER,
    hover_bg: str | None = C_HOVER,
    radius: int = 3,
    include_double: bool = True,
) -> str:
    """Build reusable QSS rules for QSpinBox (and optionally QDoubleSpinBox) up/down buttons & arrows."""
    icons = get_spinbox_icons()
    targets = ("QSpinBox", "QDoubleSpinBox") if include_double else ("QSpinBox",)
    up_btn = ", ".join(f"{t}::up-button" for t in targets)
    down_btn = ", ".join(f"{t}::down-button" for t in targets)
    up_btn_hover = ", ".join(f"{t}::up-button:hover" for t in targets)
    down_btn_hover = ", ".join(f"{t}::down-button:hover" for t in targets)
    up_arr = ", ".join(f"{t}::up-arrow" for t in targets)
    up_arr_hover = ", ".join(f"{t}::up-arrow:hover" for t in targets)
    down_arr = ", ".join(f"{t}::down-arrow" for t in targets)
    down_arr_hover = ", ".join(f"{t}::down-arrow:hover" for t in targets)

    hover_block = (
        f"""
        {up_btn_hover},
        {down_btn_hover} {{
            background-color: {hover_bg};
        }}
        """
        if hover_bg
        else ""
    )

    return f"""
        {up_btn} {{
            subcontrol-origin: border;
            subcontrol-position: top right;
            width: {button_width}px;
            height: {button_height}px;
            border-left: 1px solid {border_color};
            border-bottom: 0.5px solid {divider_color};
            border-top-right-radius: {radius}px;
            background-color: {button_bg};
            margin-top: 1px;
            margin-right: 1px;
        }}

        {down_btn} {{
            subcontrol-origin: border;
            subcontrol-position: bottom right;
            width: {button_width}px;
            height: {button_height}px;
            border-left: 1px solid {border_color};
            border-bottom-right-radius: {radius}px;
            background-color: {button_bg};
            margin-bottom: 1px;
            margin-right: 1px;
        }}
        {hover_block}
        {up_arr} {{
            image: url("{icons['up']}");
            width: 9px;
            height: 9px;
        }}

        {up_arr_hover} {{
            image: url("{icons['up_hover']}");
        }}

        {down_arr} {{
            image: url("{icons['down']}");
            width: 9px;
            height: 9px;
        }}

        {down_arr_hover} {{
            image: url("{icons['down_hover']}");
        }}
    """


def build_menubar_qss() -> str:
    """Return Dark Studio Carbon QSS for MainWindow's native File/View/Run/Help QMenuBar."""
    return f"""
        QMenuBar {{
            background-color: {C_BG};
            color: {C_TEXT_MUTED};
            font-family: "Plus Jakarta Sans", "Be Vietnam Pro", "Segoe UI", sans-serif;
            font-size: 12px;
            font-weight: 500;
            padding: 3px 6px;
            border-bottom: 1px solid {C_BORDER};
        }}
        QMenuBar::item {{
            background-color: transparent;
            color: {C_TEXT_MUTED};
            padding: 5px 11px;
            border-radius: 4px;
            margin-right: 2px;
        }}
        QMenuBar::item:selected {{
            background-color: {C_RAISED_BG};
            color: {C_TEXT};
        }}
        QMenuBar::item:pressed {{
            background-color: {C_HOVER};
            color: {C_ACCENT};
        }}
        QMenu {{
            background-color: {C_BG};
            color: {C_TEXT};
            border: 1px solid {C_CONTROL_BORDER};
            padding: 4px;
            border-radius: 6px;
        }}
        QMenu::item {{
            padding: 6px 26px 6px 10px;
            border-radius: 4px;
            font-size: 12px;
            color: {C_TEXT};
        }}
        QMenu::item:selected {{
            background-color: {C_ACCENT};
            color: {C_WELL};
            font-weight: 600;
        }}
        QMenu::separator {{
            height: 1px;
            background-color: {C_BORDER};
            margin: 4px 6px;
        }}
    """


def build_main_window_qss() -> str:
    """Return the global Dark Studio Carbon stylesheet for MainWindow."""
    spinbox_rules = spinbox_arrows_qss(
        button_width=18,
        button_height=13,
        button_bg=C_RAISED_BG,
        border_color=C_BORDER,
        divider_color=C_BORDER,
        hover_bg=C_HOVER,
        radius=3,
        include_double=True,
    )

    return (
        f"""
        /* Global Reset & Typography */
        QWidget {{
            font-family: "Plus Jakarta Sans", "Be Vietnam Pro", "Segoe UI", sans-serif;
            font-size: 12px;
            color: {C_TEXT};
            outline: none;
        }}

        QMainWindow, QDialog {{
            background-color: {C_WELL};
        }}

        QStatusBar {{
            background-color: #0d0e10;
            color: {C_TEXT_DIM};
            border-top: 1px solid {C_BORDER};
            font-size: 11px;
        }}

        QSplitter::handle {{
            background-color: {C_BORDER};
            width: 1px;
            height: 1px;
        }}

        QToolTip {{
            background-color: {C_RAISED_BG};
            color: {C_TEXT};
            border: 1px solid {C_CONTROL_BORDER};
            padding: 4px 8px;
            border-radius: 4px;
            font-size: 11px;
        }}

        /* Section Containers & GroupBoxes (flat docked workbench style) */
        QGroupBox, .section-card {{
            background-color: {C_BG};
            border: 1px solid {C_BORDER};
            border-radius: 5px;
            margin-top: 8px;
            padding: 10px 10px 8px 10px;
            font-weight: 600;
            font-size: 11px;
            color: {C_TEXT_MUTED};
        }}

        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 10px;
            padding: 0 5px;
            background-color: {C_BG};
            color: {C_TEXT};
            font-weight: 600;
        }}

        /* Form Controls */
        QLineEdit, QComboBox {{
            background-color: {C_ELEVATED_BG};
            border: 1px solid {C_CONTROL_BORDER};
            border-radius: 4px;
            padding: 2px 7px;
            color: {C_TEXT};
            font-size: 11.5px;
            min-height: 22px;
        }}

        QSpinBox, QDoubleSpinBox {{
            background-color: {C_ELEVATED_BG};
            border: 1px solid {C_CONTROL_BORDER};
            border-radius: 4px;
            padding: 1px 4px 1px 6px;
            color: {C_TEXT};
            font-size: 11px;
            min-height: 22px;
        }}

        QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
            border: 1px solid {C_ACCENT};
            background-color: {C_ELEVATED_BG};
        }}

        QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
            color: {C_TEXT_DIM};
            background-color: #121315;
            border-color: {C_BORDER};
        }}
        """
        + spinbox_rules
        + f"""
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 20px;
            border-left-width: 0px;
        }}

        QComboBox::down-arrow {{
            image: url("{get_spinbox_icons()['down']}");
            width: 9px;
            height: 9px;
        }}

        QComboBox QAbstractItemView {{
            background-color: {C_BG};
            border: 1px solid {C_CONTROL_BORDER};
            border-radius: 4px;
            selection-background-color: {C_ACCENT};
            selection-color: {C_WELL};
            color: {C_TEXT};
            padding: 3px;
        }}

        QCheckBox {{
            color: {C_TEXT};
            spacing: 6px;
        }}

        QCheckBox::indicator {{
            width: 14px;
            height: 14px;
            border-radius: 3px;
            border: 1px solid {C_CONTROL_BORDER};
            background-color: {C_ELEVATED_BG};
        }}

        QCheckBox::indicator:checked {{
            background-color: {C_ACCENT};
            border-color: {C_ACCENT};
        }}

        /* PushButtons & Role Hierarchy */
        QPushButton {{
            background-color: {C_RAISED_BG};
            border: 1px solid {C_CONTROL_BORDER};
            border-radius: 4px;
            padding: 5px 11px;
            color: {C_TEXT};
            font-weight: 600;
            font-size: 11.5px;
        }}

        QPushButton:hover {{
            background-color: {C_HOVER};
            border-color: #454954;
            color: {C_TEXT};
        }}

        QPushButton:pressed {{
            background-color: {C_ELEVATED_BG};
        }}

        QPushButton:disabled {{
            background-color: #16171a;
            border-color: {C_BORDER};
            color: {C_TEXT_DIM};
        }}

        QPushButton[role="primary"] {{
            background-color: {C_ACCENT};
            border: 1px solid {C_ACCENT};
            color: {C_WELL};
            font-weight: 700;
        }}

        QPushButton[role="primary"]:hover {{
            background-color: {C_ACCENT_HOVER};
            border-color: {C_ACCENT_HOVER};
            color: {C_WELL};
        }}

        QPushButton[role="danger"] {{
            background-color: rgba(217, 92, 92, 0.14);
            border: 1px solid rgba(217, 92, 92, 0.40);
            color: #ef8686;
        }}

        QPushButton[role="danger"]:hover {{
            background-color: rgba(217, 92, 92, 0.24);
            border-color: rgba(217, 92, 92, 0.60);
        }}

        /* Tables & Lists */
        QTableWidget, QTableView {{
            background-color: {C_ELEVATED_BG};
            alternate-background-color: #15161a;
            border: 1px solid {C_BORDER};
            gridline-color: #1f2127;
            color: {C_TEXT};
            selection-background-color: {C_ACCENT_DIM};
            selection-color: {C_TEXT};
            border-radius: 4px;
            font-size: 11px;
        }}

        QHeaderView::section {{
            background-color: {C_RAISED_BG};
            color: {C_TEXT_MUTED};
            padding: 5px 8px;
            font-weight: 600;
            font-size: 10.5px;
            border: none;
            border-bottom: 1px solid {C_BORDER};
        }}

        /* Log & Text Areas */
        QPlainTextEdit, QTextEdit {{
            background-color: {C_WELL};
            border: 1px solid {C_BORDER};
            border-radius: 4px;
            color: {C_TEXT_MUTED};
            font-family: "IBM Plex Mono", "Consolas", monospace;
            font-size: 10.5px;
        }}

        /* Progress Bar */
        QProgressBar {{
            background-color: {C_ELEVATED_BG};
            border: 1px solid {C_BORDER};
            border-radius: 3px;
            text-align: center;
            color: {C_TEXT};
            font-size: 10px;
            font-weight: 600;
            height: 16px;
        }}

        QProgressBar::chunk {{
            background-color: {C_ACCENT};
            border-radius: 2px;
        }}

        /* ScrollBar */
        QScrollBar:vertical {{
            border: none;
            background: transparent;
            width: 6px;
            border-radius: 3px;
        }}

        QScrollBar::handle:vertical {{
            background: {C_CONTROL_BORDER};
            border-radius: 3px;
            min-height: 20px;
        }}

        QScrollBar::handle:vertical:hover {{
            background: #454954;
        }}

        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}

        QScrollBar:horizontal {{
            border: none;
            background: transparent;
            height: 6px;
            border-radius: 3px;
        }}

        QScrollBar::handle:horizontal {{
            background: {C_CONTROL_BORDER};
            border-radius: 3px;
            min-width: 20px;
        }}

        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}

        /* Tab Widget */
        QTabWidget::pane {{
            border: 1px solid {C_BORDER};
            border-radius: 4px;
            background-color: {C_BG};
        }}

        QTabBar::tab {{
            background: {C_ELEVATED_BG};
            color: {C_TEXT_MUTED};
            border: 1px solid {C_BORDER};
            padding: 5px 12px;
            border-top-left-radius: 4px;
            border-top-right-radius: 4px;
            margin-right: 2px;
            font-size: 11.5px;
            font-weight: 600;
        }}

        QTabBar::tab:selected {{
            background: {C_BG};
            color: {C_TEXT};
            border-bottom: 2px solid {C_ACCENT};
            font-weight: 600;
        }}

        /* Interactive Effect Sliders (Luma Key / Chroma Key) */
        QSlider::groove:horizontal {{
            border: none;
            height: 4px;
            background: {C_CONTROL_BORDER};
            border-radius: 2px;
        }}

        QSlider::sub-page:horizontal {{
            background: {C_ACCENT};
            border-radius: 2px;
        }}

        QSlider::add-page:horizontal {{
            background: {C_CONTROL_BORDER};
            border-radius: 2px;
        }}

        QSlider::handle:horizontal {{
            background: {C_TEXT};
            border: 2px solid {C_ACCENT};
            width: 10px;
            height: 10px;
            margin: -5px 0;
            border-radius: 7px;
        }}

        QSlider::handle:horizontal:hover {{
            background: {C_ACCENT_HOVER};
            border-color: {C_ACCENT_HOVER};
        }}

        QSlider::handle:horizontal:pressed {{
            background: {C_ACCENT};
            border-color: {C_TEXT};
        }}

        QDoubleSpinBox[compactSlider="true"] {{
            padding: 1px 5px;
            min-height: 20px;
            max-height: 22px;
            font-size: 11px;
            background-color: {C_ELEVATED_BG};
            border: 1px solid {C_CONTROL_BORDER};
            border-radius: 4px;
            color: {C_TEXT};
        }}

        QDoubleSpinBox[compactSlider="true"]:focus {{
            border-color: {C_ACCENT};
        }}
        """
    )
