"""Standalone Windows atomic updater for EncoMie.

Compiled with Nuitka (--onefile) into EncomieUpdater.exe using ONLY the Python
standard library (no PyQt6, no requests, no PyNaCl).

Usage:
    python updater_entry.py --plan <path_to_plan.json>
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import errno
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

DEFAULT_PRESERVE: tuple[str, ...] = (
    "bin",
    "presets",
    "settings.json",
    "selections.json",
    "settings.lock",
    "_update_backup",
)

_SHA256_CHUNK_SIZE = 1024 * 1024

# Win32 constants for process/file lock checks
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5
_ERROR_SHARING_VIOLATION = 32
_ERROR_INVALID_PARAMETER = 87
_DELETE = 0x00010000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def compute_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_SHA256_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _make_logger(log_path: Path | None):
    """Create a best-effort append-only timestamped file logger."""
    def _log(msg: str) -> None:
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        line = f"[{ts}] {msg}\n"
        if log_path is not None:
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
                return
            except OSError:
                pass
        try:
            sys.stderr.write(line)
        except Exception:
            pass

    return _log


def _wait_pid_windows(pid: int, deadline: float) -> bool:
    """Wait for a Windows PID to exit via OpenProcess + WaitForSingleObject."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, int(pid))
    if not handle:
        err = ctypes.get_last_error()
        if err == _ERROR_INVALID_PARAMETER:
            return True
        # Fall back to os.kill(pid, 0) polling on access-denied or unexpected error
        return _wait_pid_poll(pid, deadline)

    try:
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        res = kernel32.WaitForSingleObject(handle, remaining_ms)
        if res == _WAIT_OBJECT_0:
            return True
        if res == _WAIT_TIMEOUT:
            return False
        return _wait_pid_poll(pid, deadline)
    finally:
        kernel32.CloseHandle(handle)


def _wait_pid_poll(pid: int, deadline: float) -> bool:
    """Fallback PID wait using os.kill(pid, 0)."""
    while True:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            # Process exists but we lack permission to signal it
            pass
        except OSError as exc:
            if getattr(exc, "errno", None) == errno.ESRCH:
                return True
            if getattr(exc, "winerror", None) == _ERROR_INVALID_PARAMETER:
                return True
            if getattr(exc, "winerror", None) != _ERROR_ACCESS_DENIED:
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def _is_file_locked_windows(path: Path) -> bool:
    """Return True if another process holds an open/executing handle to path."""
    if not path.exists():
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    handle = kernel32.CreateFileW(
        str(path),
        _DELETE | _GENERIC_WRITE,
        0,  # Exclusive access: fails if any other process has it open/running
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE or not handle:
        err = ctypes.get_last_error()
        if err == _ERROR_FILE_NOT_FOUND:
            return False
        if err in (_ERROR_SHARING_VIOLATION, _ERROR_ACCESS_DENIED):
            return True
        return False

    kernel32.CloseHandle(handle)
    return False


def wait_for_process_exit(
    pid: int,
    install_dir: Path,
    timeout_s: float = 20.0,
    *,
    exe_name: str = "EncoMie.exe",
) -> bool:
    """Wait for `pid` to exit and for `install_dir / exe_name` to be unlocked.

    Returns True when the target process has exited and no instance of
    `exe_name` inside `install_dir` holds file locks before `timeout_s`.
    """
    deadline = time.monotonic() + max(0.0, float(timeout_s))

    if isinstance(pid, int) and pid > 0:
        if os.name == "nt":
            pid_exited = _wait_pid_windows(pid, deadline)
        else:
            pid_exited = _wait_pid_poll(pid, deadline)
        if not pid_exited:
            return False

    if os.name == "nt":
        target_exe = Path(install_dir) / exe_name
        while _is_file_locked_windows(target_exe):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    return True


def _robust_remove(path: Path, attempts: int = 6) -> None:
    """Remove a file or directory tree, retrying transient locks/read-only flags."""
    for i in range(attempts):
        if not path.exists() and not path.is_symlink():
            return
        try:
            if path.is_dir() and not path.is_symlink():
                for child in path.rglob("*"):
                    try:
                        child.chmod(0o777)
                    except OSError:
                        pass
                shutil.rmtree(path)
            else:
                try:
                    path.chmod(0o777)
                except OSError:
                    pass
                path.unlink()
            return
        except (PermissionError, OSError):
            if i + 1 == attempts:
                raise
            time.sleep(0.25 * (i + 1))


def _move_with_retry(src: Path, dst: Path, attempts: int = 6) -> None:
    """Move a file or directory, retrying transient PermissionError/OSError.

    Cleans any partially created ``dst`` before retrying so cross-drive
    ``shutil.move`` can never nest ``src`` inside an existing ``dst`` folder.
    """
    for i in range(attempts):
        try:
            if dst.exists() or dst.is_symlink():
                _robust_remove(dst)
            shutil.move(str(src), str(dst))
            return
        except (PermissionError, OSError):
            if i + 1 == attempts:
                raise
            if dst.exists() or dst.is_symlink():
                try:
                    _robust_remove(dst)
                except Exception:
                    pass
            time.sleep(0.25 * (i + 1))


def _is_elevated_windows() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _launch_deelevated_via_shell(exe_path: Path, args: list[str], cwd: Path, log) -> bool:
    """When updater ran elevated via UAC, launch app at medium integrity via shell token."""
    if os.name != "nt":
        return False
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

        hwnd = user32.GetShellWindow()
        if not hwnd:
            return False
        shell_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(shell_pid))
        if not shell_pid.value:
            return False

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TOKEN_DUPLICATE = 0x0002
        TOKEN_QUERY = 0x0008
        TOKEN_ASSIGN_PRIMARY = 0x0001
        MAXIMUM_ALLOWED = 0x02000000
        SecurityImpersonation = 2
        TokenPrimary = 1
        LOGON_WITH_PROFILE = 0x00000001

        shell_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, shell_pid.value)
        if not shell_proc:
            return False
        shell_tok = wintypes.HANDLE()
        primary_tok = wintypes.HANDLE()
        try:
            if not advapi32.OpenProcessToken(shell_proc, TOKEN_DUPLICATE | TOKEN_QUERY, ctypes.byref(shell_tok)):
                return False
            if not advapi32.DuplicateTokenEx(
                shell_tok,
                MAXIMUM_ALLOWED,
                None,
                SecurityImpersonation,
                TokenPrimary,
                ctypes.byref(primary_tok),
            ):
                return False

            class STARTUPINFOW(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("lpReserved", wintypes.LPWSTR),
                    ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR),
                    ("dwX", wintypes.DWORD),
                    ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD),
                    ("dwYSize", wintypes.DWORD),
                    ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD),
                    ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD),
                    ("wShowWindow", wintypes.WORD),
                    ("cbReserved2", wintypes.WORD),
                    ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE),
                    ("hStdOutput", wintypes.HANDLE),
                    ("hStdError", wintypes.HANDLE),
                ]

            class PROCESS_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("hProcess", wintypes.HANDLE),
                    ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD),
                    ("dwThreadId", wintypes.DWORD),
                ]

            si = STARTUPINFOW()
            si.cb = ctypes.sizeof(STARTUPINFOW)
            pi = PROCESS_INFORMATION()
            cmdline = subprocess.list2cmdline([str(exe_path), *args])
            ok = advapi32.CreateProcessWithTokenW(
                primary_tok,
                LOGON_WITH_PROFILE,
                str(exe_path),
                cmdline,
                0,
                None,
                str(cwd),
                ctypes.byref(si),
                ctypes.byref(pi),
            )
            if ok:
                kernel32.CloseHandle(pi.hThread)
                kernel32.CloseHandle(pi.hProcess)
                log(f"Launched de-elevated process via shell token: {cmdline}")
                return True
            return False
        finally:
            if primary_tok.value:
                kernel32.CloseHandle(primary_tok)
            if shell_tok.value:
                kernel32.CloseHandle(shell_tok)
            kernel32.CloseHandle(shell_proc)
    except Exception as exc:
        log(f"De-elevated launch fallback ({exc})")
        return False


def _launch_detached(exe_path: Path, args: list[str], cwd: Path, log) -> None:
    """Launch `exe_path` detached without shell=True (de-elevating if running as Admin)."""
    if not exe_path.is_file():
        log(f"Relaunch skipped: executable not found at {exe_path}")
        return
    if _is_elevated_windows():
        if _launch_deelevated_via_shell(exe_path, args, cwd, log):
            return
    cmd = [str(exe_path), *args]
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "shell": False,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    try:
        subprocess.Popen(cmd, **kwargs)
        log(f"Launched detached process: {cmd}")
    except OSError as exc:
        log(f"Failed to launch {cmd}: {exc}")


def _is_parent_or_same(parent: Path, child: Path) -> bool:
    """Return True if `parent` is equal to or an ancestor of `child`."""
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def execute_update_plan(plan: dict[str, Any], *, relaunch: bool = True) -> bool:
    """Execute an atomic swap update plan with automatic rollback on failure."""
    log_path_raw = plan.get("log_path")
    log_path = Path(log_path_raw).resolve() if log_path_raw else None
    log = _make_logger(log_path)

    schema = plan.get("schema", 1)
    old_version = str(plan.get("old_version", ""))
    new_version = str(plan.get("new_version", ""))
    exe_name = str(plan.get("exe_name", "EncoMie.exe"))
    expected_sha = str(plan.get("expected_exe_sha256", "")).strip().lower()
    pid = int(plan.get("pid", 0) or 0)

    log(f"Starting update plan (schema={schema}, {old_version} -> {new_version}, pid={pid})")

    if schema != 1:
        log(f"Unsupported plan schema: {schema}")
        return False

    if exe_name != "EncoMie.exe":
        log(f"Refusing unexpected exe_name: {exe_name!r}")
        return False

    try:
        install_dir = Path(plan["install_dir"]).resolve()
        staging_dir = Path(plan["staging_dir"]).resolve()
        backup_dir = Path(plan["backup_dir"]).resolve()
    except (KeyError, TypeError, ValueError) as exc:
        log(f"Invalid plan paths: {exc}")
        return False

    # Validate paths before waiting or touching anything
    if not install_dir.is_dir():
        log(f"install_dir does not exist or is not a directory: {install_dir}")
        return False
    if not staging_dir.is_dir():
        log(f"staging_dir does not exist or is not a directory: {staging_dir}")
        return False
    if install_dir.parent == install_dir or backup_dir.parent == backup_dir:
        log("Refusing to operate on filesystem root.")
        return False
    if install_dir == staging_dir or install_dir == backup_dir or staging_dir == backup_dir:
        log("install_dir, staging_dir, and backup_dir must be distinct paths.")
        return False
    if _is_parent_or_same(backup_dir, install_dir) or _is_parent_or_same(backup_dir, staging_dir):
        log("backup_dir must not be an ancestor of install_dir or staging_dir.")
        return False

    # Step (b): wait for main app PID and any other EncoMie.exe locks in install_dir
    log(f"Waiting for PID {pid} and file locks in {install_dir}...")
    if not wait_for_process_exit(pid, install_dir, timeout_s=20.0, exe_name=exe_name):
        log(f"Timed out waiting for process/locks to release in {install_dir}.")
        if relaunch:
            _launch_detached(install_dir / exe_name, ["--update-failed"], install_dir, log)
        return False
    log("Process exited and executable lock is clear.")

    # Step (c): re-verify staged executable SHA-256 BEFORE touching install_dir
    staged_exe = (staging_dir / exe_name).resolve()
    if not _is_parent_or_same(staging_dir, staged_exe) or not staged_exe.is_file():
        log(f"Staged executable missing or invalid (possible AV quarantine): {staged_exe}")
        if relaunch:
            _launch_detached(install_dir / exe_name, ["--update-failed"], install_dir, log)
        return False
    if not expected_sha:
        log("Missing expected_exe_sha256 in update plan.")
        if relaunch:
            _launch_detached(install_dir / exe_name, ["--update-failed"], install_dir, log)
        return False
    try:
        staged_sha = compute_sha256(staged_exe).lower()
    except OSError as exc:
        log(f"Failed to hash staged executable {staged_exe}: {exc}")
        if relaunch:
            _launch_detached(install_dir / exe_name, ["--update-failed"], install_dir, log)
        return False
    if not hmac.compare_digest(staged_sha, expected_sha):
        log(f"Staged executable SHA-256 mismatch: expected={expected_sha}, actual={staged_sha}")
        if relaunch:
            _launch_detached(install_dir / exe_name, ["--update-failed"], install_dir, log)
        return False
    log(f"Verified staged executable SHA-256: {staged_sha}")

    # Build case-insensitive preserve set (always protect mandatory user/runtime items + backup_dir)
    raw_preserve = plan.get("preserve")
    preserve_lower: set[str] = {name.lower() for name in DEFAULT_PRESERVE}
    if isinstance(raw_preserve, (list, tuple, set)):
        preserve_lower.update(str(name).lower() for name in raw_preserve)
    preserve_lower.add(backup_dir.name.lower())

    # Step (d): cleanly recreate backup_dir
    try:
        if backup_dir.exists():
            _robust_remove(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"Failed to prepare backup_dir {backup_dir}: {exc}")
        if relaunch:
            _launch_detached(install_dir / exe_name, ["--update-failed"], install_dir, log)
        return False

    moved_to_backup: list[str] = []
    installed_items: list[str] = []

    try:
        # Step (e): Backup phase
        log(f"Backing up replaceable items from {install_dir} to {backup_dir}...")
        for item in sorted(install_dir.iterdir(), key=lambda p: p.name.lower()):
            if item.name.lower() in preserve_lower:
                continue
            dst = backup_dir / item.name
            _move_with_retry(item, dst)
            moved_to_backup.append(item.name)
        log(f"Backed up {len(moved_to_backup)} item(s).")

        # Step (f): Install phase
        log(f"Installing new items from {staging_dir} to {install_dir}...")
        for item in sorted(staging_dir.iterdir(), key=lambda p: p.name.lower()):
            if item.name.lower() in preserve_lower:
                continue
            dst = install_dir / item.name
            installed_items.append(item.name)
            _move_with_retry(item, dst)
        log(f"Installed {len(installed_items)} item(s).")

        # Step (g): Post-swap sanity check
        installed_exe = install_dir / exe_name
        if not installed_exe.is_file():
            raise RuntimeError(f"Post-swap check failed: {installed_exe} is missing.")
        installed_sha = compute_sha256(installed_exe).lower()
        if not hmac.compare_digest(installed_sha, expected_sha):
            raise RuntimeError(
                f"Post-swap SHA-256 mismatch: expected={expected_sha}, actual={installed_sha}"
            )
        log(f"Post-swap verification passed ({installed_sha}).")

    except Exception as exc:
        # Step (h): Automatic rollback
        log(f"Update swap failed ({type(exc).__name__}: {exc}). Initiating rollback...")
        log(traceback.format_exc().rstrip())
        rollback_errors: list[str] = []

        for name in reversed(installed_items):
            target = install_dir / name
            if target.exists() or target.is_symlink():
                try:
                    _robust_remove(target)
                except Exception as rm_exc:
                    rollback_errors.append(f"remove {name}: {rm_exc}")

        for name in reversed(moved_to_backup):
            src = backup_dir / name
            dst = install_dir / name
            if src.exists() or src.is_symlink():
                try:
                    if dst.exists() or dst.is_symlink():
                        _robust_remove(dst)
                    _move_with_retry(src, dst)
                except Exception as mv_exc:
                    rollback_errors.append(f"restore {name}: {mv_exc}")

        if rollback_errors:
            log(f"Rollback completed with errors: {'; '.join(rollback_errors)}")
        else:
            log(f"Rollback succeeded: restored {len(moved_to_backup)} item(s).")

        if relaunch:
            _launch_detached(install_dir / exe_name, ["--update-failed"], install_dir, log)
        return False

    # Step (i): Success
    log(f"Update succeeded ({old_version} -> {new_version}).")
    if relaunch:
        args = ["--updated-from", old_version] if old_version else ["--updated-from", "unknown"]
        _launch_detached(install_dir / exe_name, args, install_dir, log)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EncoMie atomic updater")
    parser.add_argument("--plan", required=True, help="Path to update plan JSON file")
    parser.add_argument(
        "--no-relaunch",
        action="store_true",
        help="Do not relaunch EncoMie after applying the update",
    )
    args = parser.parse_args(argv)

    plan_path = Path(args.plan)
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except Exception as exc:
        sys.stderr.write(f"Failed to load update plan {plan_path}: {exc}\n")
        return 1

    if not isinstance(plan, dict):
        sys.stderr.write("Update plan JSON must be an object.\n")
        return 1

    ok = execute_update_plan(plan, relaunch=not args.no_relaunch)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
