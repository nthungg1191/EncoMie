"""Shared packaging manifest for Nuitka (build_nuitka.py) and PyInstaller (build.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from core.version import APP_NAME, APP_VERSION

ENTRY = "main.py"
UPDATER_ENTRY = "updater_entry.py"
UPDATER_EXE_NAME = "EncomieUpdater.exe"
ICON_PATH = "Asset/Img/Logo.ico"
DATA_DIRS = ("Asset", "presets")
HIDDEN_PACKAGES = ("nacl",)
HIDDEN_MODULES = (
    "_cffi_backend",
    "core.version",
    "core.entitlements",
    "core.hardware_id",
    "core.render_quota",
    "core.render_coord",
    "core.app_paths",
    "core.word_aligner",
    "core.color_preview",
    "core.color_lut",
    "core.curves",
    "core.updater",
    "PyQt6.QtMultimedia",
    "ui.color_grade_panel",
    "ui.curve_editor",
    "ui.collapsible_section",
    "ui.theme",
    "ui.icons",
    "ui.color_picker",
    "ui.media_widgets",
    "ui.layer_canvas_utils",
    "ui.update_dialog",
)
QT_PLUGINS = ("sensible", "multimedia")
REQUIRED_BINARIES = ("ffmpeg.exe", "ffprobe.exe")


def find_qt_multimedia_plugins() -> list[Path]:
    """Locate PyQt6/Qt6/plugins/multimedia/*.dll in the active Python environment."""
    spec = importlib.util.find_spec("PyQt6")
    if spec is None:
        return []

    roots: list[Path] = []
    if spec.submodule_search_locations:
        roots.extend(Path(loc).resolve() for loc in spec.submodule_search_locations)
    elif spec.origin:
        roots.append(Path(spec.origin).resolve().parent)

    for root in roots:
        plugins_dir = root / "Qt6" / "plugins" / "multimedia"
        if plugins_dir.is_dir():
            return sorted(p for p in plugins_dir.glob("*.dll") if p.is_file())
    return []


def ensure_required_binaries(root: Path, *, allow_missing: bool = False) -> bool:
    """Verify bundled FFmpeg binaries exist under root/bin before packaging."""
    bin_dir = root / "bin"
    missing = [name for name in REQUIRED_BINARIES if not (bin_dir / name).is_file()]
    if not missing:
        return True

    missing_list = ", ".join(f"bin/{name}" for name in missing)
    if allow_missing:
        print(
            f"[WARNING] Missing required binaries ({missing_list}); "
            "continuing because --allow-missing-bin was specified.",
            flush=True,
        )
        return False

    raise SystemExit(
        f"Missing required FFmpeg binaries: {missing_list}. "
        "Place ffmpeg.exe and ffprobe.exe in bin/ or pass --allow-missing-bin to override."
    )
