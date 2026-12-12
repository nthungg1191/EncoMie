"""
Nuitka packaging for EncoMie — compiles the app to a native binary instead of
shipping Python bytecode.

Why: the PyInstaller build (build.py) can be unpacked with `pyinstxtractor` and
the `.pyc` decompiled back to readable source in minutes, which exposes the
whole licence path (license_manager.py / security.py / entitlements.py). Nuitka
compiles Python -> C -> machine code, so there is no bytecode to decompile.

Usage:
    python build_nuitka.py                    # standalone folder (default)
    python build_nuitka.py --onefile          # single .exe (slower start, more AV noise)
    python build_nuitka.py --allow-missing-bin  # skip bin/ffmpeg.exe & ffprobe.exe check

Environment:
    ENCOMIE_BUILD_OUT  Optional override for final dist/zip output directory.

Notes:
  * The C build runs OUTSIDE the project folder (in the temp dir) so the IDE's
    file watcher / AV real-time scan can't lock Nuitka's generated .c/.o files
    mid-build. Only the finished dist is copied back into ./dist.
  * First run downloads a bundled C compiler (zig). ~5-15 min; later builds cache.
  * pip install nuitka  (done automatically here if missing)
"""

import os
import sys
import time
import shutil
import hashlib
import tempfile
import subprocess
from pathlib import Path

from packaging_manifest import (
    APP_NAME,
    APP_VERSION,
    DATA_DIRS,
    ENTRY,
    HIDDEN_MODULES,
    HIDDEN_PACKAGES,
    ICON_PATH,
    QT_PLUGINS,
    UPDATER_ENTRY,
    UPDATER_EXE_NAME,
    ensure_required_binaries,
)

VERSION = APP_VERSION


def resolve_output_dir() -> Path:
    """Resolve portable build output directory (outside workspace by default)."""
    env_out = os.environ.get("ENCOMIE_BUILD_OUT", "").strip()
    if env_out:
        return Path(env_out)
    if Path("D:/").exists():
        return Path("D:/EncoMie_App")
    return Path(__file__).resolve().parent.parent / "EncoMie_App"


# Final .exe/dist/zip land here, outside the project folder entirely (so the
# IDE/AV/git don't see or scan the build output, and it survives a `git clean`).
OUTPUT_DIR = resolve_output_dir()


def step(msg: str) -> None:
    print(f"\n{'=' * 60}\n[STEP] {msg}\n{'=' * 60}", flush=True)


def robust_rmtree(path: Path, attempts: int = 6) -> None:
    """rmtree that copes with read-only files and transient locks (AV / IDE)."""
    for i in range(attempts):
        if not path.exists():
            return
        try:
            for p in path.rglob("*"):
                try:
                    p.chmod(0o777)
                except OSError:
                    pass
            shutil.rmtree(path)
            return
        except (PermissionError, OSError) as exc:
            wait = 2 * (i + 1)
            print(f"[warn] could not remove {path} ({exc}); retry in {wait}s", flush=True)
            time.sleep(wait)
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        raise RuntimeError(f"Cannot clean {path} — close the IDE / stop AV scanning it and retry.")


def kill_stale_builders() -> None:
    """Best-effort: kill leftover compiler processes from a crashed build."""
    if os.name != "nt":
        return
    for name in ("zig.exe", "scons.exe", "gcc.exe", "clang.exe", "ld.exe"):
        subprocess.run(["taskkill", "/F", "/IM", name, "/T"],
                       capture_output=True)


def build_nuitka_cmd(build_dir: Path, onefile: bool) -> list[str]:
    qt_plugins_flag = (
        "--include-qt-plugins=sensible,multimedia"
        if QT_PLUGINS == ("sensible", "multimedia")
        else f"--include-qt-plugins={','.join(QT_PLUGINS)}"
    )
    cmd = [
        sys.executable, "-m", "nuitka",
        "--standalone",
        "--assume-yes-for-downloads",
        "--enable-plugin=pyqt6",
        qt_plugins_flag,
        "--windows-console-mode=disable",
        f"--windows-icon-from-ico={ICON_PATH}",
    ]
    for data_dir in DATA_DIRS:
        cmd.append(f"--include-data-dir={data_dir}={data_dir}")
    for pkg in HIDDEN_PACKAGES:
        cmd.append(f"--include-package={pkg}")

    # Keep critical One-Word / QtMultimedia flags explicit and extend with manifest modules.
    explicit_modules = ("core.word_aligner", "PyQt6.QtMultimedia")
    cmd.extend([
        "--include-module=core.word_aligner",
        "--include-module=PyQt6.QtMultimedia",
    ])
    seen_modules = set(explicit_modules)
    for mod in HIDDEN_MODULES:
        if mod not in seen_modules:
            cmd.append(f"--include-module={mod}")
            seen_modules.add(mod)

    cmd.extend([
        "--python-flag=no_asserts",
        "--python-flag=no_docstrings",
        f"--company-name={APP_NAME}",
        f"--product-name={APP_NAME}",
        f"--file-version={APP_VERSION}",
        f"--product-version={APP_VERSION}",
        f"--file-description={APP_NAME} Auto Video Editor",
        f"--output-dir={build_dir}",
        f"--output-filename={APP_NAME}.exe",
        "--remove-output",
    ])
    if onefile:
        cmd.append("--onefile")
    cmd.append(ENTRY)
    return cmd


def run_nuitka(build_dir: Path, onefile: bool) -> Path:
    cmd = build_nuitka_cmd(build_dir, onefile)

    print("  " + " ".join(cmd), flush=True)
    for attempt in (1, 2):
        result = subprocess.run(cmd)
        if result.returncode == 0:
            break
        if attempt == 1:
            print("[warn] Nuitka failed (often a transient file lock); "
                  "killing builders, cleaning, retrying once...", flush=True)
            kill_stale_builders()
            time.sleep(3)
            robust_rmtree(build_dir)
        else:
            raise SystemExit("Nuitka build failed twice — see output above.")

    if onefile:
        produced = build_dir / f"{APP_NAME}.exe"
        if not produced.exists():
            raise SystemExit(f"Expected {produced} not found.")
        return produced

    for cand in (build_dir / "main.dist", build_dir / f"{Path(ENTRY).stem}.dist"):
        if cand.exists():
            return cand
    raise SystemExit(f"Nuitka .dist folder not found under {build_dir}")


def sha256_file(path: Path) -> str:
    """Return lowercase SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_updater_nuitka_cmd(build_dir: Path) -> list[str]:
    """Build Nuitka command for the tiny stdlib-only EncomieUpdater.exe."""
    return [
        sys.executable, "-m", "nuitka",
        "--onefile",
        "--assume-yes-for-downloads",
        "--windows-console-mode=disable",
        f"--windows-icon-from-ico={ICON_PATH}",
        "--python-flag=no_asserts",
        "--python-flag=no_docstrings",
        f"--company-name={APP_NAME}",
        f"--product-name={APP_NAME} Updater",
        f"--file-version={APP_VERSION}",
        f"--product-version={APP_VERSION}",
        f"--file-description={APP_NAME} Auto-Updater",
        f"--output-dir={build_dir}",
        f"--output-filename={UPDATER_EXE_NAME}",
        "--remove-output",
        UPDATER_ENTRY,
    ]


def run_updater_nuitka(build_dir: Path) -> Path:
    """Compile updater_entry.py into standalone EncomieUpdater.exe."""
    updater_build_dir = build_dir / "updater"
    updater_build_dir.mkdir(parents=True, exist_ok=True)
    cmd = build_updater_nuitka_cmd(updater_build_dir)

    print("  " + " ".join(cmd), flush=True)
    for attempt in (1, 2):
        result = subprocess.run(cmd)
        if result.returncode == 0:
            break
        if attempt == 1:
            print("[warn] Updater Nuitka build failed (often a transient file lock); "
                  "killing builders, cleaning, retrying once...", flush=True)
            kill_stale_builders()
            time.sleep(3)
            robust_rmtree(updater_build_dir)
            updater_build_dir.mkdir(parents=True, exist_ok=True)
        else:
            raise SystemExit("Updater Nuitka build failed twice — see output above.")

    produced = updater_build_dir / UPDATER_EXE_NAME
    if not produced.exists():
        raise SystemExit(f"Expected {produced} not found.")
    return produced


def main() -> None:
    root = Path(__file__).resolve().parent
    os.chdir(root)
    onefile = "--onefile" in sys.argv
    allow_missing_bin = "--allow-missing-bin" in sys.argv
    output_dir = resolve_output_dir()

    step(f"Checking bundled FFmpeg binaries ({APP_NAME} v{APP_VERSION})")
    ensure_required_binaries(root, allow_missing=allow_missing_bin)

    step("Installing runtime dependencies (requirements.txt)")
    req = root / "requirements.txt"
    if req.exists():
        subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(req)], check=True)

    step("Ensuring Nuitka is installed")
    try:
        import nuitka  # noqa: F401
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "nuitka"], check=True)

    # Build outside the workspace so IDE/AV file locks don't break Scons.
    build_dir = Path(tempfile.gettempdir()) / "encomie-nuitka-build"

    step("Cleaning previous output")
    kill_stale_builders()
    robust_rmtree(build_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    robust_rmtree(output_dir / "dist")
    build_dir.mkdir(parents=True, exist_ok=True)

    step("Compiling with Nuitka (this takes a while)")
    produced = run_nuitka(build_dir, onefile)

    step(f"Compiling standalone updater ({UPDATER_EXE_NAME})")
    produced_updater = run_updater_nuitka(build_dir)

    step(f"Assembling {output_dir / 'dist'} (app + {UPDATER_EXE_NAME})")
    dist_root = output_dir / "dist" / APP_NAME
    dist_root.mkdir(parents=True, exist_ok=True)

    if onefile:
        shutil.copy2(produced, dist_root / f"{APP_NAME}.exe")
    else:
        for item in produced.iterdir():
            target = dist_root / item.name
            if item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)

    shutil.copy2(produced_updater, dist_root / UPDATER_EXE_NAME)
    print(f"[INFO] Copied updater -> {dist_root / UPDATER_EXE_NAME}")

    step(f"Creating update ZIP (without bin/) -> {APP_NAME}_v{VERSION}_Windows_Update.zip")
    update_zip_base = output_dir / f"{APP_NAME}_v{VERSION}_Windows_Update"
    update_zip_path = output_dir / f"{APP_NAME}_v{VERSION}_Windows_Update.zip"
    if update_zip_path.exists():
        update_zip_path.unlink()
    shutil.make_archive(str(update_zip_base), "zip", output_dir / "dist", APP_NAME)

    step(f"Copying FFmpeg into {dist_root / 'bin'}")
    src_bin = root / "bin"
    if src_bin.exists():
        shutil.copytree(src_bin, dist_root / "bin", dirs_exist_ok=True)
        print(f"[INFO] Copied FFmpeg -> {dist_root / 'bin'}")
    else:
        print("[WARNING] bin/ not found — place ffmpeg.exe / ffprobe.exe manually.")

    step(f"Creating full distribution ZIP -> {APP_NAME}_v{VERSION}_Windows_Full.zip")
    full_zip_base = output_dir / f"{APP_NAME}_v{VERSION}_Windows_Full"
    full_zip_path = output_dir / f"{APP_NAME}_v{VERSION}_Windows_Full.zip"
    if full_zip_path.exists():
        full_zip_path.unlink()
    shutil.make_archive(str(full_zip_base), "zip", output_dir / "dist", APP_NAME)

    step("Cleaning temp build dir")
    robust_rmtree(build_dir)

    app_exe_path = dist_root / f"{APP_NAME}.exe"
    update_zip_size = update_zip_path.stat().st_size
    update_zip_sha256 = sha256_file(update_zip_path)
    app_exe_size = app_exe_path.stat().st_size
    app_exe_sha256 = sha256_file(app_exe_path)

    print(f"\n[SUCCESS] Nuitka build complete.")
    print(f"  App:        {app_exe_path}")
    print(f"  Updater:    {dist_root / UPDATER_EXE_NAME}")
    print(f"  Update Zip: {update_zip_path}")
    print(f"  Full Zip:   {full_zip_path}")
    print("\n[RELEASE ARTIFACT METADATA]")
    print(f"  {update_zip_path.name}:")
    print(f"    size:   {update_zip_size} bytes")
    print(f"    sha256: {update_zip_sha256}")
    print(f"  {app_exe_path.name}:")
    print(f"    size:   {app_exe_size} bytes")
    print(f"    sha256: {app_exe_sha256}")
    print("\n>> Test the .exe end to end (activate a licence + run a full render)")
    print(">> and scan it with your AV before distributing.")


if __name__ == "__main__":
    main()
