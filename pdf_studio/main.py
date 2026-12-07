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
    # Also mirror log into local working directory if writable
    local_log = os.path.join(BASE_DIR, "pdf_studio.log")

    root_logger = logging.getLogger("pdf_studio")
    root_logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    for target in (log_path, local_log):
        try:
            handler = RotatingFileHandler(
                target, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            handler.setFormatter(fmt)
            root_logger.addHandler(handler)
            break
        except Exception:
            continue

    return root_logger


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
                f"An unexpected error occurred (logged to pdf_studio.log):\n{exc_value}",
            )
        except Exception:
            pass

    sys.excepthook = handle_exception

    from ui.app import PDFStudioApp

    app = PDFStudioApp()

    def tk_callback_exception(exc_type, exc_value, exc_tb) -> None:
        logger.error("Tkinter callback error", exc_info=(exc_type, exc_value, exc_tb))
        try:
            messagebox.showerror("Error", f"Operation failed:\n{exc_value}")
        except Exception:
            pass

    app.report_callback_exception = tk_callback_exception  # type: ignore[method-assign]

    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        app.after(120, lambda: app.open_pdf_file(sys.argv[1]))

    app.mainloop()


if __name__ == "__main__":
    main()
