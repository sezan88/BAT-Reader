# BAT Reader

**Built by sezan88** · **License: AGPL-3.0**

A dark-mode desktop PDF reader for Windows built for long reading sessions, studying, and getting work done without subscriptions, bloat, or sending your files anywhere you didn't ask them to go.

---

## Why I built this

Most PDF readers either look like they were designed in 2003, blind you with a bright white page at 2 AM, or lock basic things like annotations, merging, and splitting behind a paid plan. The free ones are often slow, cluttered with upsells, or quietly push your documents to the cloud.

I wanted a single lightweight Windows reader that respects my eyes, keeps my files on my own machine by default, and packs the tools I actually use when reading papers and textbooks — highlights that don't hide text, smooth scrolling, quick notes, a Pomodoro timer, and basic security checks for PDFs from the internet. So I built BAT Reader.

It's still in beta (`v0.1.1-beta.1`), and I'm improving it as I use it myself.

---

## Download

Grab the latest Windows build from the [Releases page](https://github.com/sezan88/BAT-Reader/releases).

- **Requirements:** Windows 10 or 11, 64-bit.
- **How to run:** Unzip the downloaded folder, then open `BATReader.exe`.
  - Windows SmartScreen may show an "unknown publisher" warning because the build isn't code-signed yet — click **More info** → **Run anyway**.
- **Beta warning:** This is a beta release for testing. It may contain bugs, so back up important PDFs before editing and saving them.
- **Feedback:** Report bugs or suggestions on the [Issues page](https://github.com/sezan88/BAT-Reader/issues). Include the app version and steps to reproduce if you can.

---

## What's inside

- **Comfortable reading:** Smart hue-preserving Dark Mode (`#1e1e2e`), warm Sepia (`#f4ecd8`), and Light Mode, plus distraction-free Focus Mode (`F11`).
- **Fast navigation:** Multi-tab workspace, drag-and-drop opening, collapsible page thumbnails (drag to reorder, multi-select delete), Split View, smooth eased scrolling with low-res instant drafts, editable zoom (`50%–400%`), and `Ctrl+F` search integrated right into the toolbar.
- **Annotations that stay yours:** 5-color highlighter with adjustable opacity (`10%–100%`, multiply blend in Light/Sepia so text stays readable), freehand pen, eraser, Typewriter text boxes, image insertion, sticky notes, and shapes (rectangle, ellipse, arrow, line) — saved back into the PDF with undo/redo and automatic recovery copy on failed save replace.
- **PDF utilities:** Merge, multi-range split, extract single pages, duplicate pages, and export pages as PNG/JPG (72–600 DPI).
- **Study & optional cloud tools:** Pomodoro timer with alarm, local SQLite reading tracker, offline Text-to-Speech, Bengali translation, 3-second countdown screenshot-to-PDF, optional Gemini AI sidebar, and optional Google Drive two-way sync.
  - External services (AI, translation, Drive sync) are **off by default** and ask for confirmation before sending anything.
- **Security tools:** Digital signature verification (flags SHA-1 and weak RSA keys), steganography scanner (post-`%%EOF` and image checks with size guards), metadata inspector/stripper, and a Fernet-encrypted vault backed by the Windows Credential Manager.

---

## Running from source

```powershell
cd pdf_studio
pip install -r requirements.txt
python main.py
```

---

## License

Copyright (C) 2026 sezan88. Licensed under the [GNU Affero General Public License v3.0](LICENSE) (see also [NOTICE](NOTICE)).
