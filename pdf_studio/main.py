"""Entry point for PDF Studio desktop application."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from tkinter import messagebox

# Ensure pdf_studio package directory is on sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


def _configure_logging() -> logging.Logger:
    log_path = os.path.join(os.path.expanduser("~"), ".pdf_studio", "pdf_studio.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    local_log = os.path.join(BASE_DIR, "pdf_studio.log")

    root_logger = logging.getLogger("pdf_studio")
    root_logger.setLevel(logging.INFO)
    if root_logger.handlers:
        return root_logger

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    for target in (log_path, local_log):
        try:
            handler = RotatingFileHandler(
                target, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            handler.setFormatter(fmt)
            root_logger.addHandler(handler)
        except Exception:
            continue

    return root_logger


def _friendly_error_message(exc_value: BaseException) -> str:
    """Return a user-friendly error message without exposing internal paths."""
    msg = str(exc_value).strip()
    if isinstance(exc_value, PermissionError):
        return "Permission denied while accessing a file. Close any program using it and try again."
    if isinstance(exc_value, FileNotFoundError):
        return "The requested file could not be found."
    if isinstance(exc_value, MemoryError):
        return "The application ran out of memory for this operation. Try a lower zoom level."
    if msg:
        return "An unexpected error occurred. Details have been saved to the application log."
    return "An unexpected error occurred."


def main() -> None:
    logger = _configure_logging()
    logger.info("Starting PDF Studio...")

    def handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))
        try:
            messagebox.showerror(
                "Unexpected Error",
                _friendly_error_message(exc_value),
            )
        except Exception:
            pass

    sys.excepthook = handle_exception

    app = None
    try:
        from ui.app import PDFStudioApp

        app = PDFStudioApp()

        def tk_callback_exception(exc_type, exc_value, exc_tb) -> None:
            logger.error("Tkinter callback error", exc_info=(exc_type, exc_value, exc_tb))
            try:
                messagebox.showerror("Operation Error", _friendly_error_message(exc_value))
            except Exception:
                pass

        app.report_callback_exception = tk_callback_exception  # type: ignore[method-assign]

        if len(sys.argv) > 1:
            cli_path = os.path.abspath(sys.argv[1])
            if os.path.isfile(cli_path):
                app.after(120, lambda p=cli_path: app.open_pdf_file(p))
            else:
                app.after(
                    120,
                    lambda p=sys.argv[1]: messagebox.showwarning(
                        "File Not Found",
                        f"Could not open the specified file:\n{os.path.basename(p)}",
                    ),
                )

        app.mainloop()
    except Exception as exc:
        logger.critical("Application initialization failed", exc_info=True)
        try:
            messagebox.showerror("Startup Error", _friendly_error_message(exc))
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
    finally:
        logger.info("Shutting down PDF Studio.")
        logging.shutdown()


if __name__ == "__main__":
    main()
