# PDF Studio (`doom-pdf-reader`)

A full-featured, dark-mode-first desktop PDF reader and editor built with Python, CustomTkinter, PyMuPDF, and `pypdf`.

## Features

- **Reading Modes:** Smart hue-preserving Dark Mode (`#1e1e2e`), warm Sepia (`#f4ecd8`), and Light Mode, plus Focus (`F11`) and Presentation (`F5`) modes.
- **Navigation & Views:** Multi-tab workspace, drag-and-drop file opening, collapsible page thumbnails with drag-to-reorder & multi-select delete, Split View with page-flip animation, smooth zoom (`50%–400%`), and `Ctrl+F` search.
- **Annotations & Editing:** 5-color highlighter (`40%` opacity), smooth Bezier freehand pen, eraser, styled text boxes, proportional resizable image insertion, collapsible sticky notes, shapes (rectangle, ellipse, arrow, line), and round-trip save with `.bak` backups and undo/redo.
- **PDF Tools:** Merge PDFs, split multi-range PDFs, extract pages, duplicate pages, and export pages as PNG/JPG (72/150/300 DPI).
- **Productivity & AI:** Collapsible Pomodoro timer with chime alarm, SQLite reading tracker, offline `pyttsx3` Text-to-Speech, Bengali translation, 3-second countdown screenshot capture, encrypted OpenAI ChatGPT sidebar & Quick Summary, and Google Drive two-way sync with offline queue.
- **Security:** Digital signature verification (`cryptography` + CMS/PKCS#7), sandboxed steganography detector (`stegano` + LSB & post-`%%EOF` scan), metadata inspector/stripper, and Fernet-encrypted API key vault.

## Setup & Run

```powershell
cd pdf_studio
pip install -r requirements.txt
python main.py
```
