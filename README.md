# PDF Studio (`doom-pdf-reader`)

A full-featured, dark-mode-first desktop PDF reader and editor built with Python, CustomTkinter, PyMuPDF, and `pypdf`.

## Features

- **Reading Modes:** Smart hue-preserving Dark Mode (`#1e1e2e`), warm Sepia (`#f4ecd8`), and Light Mode, plus Focus (`F11`) mode.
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

## Building Native Rust Components

BAT Reader uses three native Rust components on Windows (`batfx`, `splash`, and the `batfx_dark` Python extension).

1. **Install Rust** (plus Visual Studio 2022 Build Tools with the C++ workload):
   ```powershell
   winget install --id Rustlang.Rustup -e
   ```
2. **Build `batfx_dark` (PyO3 dark-mode filter):**
   ```powershell
   python -m pip install maturin
   cd pdf_studio\tools\batfx_dark
   maturin build --release
   python -m pip install --force-reinstall (Get-ChildItem target\wheels\*.whl | Select-Object -First 1).FullName
   ```
3. **Build `batfx.exe` and `splash.exe`:**
   ```powershell
   cd pdf_studio\tools\batfx
   cargo build --release
   Copy-Item -Force target\release\batfx.exe ..\..\assets\bin\batfx.exe

   cd ..\splash
   cargo build --release
   Copy-Item -Force target\release\splash.exe ..\..\assets\bin\splash.exe
   ```
4. **Package with PyInstaller:**
   ```powershell
   cd pdf_studio
   python -m PyInstaller BATReader.spec --noconfirm
   ```
