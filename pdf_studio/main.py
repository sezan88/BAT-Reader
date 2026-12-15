"""Entry point for PDF Studio desktop application."""

from __future__ import annotations

import argparse
import logging
import os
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


class _LogSanitizeFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            sanitized = msg.replace("\r", "\\r").replace("\n", "\\n")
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
    if msg and _has_file_log():
        return "An unexpected error occurred. Details have been saved to the application log."
    return "An unexpected error occurred."


def main() -> None:
    logger = _configure_logging()
    logger.info("Starting BATREADER...")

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
            except Exception:
                pass

    sys.excepthook = handle_exception
    threading.excepthook = handle_thread_exception

    try:
        from ui.app import PDFStudioApp

        app = PDFStudioApp()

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

        app.report_callback_exception = tk_callback_exception  # type: ignore[method-assign]

        if cli_args.file:
            cli_path = os.path.abspath(cli_args.file)
            if os.path.isfile(cli_path):
                app.after_idle(lambda p=cli_path: app.open_pdf_file(p))
            else:
                app.after_idle(
                    lambda p=cli_args.file: messagebox.showwarning(
                        "File Not Found",
                        f"Could not open the specified file:\n{os.path.basename(p)}",
                    ),
                )

        app.mainloop()
    except Exception as exc:
        logger.critical("Application initialization failed", exc_info=True)
        _show_error_dialog("Startup Error", _friendly_error_message(exc), app=app)
    finally:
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
