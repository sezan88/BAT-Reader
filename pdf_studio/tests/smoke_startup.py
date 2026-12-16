import os
import sys
import tempfile

import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["BATREADER_NO_SPLASH"] = "1"

from ui.app import PDFStudioApp


def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        pdf_path = os.path.join(td, "smoke.pdf")
        doc = pymupdf.open()
        for i in range(3):
            pg = doc.new_page()
            pg.insert_text((72, 72), f"Smoke page {i + 1}")
        doc.save(pdf_path)
        doc.close()

        app = PDFStudioApp()
        app.open_pdf_file(pdf_path)
        assert app.active_doc is not None
        img = app.active_doc.render_page(0, zoom=1.0, reading_mode="light")
        assert img.width > 0 and img.height > 0
        app.after(400, app._on_app_close)
        app.mainloop()
        print("SMOKE STARTUP PASS")


if __name__ == "__main__":
    main()
