"""
Single source of truth for EncoMie's per-user data directory.

Used by the license cache (license_manager), the Free-plan daily render counter
(render_quota) and the cross-instance render coordination slots (render_coord)
so the three can't drift to different locations.
"""

from contextlib import contextmanager
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

_BUNDLED_FONT_SYNC_LOCK = threading.Lock()
_FILE_LOCKS_GUARD = threading.Lock()
_FILE_THREAD_LOCKS: dict[str, threading.Lock] = {}
_DIR_WRITABLE_GUARD = threading.Lock()
_DIR_WRITABLE_CACHE: dict[str, bool] = {}


def app_data_dir() -> Path:
    """`%APPDATA%\\EncoMie` on Windows, `~/.config/encomie` elsewhere. Created if missing."""
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home()) / "EncoMie"
    else:
        base = Path.home() / ".config" / "encomie"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _get_thread_lock(lock_path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(lock_path)))
    with _FILE_LOCKS_GUARD:
        lock = _FILE_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _FILE_THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def file_lock(lock_path: Path, timeout_s: float = 5.0) -> Iterator[None]:
    """Serialize access both across threads in-process and across OS processes."""
    lock_path = Path(lock_path)
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    thread_lock = _get_thread_lock(lock_path)

    remaining = max(0.0, deadline - time.monotonic())
    if not thread_lock.acquire(timeout=remaining):
        raise TimeoutError(f"Timed out waiting for thread lock: {lock_path}")

    f = None
    locked_os = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        f = open(lock_path, "a+b")

        if sys.platform.startswith("win"):
            import msvcrt

            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    locked_os = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for process file lock: {lock_path}")
                    time.sleep(0.02)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked_os = True
                    break
                except (BlockingIOError, OSError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for process file lock: {lock_path}")
                    time.sleep(0.02)

        yield
    finally:
        if f is not None:
            if locked_os:
                try:
                    if sys.platform.startswith("win"):
                        import msvcrt

                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except OSError as e:
                    logger.warning("[app_paths] Failed to release OS lock %s: %s", lock_path, e)
            try:
                f.close()
            except OSError:
                pass
        thread_lock.release()


def is_frozen_build() -> bool:
    """Return True when running from a packaged executable (PyInstaller OR Nuitka)."""
    if getattr(sys, "frozen", False):
        return True
    if "__compiled__" in globals():
        return True
    main_mod = sys.modules.get("__main__")
    return main_mod is not None and hasattr(main_mod, "__compiled__")


def atomic_write_json(path: Path, data: Any, *, indent: int | None = 2) -> None:
    """Atomically write UTF-8 JSON to `path` via sibling temp file + fsync + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = f.name
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())

        # Brief retry on Windows in case a transient reader/AV scanner holds a handle
        for attempt in range(8):
            try:
                os.replace(tmp_path, path)
                tmp_path = None
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.02 * (attempt + 1))
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _is_dir_writable(directory: Path) -> bool:
    key = os.path.normcase(os.path.abspath(str(directory)))
    with _DIR_WRITABLE_GUARD:
        cached = _DIR_WRITABLE_CACHE.get(key)
        if cached is not None:
            return cached

    probe_name: str | None = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, probe_name = tempfile.mkstemp(prefix=".encomie_probe_", suffix=".tmp", dir=str(directory))
        os.close(fd)
        writable = True
    except OSError:
        writable = False
    finally:
        if probe_name:
            try:
                os.unlink(probe_name)
            except OSError:
                pass

    with _DIR_WRITABLE_GUARD:
        _DIR_WRITABLE_CACHE[key] = writable
    return writable


def resolve_writable_data_file(rel_path: str, legacy_dir: Path | None = None) -> Path:
    """
    Resolve a writable user-data file path, preserving portable mode when
    `legacy_dir` is writable and falling back to `app_data_dir()` when
    `legacy_dir` is read-only (e.g. `C:\\Program Files\\EncoMie\\`), with
    one-time migration from any existing legacy file.
    """
    if legacy_dir is None:
        if is_frozen_build():
            legacy_dir = Path(sys.executable).parent
        else:
            legacy_dir = Path(__file__).resolve().parent.parent
    else:
        legacy_dir = Path(legacy_dir)

    legacy_file = legacy_dir / rel_path
    if _is_dir_writable(legacy_file.parent) and (not legacy_file.exists() or os.access(legacy_file, os.W_OK)):
        return legacy_file

    dst = app_data_dir() / rel_path
    dst.parent.mkdir(parents=True, exist_ok=True)
    if legacy_file.is_file() and not dst.exists():
        lock_path = dst.with_suffix(dst.suffix + ".migrate.lock")
        tmp_dst: str | None = None
        try:
            with file_lock(lock_path, timeout_s=5.0):
                if legacy_file.is_file() and not dst.exists():
                    with tempfile.NamedTemporaryFile(
                        mode="wb",
                        dir=str(dst.parent),
                        prefix=dst.name + ".",
                        suffix=".migrate.tmp",
                        delete=False,
                    ) as out_f:
                        tmp_dst = out_f.name
                        with open(legacy_file, "rb") as in_f:
                            shutil.copyfileobj(in_f, out_f)
                        out_f.flush()
                        os.fsync(out_f.fileno())
                    os.replace(tmp_dst, dst)
                    tmp_dst = None
        except (OSError, TimeoutError) as e:
            logger.warning("[app_paths] Failed to migrate %s -> %s: %s", legacy_file, dst, e)
            if tmp_dst:
                try:
                    os.unlink(tmp_dst)
                except OSError:
                    pass
    return dst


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
    with _BUNDLED_FONT_SYNC_LOCK:
        dst_dir = get_custom_fonts_dir()
        src_dir = get_bundled_fonts_dir()
        if src_dir.is_dir():
            for src in src_dir.iterdir():
                if src.is_file() and src.suffix.lower() in FONT_EXTENSIONS:
                    dst = dst_dir / src.name
                    tmp = dst.with_suffix(dst.suffix + f".tmp.{os.getpid()}")
                    try:
                        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                            shutil.copy2(src, tmp)
                            os.replace(tmp, dst)
                    except OSError:
                        try:
                            if tmp.exists():
                                tmp.unlink()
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
    if is_frozen_build():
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


def get_user_bin_dir() -> Path:
    """Machine-local per-user FFmpeg bin directory (`%LOCALAPPDATA%/EncoMie/bin`) for verified upgrades."""
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA")
        if local:
            return Path(local) / "EncoMie" / "bin"
    return app_data_dir() / "bin"


def _is_reparse_or_symlink(p: Path) -> bool:
    try:
        return p.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(p))
    except OSError:
        return True


def _verify_user_bin_binary(bin_name: str, *, public_key_b64: str | None = None) -> Path | None:
    """Fail-closed verification of a user-installed FFmpeg/FFprobe binary via its signed receipt.

    Returns the verified Path ONLY when:
      1. Neither the directory nor the binary is a symlink/junction,
      2. ``ffmpeg_receipt.json`` contains an Ed25519-verified manifest token, and
      3. ``hmac.compare_digest(compute_file_sha256(bin_path), expected_sha256)`` succeeds.
    Otherwise returns None so callers fall back cleanly to the read-only bundled ``bin/``.
    """
    import hmac

    user_dir = get_user_bin_dir()
    if not user_dir.exists() or _is_reparse_or_symlink(user_dir):
        return None
    bin_path = user_dir / bin_name
    receipt_path = user_dir / "ffmpeg_receipt.json"
    if not bin_path.is_file() or not receipt_path.is_file():
        return None
    if _is_reparse_or_symlink(bin_path) or _is_reparse_or_symlink(receipt_path):
        return None

    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        token = receipt.get("manifest_token") if isinstance(receipt, dict) else None
        if not isinstance(token, str) or not token.strip():
            return None
        from core.security import compute_file_sha256, verify_update_manifest_token

        payload = verify_update_manifest_token(token, public_key_b64=public_key_b64)
        if not isinstance(payload, dict):
            return None
        ff_pkg = payload.get("ffmpeg_package")
        if not isinstance(ff_pkg, dict):
            return None
        sha_field = "ffmpeg_sha256" if bin_name.lower() == "ffmpeg.exe" else "ffprobe_sha256"
        expected_sha = ff_pkg.get(sha_field)
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            return None
        actual_sha = compute_file_sha256(bin_path).lower()
        if not hmac.compare_digest(actual_sha, expected_sha.lower()):
            logger.warning("[app_paths] User-bin %s SHA-256 mismatch; falling back to bundled bin.", bin_name)
            return None
        return bin_path
    except Exception:
        return None


def get_bin_dir() -> Path:
    """Resolve the local `bin/` directory containing bundled FFmpeg/FFprobe binaries."""
    if is_frozen_build():
        exe_bin_dir = Path(sys.executable).parent / "bin"
        if (exe_bin_dir / "ffmpeg.exe").exists():
            return exe_bin_dir
    return Path(__file__).resolve().parent.parent / "bin"


def get_ffmpeg_path() -> str:
    """Return path to Ed25519-verified user-upgraded or bundled `ffmpeg.exe`, else `'ffmpeg'`."""
    verified_user = _verify_user_bin_binary("ffmpeg.exe")
    if verified_user is not None:
        return str(verified_user)
    candidate = get_bin_dir() / "ffmpeg.exe"
    return str(candidate) if candidate.exists() else "ffmpeg"


def get_ffprobe_path() -> str:
    """Return path to Ed25519-verified user-upgraded or bundled `ffprobe.exe`, else `'ffprobe'`."""
    verified_user = _verify_user_bin_binary("ffprobe.exe")
    if verified_user is not None:
        return str(verified_user)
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
