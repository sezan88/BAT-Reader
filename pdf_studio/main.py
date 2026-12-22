"""Entry point for PDF Studio desktop application."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from tkinter import messagebox

# Ensure pdf_studio package directory is on sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

if "--splash-child" in sys.argv:
    from ui.splash_child import main as _splash_child_main

    raise SystemExit(_splash_child_main())

if "--bat-fx" in sys.argv:
    from ui.bat_fx import main as _bat_fx_main

    raise SystemExit(_bat_fx_main())


_USER_HOME = os.path.expanduser("~")


class _LogSanitizeFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            sanitized = msg.replace("\r", "\\r").replace("\n", "\\n")
            if _USER_HOME:
                sanitized = sanitized.replace(_USER_HOME, "~")
            record.msg = sanitized
            record.args = ()
        except Exception:
            pass
        return True


def _configure_logging() -> logging.Logger:
    log_dir = os.path.join(os.path.expanduser("~"), ".pdf_studio")
    log_path = os.path.join(log_dir, "pdf_studio.log")
    try:
        os.makedirs(log_dir, exist_ok=True)
        try:
            os.chmod(log_dir, 0o700)
        except Exception:
            pass
        if sys.platform == "win32":
            username = os.environ.get("USERNAME", "").strip()
            if username:
                try:
                    r1 = subprocess.run(
                        ["icacls", log_dir, "/grant:r", f"{username}:(OI)(CI)F"],
                        check=False,
                        capture_output=True,
                        creationflags=0x08000000,
                    )
                    if r1.returncode == 0:
                        subprocess.run(
                            ["icacls", log_dir, "/inheritance:r"],
                            check=False,
                            capture_output=True,
                            creationflags=0x08000000,
                        )
                except Exception:
                    pass
    except Exception:
        pass

    root_logger = logging.getLogger("pdf_studio")
    root_logger.setLevel(logging.INFO)
    if root_logger.handlers:
        return root_logger

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    flt = _LogSanitizeFilter()

    try:
        handler = RotatingFileHandler(
            log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(fmt)
        handler.addFilter(flt)
        root_logger.addHandler(handler)
    except Exception:
        pass

    if not root_logger.handlers:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh.addFilter(flt)
        root_logger.addHandler(sh)

    return root_logger


def _has_file_log() -> bool:
    return any(isinstance(h, logging.FileHandler) for h in logging.getLogger("pdf_studio").handlers)


def _show_error_dialog(title: str, msg: str, app=None) -> None:
    try:
        if app is not None and app.winfo_exists():
            messagebox.showerror(title, msg, parent=app)
            return
    except Exception:
        pass
    if tk._default_root is not None:
        try:
            messagebox.showerror(title, msg)
            return
        except Exception:
            pass
    tmp = None
    try:
        tmp = tk.Tk()
        tmp.withdraw()
        messagebox.showerror(title, msg, parent=tmp)
    except Exception:
        pass
    finally:
        if tmp is not None:
            try:
                tmp.destroy()
            except Exception:
                pass


def _friendly_error_message(exc_value: BaseException) -> str:
    """Return a user-friendly error message without exposing internal paths."""
    try:
        from core.pdf_engine import PDFStudioError

        if isinstance(exc_value, PDFStudioError):
            return str(exc_value)
    except Exception:
        pass
    msg = str(exc_value).strip()
    if isinstance(exc_value, PermissionError):
        return "Permission denied while accessing a file. Close any program using it and try again."
    if isinstance(exc_value, FileNotFoundError):
        return "The requested file could not be found."
    if isinstance(exc_value, MemoryError):
        return "The application ran out of memory for this operation. Try a lower zoom level."
    log_path = os.path.join(os.path.expanduser("~"), ".pdf_studio", "pdf_studio.log")
    if os.environ.get("BATREADER_DEBUG") == "1":
        import traceback
        tb_lines = traceback.format_exception(type(exc_value), exc_value, exc_value.__traceback__)
        tail = "".join(tb_lines[-15:])
        return f"{type(exc_value).__name__}: {exc_value}\n\nLog: {log_path}\n\n{tail}"
    if msg and _has_file_log():
        return f"An unexpected error occurred. Details have been saved to:\n{log_path}"
    return "An unexpected error occurred."


def main() -> None:
    logger = _configure_logging()
    from version import VERSION
    logger.info("Starting BATREADER v%s...", VERSION)

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("file", nargs="?")
    cli_args, _ = parser.parse_known_args()

    app = None
    _cb_last_seen: dict = {}
    _cb_timestamps: list = []

    def handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))
        _show_error_dialog("Unexpected Error", _friendly_error_message(exc_value), app=app)

    def handle_thread_exception(args) -> None:
        if issubclass(args.exc_type, SystemExit):
            return
        logger.critical(
            "Unhandled thread exception in %s",
            getattr(args.thread, "name", "worker"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
        msg = _friendly_error_message(args.exc_value)
        if app is not None:
            try:
                app.after(0, lambda m=msg: _show_error_dialog("Unexpected Error", m, app=app))
                return
            except Exception as exc:
                logger.warning("Could not schedule thread exception dialog: %s", exc)

    sys.excepthook = handle_exception
    threading.excepthook = handle_thread_exception

    def tk_callback_exception(exc_type, exc_value, exc_tb) -> None:
        logger.error("Tkinter callback error", exc_info=(exc_type, exc_value, exc_tb))
        now = time.monotonic()
        sig = (exc_type.__name__, str(exc_value))
        if now - _cb_last_seen.get(sig, 0.0) < 5.0:
            return
        _cb_timestamps[:] = [t for t in _cb_timestamps if now - t < 30.0]
        if len(_cb_timestamps) >= 3:
            return
        _cb_last_seen[sig] = now
        _cb_timestamps.append(now)
        _show_error_dialog("Operation Error", _friendly_error_message(exc_value), app=app)

    use_splash = os.environ.get("BATREADER_NO_SPLASH") != "1"
    child = None

    def _send(line: str) -> None:
        if child is None or child.stdin is None:
            return
        try:
            child.stdin.write(line + "\n")
            child.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def _open_cli_file(target_app, file_arg: str) -> None:
        cli_path = os.path.abspath(file_arg)
        if os.path.isfile(cli_path):
            target_app.after_idle(lambda p=cli_path: target_app.open_pdf_file(p))
        else:
            target_app.after_idle(
                lambda p=file_arg: messagebox.showwarning(
                    "File Not Found",
                    f"Could not open the specified file:\n{os.path.basename(p)}",
                ),
            )

    def ensure_bat_fx(target_app) -> None:
        if getattr(target_app, "bat_fx", None) is None:
            from ui.bat_fx import BatFXHost

            target_app.bat_fx = BatFXHost(settings_getter=target_app.get_settings)
            target_app.bat_fx.start()

    try:
        if not use_splash:
            from ui.app import PDFStudioApp

            app = PDFStudioApp()
            app.report_callback_exception = tk_callback_exception  # type: ignore[method-assign]
            ensure_bat_fx(app)

            if cli_args.file:
                _open_cli_file(app, cli_args.file)
            app.mainloop()
            return

        try:
            entry = os.path.abspath(__file__)
            cmd = [sys.executable, "--splash-child"] if getattr(sys, "frozen", False) else [sys.executable, entry, "--splash-child"]
            child = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                close_fds=True,
            )
        except Exception as exc:
            logger.warning("Could not start splash child: %s", exc)
            child = None

        from ui.app import PDFStudioApp

        class _StartupHooks:
            def on_root_ready(self, _root_app) -> None:
                pass

            def on_progress(self, _p: float, text: str) -> None:
                _send(f"STATUS {text}")

        app = PDFStudioApp(startup_hooks=_StartupHooks())
        app.report_callback_exception = tk_callback_exception  # type: ignore[method-assign]
        _send("READY")

        t_poll0 = time.monotonic()

        def _poll_child() -> None:
            try:
                if not app.winfo_exists():
                    return
            except tk.TclError:
                return
            done = child is None or child.poll() is not None
            if not done and (time.monotonic() - t_poll0) > 50.0:
                try:
                    child.kill()
                except Exception:
                    pass
                done = True
            if done:
                ensure_bat_fx(app)
                app.deiconify()
                app.lift()
                app.focus_force()
                if cli_args.file:
                    _open_cli_file(app, cli_args.file)
            else:
                app.after(30, _poll_child)

        app.after(30, _poll_child)
        app.mainloop()
    except Exception as exc:
        logger.critical("Application initialization failed", exc_info=True)
        _send("ABORT")
        if child is not None and child.poll() is None:
            try:
                child.kill()
                child.wait(timeout=1)
            except Exception:
                pass
        _show_error_dialog("Startup Error", _friendly_error_message(exc), app=app)
    finally:
        if app is not None and getattr(app, "bat_fx", None) is not None:
            try:
                app.bat_fx.stop()
            except Exception:
                pass
        if child is not None and child.poll() is None:
            try:
                _send("ABORT")
                child.kill()
                child.wait(timeout=1)
            except Exception:
                pass
        if app is not None:
            try:
                app.storage.close()
            except Exception:
                pass
            try:
                app.destroy()
            except Exception:
                pass
        logger.info("Shutting down BATREADER.")
        logging.shutdown()


if __name__ == "__main__":
    main()
