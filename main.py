import sys
import os

if "__compiled__" in globals() and not getattr(sys, "frozen", False):
    sys.frozen = True  # Nuitka standalone/onefile compatibility

# Ensure project root is in path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt
from ui.main_window import MainWindow
import subprocess


if sys.platform.startswith("win"):
    import ctypes
    # Đặt Explicit App User Model ID để Windows Taskbar gắn đúng icon của ứng dụng
    # thay vì icon mặc định của python.exe hoặc icon trong suốt
    try:
        myappid = "encomie.auto_video_editor.app.v1"
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception:
        pass

    _original_popen = subprocess.Popen

    def _hidden_popen(*args, **kwargs):
        kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)

        startupinfo = kwargs.get("startupinfo")
        if startupinfo is None:
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            kwargs["startupinfo"] = startupinfo

        return _original_popen(*args, **kwargs)

    subprocess.Popen = _hidden_popen

def _parse_cli_flags(argv: list[str]) -> tuple[str, bool, list[str]]:
    """Extract EncoMie update flags while preserving all Qt CLI arguments."""
    import argparse

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--updated-from", dest="updated_from", default="", type=str)
    parser.add_argument("--update-failed", dest="update_failed", action="store_true")
    known, remaining = parser.parse_known_args(argv[1:])
    qt_argv = [argv[0], *remaining] if argv else remaining
    return str(known.updated_from or "").strip(), bool(known.update_failed), qt_argv


def main():
    updated_from, update_failed, qt_argv = _parse_cli_flags(sys.argv)

    # Install global crash/error telemetry hook (privacy-sanitized, non-blocking)
    try:
        from core.error_reporter import install_global_excepthook, report_error
        install_global_excepthook()
        if update_failed:
            tail = ""
            try:
                base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
                upd_log = os.path.join(base, "EncoMie", "updates", "updater.log")
                if os.path.isfile(upd_log):
                    with open(upd_log, "r", encoding="utf-8", errors="replace") as fh:
                        tail = "".join(fh.readlines()[-30:])
            except OSError:
                pass
            report_error(
                "updater",
                "E_UPDATER_ROLLBACK",
                "Auto-update rolled back to previous version",
                trace=tail,
            )
    except Exception:
        pass

    # Keep the Qt GUI process unconstrained so UI stays responsive on P-cores
    # while child ffmpeg.exe render processes are isolated to the background
    # CPU set (E-cores / high-index cores) by core.render_coord.apply_cpu_limit.
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(qt_argv)
    app.setApplicationName("EncoMie")
    app.setOrganizationName("EncoMie")

    # Thiết lập Icon cho toàn bộ tiến trình ứng dụng
    from core.app_paths import get_app_icon
    app_icon = get_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    window = MainWindow(updated_from=updated_from, update_failed=update_failed)
    if not app_icon.isNull():
        window.setWindowIcon(app_icon)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
