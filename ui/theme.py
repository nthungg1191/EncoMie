"""Centralized Dark & Light Studio theme palettes, spinbox icon lookup, and QSS builders."""

from __future__ import annotations

import ctypes
import re
import sys

from core.app_paths import get_resource_path

# Broadcast Carbon + Tungsten Amber (Dark) & Studio Daylight + Warm Amber (Light)
DARK_PALETTE: dict[str, str] = {
    "C_WELL": "#111214",
    "C_BG": "#18191c",
    "C_SECTION_BG": "#18191c",
    "C_ELEVATED_BG": "#131417",
    "C_RAISED_BG": "#212328",
    "C_HOVER": "#2a2d34",
    "C_BORDER": "#26282e",
    "C_CONTROL_BORDER": "#31343d",
    "C_SECTION_BORDER": "#26282e",
    "C_HOVER_BORDER": "#454954",
    "C_DISABLED_BG": "#121315",
    "C_DISABLED_BTN_BG": "#16171a",
    "C_STATUSBAR_BG": "#0d0e10",
    "C_TABLE_ALT_BG": "#15161a",
    "C_TABLE_GRID": "#1f2127",
    "C_ACCENT": "#e5993e",
    "C_ACCENT_HOVER": "#f0a850",
    "C_ACCENT_DIM": "#382c1e",
    "C_ACCENT_TEXT": "#111214",
    "C_SUCCESS": "#4ea87a",
    "C_WARNING": "#d49b38",
    "C_DANGER": "#d95c5c",
    "C_DANGER_TEXT": "#ef8686",
    "C_TEXT": "#eceef2",
    "C_TEXT_MUTED": "#9499a6",
    "C_TEXT_DIM": "#636875",
    "C_PREVIEW_BG": "#111214",
    "C_PREVIEW_BORDER": "#26282e",
}

LIGHT_PALETTE: dict[str, str] = {
    "C_WELL": "#e9ecf1",
    "C_BG": "#f8f9fb",
    "C_SECTION_BG": "#f8f9fb",
    "C_ELEVATED_BG": "#ffffff",
    "C_RAISED_BG": "#eef1f6",
    "C_HOVER": "#e2e6ee",
    "C_BORDER": "#d8dde6",
    "C_CONTROL_BORDER": "#c4cbd7",
    "C_SECTION_BORDER": "#d8dde6",
    "C_HOVER_BORDER": "#9aa3b2",
    "C_DISABLED_BG": "#eef0f4",
    "C_DISABLED_BTN_BG": "#edf0f5",
    "C_STATUSBAR_BG": "#e2e6ee",
    "C_TABLE_ALT_BG": "#f3f5f8",
    "C_TABLE_GRID": "#e5e9f0",
    "C_ACCENT": "#d97706",
    "C_ACCENT_HOVER": "#b45309",
    "C_ACCENT_DIM": "#fef3c7",
    "C_ACCENT_TEXT": "#ffffff",
    "C_SUCCESS": "#15803d",
    "C_WARNING": "#b45309",
    "C_DANGER": "#dc2626",
    "C_DANGER_TEXT": "#b91c1c",
    "C_TEXT": "#111827",
    "C_TEXT_MUTED": "#4b5563",
    "C_TEXT_DIM": "#6b7280",
    "C_PREVIEW_BG": "#14161a",
    "C_PREVIEW_BORDER": "#c4cbd7",
}

_CURRENT_THEME: str = "dark"

# Module-level color tokens (kept synchronized by set_theme())
C_WELL           = DARK_PALETTE["C_WELL"]
C_BG             = DARK_PALETTE["C_BG"]
C_SECTION_BG     = DARK_PALETTE["C_SECTION_BG"]
C_ELEVATED_BG    = DARK_PALETTE["C_ELEVATED_BG"]
C_RAISED_BG      = DARK_PALETTE["C_RAISED_BG"]
C_HOVER          = DARK_PALETTE["C_HOVER"]
C_BORDER         = DARK_PALETTE["C_BORDER"]
C_CONTROL_BORDER = DARK_PALETTE["C_CONTROL_BORDER"]
C_SECTION_BORDER = DARK_PALETTE["C_SECTION_BORDER"]
C_HOVER_BORDER   = DARK_PALETTE["C_HOVER_BORDER"]
C_DISABLED_BG    = DARK_PALETTE["C_DISABLED_BG"]
C_DISABLED_BTN_BG = DARK_PALETTE["C_DISABLED_BTN_BG"]
C_STATUSBAR_BG   = DARK_PALETTE["C_STATUSBAR_BG"]
C_TABLE_ALT_BG   = DARK_PALETTE["C_TABLE_ALT_BG"]
C_TABLE_GRID     = DARK_PALETTE["C_TABLE_GRID"]

C_ACCENT         = DARK_PALETTE["C_ACCENT"]
C_ACCENT_HOVER   = DARK_PALETTE["C_ACCENT_HOVER"]
C_ACCENT_DIM     = DARK_PALETTE["C_ACCENT_DIM"]
C_ACCENT_TEXT    = DARK_PALETTE["C_ACCENT_TEXT"]
C_SUCCESS        = DARK_PALETTE["C_SUCCESS"]
C_WARNING        = DARK_PALETTE["C_WARNING"]
C_DANGER         = DARK_PALETTE["C_DANGER"]
C_DANGER_TEXT    = DARK_PALETTE["C_DANGER_TEXT"]

C_TEXT           = DARK_PALETTE["C_TEXT"]
C_TEXT_MUTED     = DARK_PALETTE["C_TEXT_MUTED"]
C_TEXT_DIM       = DARK_PALETTE["C_TEXT_DIM"]
C_PREVIEW_BG     = DARK_PALETTE["C_PREVIEW_BG"]
C_PREVIEW_BORDER = DARK_PALETTE["C_PREVIEW_BORDER"]

# Semantic Dark -> Light hex map for inline widget QSS re-theming
_DARK_TO_LIGHT_HEX: dict[str, str] = {
    "#0d0e10": "#e2e6ee",
    "#111214": "#e9ecf1",
    "#121315": "#eef0f4",
    "#131417": "#ffffff",
    "#15161a": "#f3f5f8",
    "#16171a": "#edf0f5",
    "#18191c": "#f8f9fb",
    "#191c26": "#f1f4f9",
    "#1c2e26": "#dcfce7",
    "#1f2127": "#e5e9f0",
    "#212328": "#eef1f6",
    "#241c14": "#fef3c7",
    "#26282e": "#d8dde6",
    "#2a2d34": "#e2e6ee",
    "#2b4739": "#86efac",
    "#31343d": "#c4cbd7",
    "#343845": "#cbd2df",
    "#382c1e": "#fef3c7",
    "#454954": "#9aa3b2",
    "#525660": "#6b7280",
    "#555966": "#8b95a5",
    "#594122": "#f59e0b",
    "#5a4224": "#f59e0b",
    "#5c6270": "#6b7280",
    "#636875": "#6b7280",
    "#6e4e24": "#d97706",
    "#777b86": "#6b7280",
    "#8e8e93": "#6b7280",
    "#9499a6": "#4b5563",
    "#94a3b8": "#4b5563",
    "#d49b38": "#b45309",
    "#d8b482": "#92400e",
    "#d95c5c": "#dc2626",
    "#e5993e": "#d97706",
    "#eceef2": "#111827",
    "#ef8686": "#b91c1c",
    "#f08a8a": "#b91c1c",
    "#f0a850": "#b45309",
    "#f1f5f9": "#0f172a",
    "#f5c27b": "#92400e",
    "#4ea87a": "#15803d",
    "#38bdf8": "#0284c7",
}
_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b")
_PRESERVE_QSS_CLASS_NAMES = frozenset({
    "LiveFramePreview",
    "VideoLayoutPreview",
    "SubtitlePreviewWidget",
    "SwatchButton",
    "CurveEditor",
})


def get_theme() -> str:
    """Return active UI theme name ('dark' or 'light')."""
    return _CURRENT_THEME


def is_light_theme() -> bool:
    return _CURRENT_THEME == "light"


def set_theme(mode: str) -> str:
    """Switch active theme palette ('dark' or 'light') and update all module C_* tokens."""
    global _CURRENT_THEME
    normalized = "light" if str(mode or "").strip().lower() == "light" else "dark"
    _CURRENT_THEME = normalized
    palette = LIGHT_PALETTE if normalized == "light" else DARK_PALETTE
    g = globals()
    for k, v in palette.items():
        g[k] = v
    return normalized


def translate_qss_for_theme(dark_qss: str, mode: str | None = None) -> str:
    """Translate a Dark Studio Carbon inline QSS string to Light Studio (or return dark verbatim)."""
    active = mode or _CURRENT_THEME
    if active != "light" or not dark_qss:
        return dark_qss

    def _repl(match: re.Match) -> str:
        hx = match.group(0).lower()
        return _DARK_TO_LIGHT_HEX.get(hx, match.group(0))

    translated = _HEX_RE.sub(_repl, dark_qss)
    # Swap dark-mode light spinbox arrows to light-mode dark arrows
    translated = (
        translated
        .replace("spin_up_dark_hover.png", "spin_up_hover.png")
        .replace("spin_down_dark_hover.png", "spin_down_hover.png")
        .replace("spin_up_dark.png", "spin_up.png")
        .replace("spin_down_dark.png", "spin_down.png")
    )
    # Primary accent CTA buttons: ensure crisp white text on rich amber (normal & hover) in Light mode
    translated = re.sub(
        r"(background(?:-color)?\s*:\s*(?:#d97706|#b45309)\s*;[^}]*?\bcolor\s*:\s*)#e9ecf1",
        r"\1#ffffff",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"(\bcolor\s*:\s*)#e9ecf1([^}]*?background(?:-color)?\s*:\s*(?:#d97706|#b45309))",
        r"\1#ffffff\2",
        translated,
        flags=re.IGNORECASE,
    )
    return translated


def _retheme_single_widget(w, active: str) -> None:
    """Apply Dark or cached Light QSS to a single widget (no-op if unchanged or static)."""
    cls_name = type(w).__name__
    if cls_name == "ToggleSwitch":
        w.update()
        return
    if (
        cls_name in _PRESERVE_QSS_CLASS_NAMES
        or bool(w.property("themePreserveQss"))
        or bool(w.property("_encomie_preserve_qss"))
        or bool(w.property("_encomie_theme_static"))
    ):
        return
    cur_qss = w.styleSheet()
    saved_dark = w.property("_encomie_dark_qss")
    if saved_dark is None:
        if not cur_qss:
            return
        if "#" not in cur_qss and "spin_" not in cur_qss:
            w.setProperty("_encomie_theme_static", True)
            return
        saved_dark = cur_qss
        w.setProperty("_encomie_dark_qss", saved_dark)
    if active == "light":
        cached_light = w.property("_encomie_light_qss")
        if cached_light is None:
            cached_light = translate_qss_for_theme(str(saved_dark), "light")
            w.setProperty("_encomie_light_qss", cached_light)
        new_qss = str(cached_light)
    else:
        new_qss = str(saved_dark)
    if new_qss != cur_qss:
        w.setStyleSheet(new_qss)


def sync_app_palette(mode: str | None = None) -> None:
    """Sync QApplication's QPalette with active theme so autoFillBackground widgets never leak #efefef."""
    from PyQt6.QtGui import QColor, QPalette
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    active = mode or _CURRENT_THEME
    p = LIGHT_PALETTE if active == "light" else DARK_PALETTE
    pal = app.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(p["C_BG"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(p["C_TEXT"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(p["C_ELEVATED_BG"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(p["C_TABLE_ALT_BG"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(p["C_TEXT"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(p["C_RAISED_BG"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(p["C_TEXT"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(p["C_ACCENT"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(p["C_ACCENT_TEXT"]))
    app.setPalette(pal)


def retheme_widget_tree(
    root_widget,
    mode: str | None = None,
    *,
    include_root: bool = False,
    defer_hidden: bool = False,
) -> None:
    """Live-retheme a QWidget/QDialog hierarchy without restarting the app.

    Preserves video monitor canvases and swatch widgets, caches translated Light QSS
    per widget, batches repaints via setUpdatesEnabled(False), and optionally defers
    off-screen/hidden tab widgets into tiny non-blocking idle slices so live switching
    stays instantaneous (~150-200ms instead of >2s).
    """
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QWidget

    active = mode or _CURRENT_THEME
    sync_app_palette(active)
    apply_window_titlebar(root_widget)

    # Bump generation counter so any stale background slice from an earlier click stops
    gen = int(root_widget.property("_encomie_theme_gen") or 0) + 1
    root_widget.setProperty("_encomie_theme_gen", gen)

    was_enabled = root_widget.updatesEnabled()
    root_widget.setUpdatesEnabled(False)
    hidden_queue: list[QWidget] = []
    try:
        widgets = [root_widget, *root_widget.findChildren(QWidget)]
        for w in widgets:
            if w is root_widget and not include_root:
                continue
            if defer_hidden and not w.isVisible():
                hidden_queue.append(w)
                continue
            _retheme_single_widget(w, active)
    finally:
        root_widget.setUpdatesEnabled(was_enabled)
        if was_enabled:
            root_widget.update()

    if hidden_queue:
        batch_size = 80
        idx = 0

        def _process_hidden_batch() -> None:
            nonlocal idx
            try:
                if int(root_widget.property("_encomie_theme_gen") or 0) != gen:
                    return
            except RuntimeError:
                return
            end = min(idx + batch_size, len(hidden_queue))
            for i in range(idx, end):
                w = hidden_queue[i]
                try:
                    _retheme_single_widget(w, active)
                except RuntimeError:
                    # Widget was destroyed before slice ran
                    continue
            idx = end
            if idx < len(hidden_queue):
                QTimer.singleShot(4, _process_hidden_batch)

        QTimer.singleShot(4, _process_hidden_batch)


def apply_dark_titlebar(widget) -> bool:
    """Sync native Windows 10/11 window title bar with active theme (dark=1, light=0)."""
    if not sys.platform.startswith("win"):
        return False
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        dwmapi = ctypes.windll.dwmapi
        value = ctypes.c_int(0 if _CURRENT_THEME == "light" else 1)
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


apply_window_titlebar = apply_dark_titlebar


def get_spinbox_icons() -> dict[str, str]:
    """Resolve theme-aware spinbox up/down arrow icon paths (PNG preferred over SVG)."""
    if _CURRENT_THEME == "light":
        up_candidates = ("Asset/Img/spin_up.png", "Asset/Img/spin_up.svg", "Asset/Img/spin_up_dark.png")
        down_candidates = ("Asset/Img/spin_down.png", "Asset/Img/spin_down.svg", "Asset/Img/spin_down_dark.png")
        up_hover_candidates = ("Asset/Img/spin_up_hover.png", "Asset/Img/spin_up.png")
        down_hover_candidates = ("Asset/Img/spin_down_hover.png", "Asset/Img/spin_down.png")
    else:
        up_candidates = ("Asset/Img/spin_up_dark.png", "Asset/Img/spin_up.png", "Asset/Img/spin_up.svg")
        down_candidates = ("Asset/Img/spin_down_dark.png", "Asset/Img/spin_down.png", "Asset/Img/spin_down.svg")
        up_hover_candidates = ("Asset/Img/spin_up_dark_hover.png", "Asset/Img/spin_up_hover.png")
        down_hover_candidates = ("Asset/Img/spin_down_dark_hover.png", "Asset/Img/spin_down_hover.png")

    def _first_existing(cands):
        for rel in cands:
            p = get_resource_path(rel)
            if p.exists():
                return p
        return get_resource_path(cands[0])

    up_path = _first_existing(up_candidates)
    down_path = _first_existing(down_candidates)
    up_hover_path = _first_existing(up_hover_candidates)
    down_hover_path = _first_existing(down_hover_candidates)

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
    button_bg: str | None = None,
    border_color: str | None = None,
    divider_color: str | None = None,
    hover_bg: str | None = None,
    radius: int = 3,
    include_double: bool = True,
) -> str:
    """Build reusable QSS rules for QSpinBox (and optionally QDoubleSpinBox) up/down buttons & arrows."""
    if button_bg is None:
        button_bg = C_RAISED_BG
    if border_color is None:
        border_color = C_BORDER
    if divider_color is None:
        divider_color = C_BORDER
    if hover_bg is None:
        hover_bg = C_HOVER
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
            color: {C_ACCENT_TEXT};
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
            background-color: {C_STATUSBAR_BG};
            color: {C_TEXT_DIM};
            border-top: 1px solid {C_BORDER};
            font-size: 11px;
        }}

        QSplitter::handle {{
            background-color: {C_BORDER};
            width: 1px;
            height: 1px;
        }}

        QWidget#LeftMediaPanel {{
            background-color: {C_BG};
            border-right: 1px solid {C_BORDER};
        }}

        QWidget#CenterViewportPanel {{
            background-color: {C_WELL};
        }}

        QWidget#RightInspectorPanel {{
            background-color: {C_BG};
            border-left: 1px solid {C_BORDER};
        }}

        QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
            background-color: {C_BG};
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
            background-color: {C_DISABLED_BG};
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
            selection-color: {C_ACCENT_TEXT};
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
            border-color: {C_HOVER_BORDER};
            color: {C_TEXT};
        }}

        QPushButton:pressed {{
            background-color: {C_ELEVATED_BG};
        }}

        QPushButton:disabled {{
            background-color: {C_DISABLED_BTN_BG};
            border-color: {C_BORDER};
            color: {C_TEXT_DIM};
        }}

        QPushButton[role="primary"] {{
            background-color: {C_ACCENT};
            border: 1px solid {C_ACCENT};
            color: {C_ACCENT_TEXT};
            font-weight: 700;
        }}

        QPushButton[role="primary"]:hover {{
            background-color: {C_ACCENT_HOVER};
            border-color: {C_ACCENT_HOVER};
            color: {C_ACCENT_TEXT};
        }}

        QPushButton[role="danger"] {{
            background-color: rgba(217, 92, 92, 0.14);
            border: 1px solid rgba(217, 92, 92, 0.40);
            color: {C_DANGER_TEXT};
        }}

        QPushButton[role="danger"]:hover {{
            background-color: rgba(217, 92, 92, 0.24);
            border-color: rgba(217, 92, 92, 0.60);
        }}

        /* Tables & Lists */
        QTableWidget, QTableView {{
            background-color: {C_ELEVATED_BG};
            alternate-background-color: {C_TABLE_ALT_BG};
            border: 1px solid {C_BORDER};
            gridline-color: {C_TABLE_GRID};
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
            background: {C_HOVER_BORDER};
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
