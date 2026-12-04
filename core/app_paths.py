"""
Single source of truth for EncoMie's per-user data directory.

Used by the license cache (license_manager), the Free-plan daily render counter
(render_quota) and the cross-instance render coordination slots (render_coord)
so the three can't drift to different locations.
"""

import os
import sys
import threading
from pathlib import Path

_BUNDLED_FONT_SYNC_LOCK = threading.Lock()


def app_data_dir() -> Path:
    """`%APPDATA%\\EncoMie` on Windows, `~/.config/encomie` elsewhere. Created if missing."""
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", Path.home())) / "EncoMie"
    else:
        base = Path.home() / ".config" / "encomie"
    base.mkdir(parents=True, exist_ok=True)
    return base


FONT_EXTENSIONS = (".ttf", ".otf", ".ttc")

# Curated open-source (SIL OFL) Reddit Story / One-Word Caption fonts bundled in Asset/Fonts/
# Tuple: (display_alias, filename, preferred_family_name, tooltip_description)
BUNDLED_REDDIT_FONTS: tuple[tuple[str, str, str, str], ...] = (
    ("Font Reddit 1", "FontReddit1_Anton.ttf", "Anton", "Anton — Đậm nén, chuẩn One-Word Caption"),
    ("Font Reddit 2", "FontReddit2_MontserratBlack.ttf", "Montserrat Black", "Montserrat Black — Siêu dày kiểu Reddit Story / Hormozi"),
    ("Font Reddit 3", "FontReddit3_BebasNeue.ttf", "Bebas Neue", "Bebas Neue — Cao gọn ALL CAPS kiểu Podcast"),
    ("Font Reddit 4", "FontReddit4_PoppinsBlack.ttf", "Poppins Black", "Poppins Black — Bo tròn hiện đại, kể chuyện AITA"),
    ("Font Reddit 5", "FontReddit5_OswaldBold.ttf", "Oswald", "Oswald Bold — Cao đậm sắc nét, hỗ trợ tiếng Việt"),
    ("Font Reddit 6", "FontReddit6_Bangers.ttf", "Bangers", "Bangers — Phong cách Comic / Meme vui nhộn"),
)


def get_bundled_fonts_dir() -> Path:
    """Directory of bundled OFL Reddit fonts inside Asset/Fonts."""
    return get_resource_path("Asset/Fonts")


def get_custom_fonts_dir() -> Path:
    """Directory storing user-imported & synced subtitle fonts (`%APPDATA%\\EncoMie\\fonts`)."""
    d = app_data_dir() / "fonts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ensure_bundled_fonts_synced() -> Path:
    """Ensure bundled Asset/Fonts/*.ttf are mirrored into custom_fonts_dir so FFmpeg's
    single `fontsdir=` option can resolve both bundled Reddit fonts and user-imported fonts."""
    import shutil
    dst_dir = get_custom_fonts_dir()
    src_dir = get_bundled_fonts_dir()
    if src_dir.is_dir():
        for src in src_dir.iterdir():
            if src.is_file() and src.suffix.lower() in FONT_EXTENSIONS:
                dst = dst_dir / src.name
                try:
                    if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                        shutil.copy2(src, dst)
                except OSError:
                    pass
    return dst_dir
    with _BUNDLED_FONT_SYNC_LOCK:
        dst_dir = get_custom_fonts_dir()
        src_dir = get_bundled_fonts_dir()
        if src_dir.is_dir():
            for src in src_dir.iterdir():
                if src.is_file() and src.suffix.lower() in FONT_EXTENSIONS:
                    dst = dst_dir / src.name
                    try:
                        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                            shutil.copy2(src, dst)
                    except OSError:
                        pass
        return dst_dir


def list_custom_font_files() -> list[Path]:
    """Return sorted list of available .ttf/.otf/.ttc font files (bundled + user-imported)."""
    d = ensure_bundled_fonts_synced()
    return sorted(
        p for p in d.iterdir()
        if p.is_file() and p.suffix.lower() in FONT_EXTENSIONS
    )


def get_resource_path(relative_path: str) -> Path:
    """
    Resolve resource paths safely across:
    1. PyInstaller onefile (_MEIPASS)
    2. Frozen executables (Nuitka / PyInstaller onedir)
    3. Development source tree
    """
    # 1. PyInstaller onefile temp folder
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / relative_path
        if p.exists():
            return p

    # 2. Frozen binary folder (sys.executable parent)
    if getattr(sys, "frozen", False):
        p = Path(sys.executable).parent / relative_path
        if p.exists():
            return p

    # 3. Development root (workspace root)
    root = Path(__file__).resolve().parent.parent
    p = root / relative_path
    if p.exists():
        return p

    # Fallback to current working directory
    return (Path.cwd() / relative_path).resolve()


def get_bin_dir() -> Path:
    """Resolve the local `bin/` directory containing bundled FFmpeg/FFprobe binaries."""
    if getattr(sys, "frozen", False):
        exe_bin_dir = Path(sys.executable).parent / "bin"
        if (exe_bin_dir / "ffmpeg.exe").exists():
            return exe_bin_dir
    return Path(__file__).resolve().parent.parent / "bin"


def get_ffmpeg_path() -> str:
    """Return path to bundled `ffmpeg.exe` if present, otherwise `'ffmpeg'` on PATH."""
    candidate = get_bin_dir() / "ffmpeg.exe"
    return str(candidate) if candidate.exists() else "ffmpeg"


def get_ffprobe_path() -> str:
    """Return path to bundled `ffprobe.exe` if present, otherwise `'ffprobe'` on PATH."""
    candidate = get_bin_dir() / "ffprobe.exe"
    return str(candidate) if candidate.exists() else "ffprobe"


def get_app_icon():
    """
    Load the application QIcon with all available multi-resolution frames (16x16 to 256x256).
    """
    from PyQt6.QtGui import QIcon
    icon = QIcon()
    for rel_name in ["Asset/Img/Logo.ico", "Asset/Img/Logo_square.png", "Asset/Img/Logo.png"]:
        p = get_resource_path(rel_name)
        if p.exists():
            icon.addFile(str(p))
    return icon
