# Object2Font — AI Object Lettering to Font Studio

Turn any physical object letter (flowers, leaves, wood, candy, shells, etc.) into both **photographic image-based typography (PNG)** and an **installable vector digital font (`.TTF` / `.OTF` / `.SVG`)**.

## Features

- **Dark Creative & Artistic Studio UI** (zero Node.js build required — runs directly from FastAPI)
- **Dashboard & Project Management** (SQLite persistence + 3 built-in starter samples: *Daisy Floral*, *Botanical Leaves*, *Amber Wood*)
- **Upload & Visual Style Analysis**
  - Upload one or multiple reference letters (e.g. `A`, `B`, `O`, `S` for stronger consistency)
  - Automatic background removal (LAB corner color distance + floodfill + optional `rembg` neural cutout)
  - Extracts dominant K-means color palette, material label, texture detail, organic edge irregularity, stroke weight, saturation, brightness, and a synthesized AI generation prompt
- **Dual-Mode Character Generator**
  - **Local Object-Texture Synthesis Engine** (works immediately offline with zero API keys!) — extracts real foreground texture patches from your uploaded sample(s) and synthesizes `A–Z`, `a–z`, `0–9`, and punctuation with organic silhouettes, 3D bevel relief, and soft drop shadows
  - **Google Gemini AI API Integration** — configure your API key and model in *AI & Engine Settings* for photorealistic AI-generated object characters
- **Non-Destructive Letter Editor**
  - Side-by-side PNG / Binary Mask / Vector SVG preview
  - Scale, X/Y Offset, Rotation, Brightness, Contrast, Vector Threshold, Smoothing, Invert, Approve/Reject, Regenerate, or Replace with custom uploaded photo
- **Live Font Preview Studio**
  - Compare **Image-Based Object Typography** vs the **Real Compiled `.TTF` Font** loaded live via the browser `FontFace` API
  - Adjust size, letter spacing, word spacing, presets, and studio canvas backgrounds
- **Export & Download**
  - Installable **`.TTF`** (TrueType quadratic outlines)
  - Installable **`.OTF`** (OpenType CFF cubic outlines)
  - **`.PNG` Character Pack (ZIP)**
  - **`.SVG` Vector Pack (ZIP)**
  - **`project.json`** portable metadata

## Project Structure

```text
Object2Font/
├── start.bat                      # One-click Windows launcher
├── README.md
├── backend/
│   ├── main.py                    # FastAPI REST API + SPA static server
│   ├── requirements.txt
│   ├── object2font.db             # Auto-created SQLite database
│   ├── models/
│   │   └── database.py            # SQLite schema & CRUD helpers
│   ├── services/
│   │   ├── style_analysis.py      # K-means palette, texture & prompt extraction
│   │   ├── image_processor.py     # BG removal, transforms, mask & SVG vectorization
│   │   ├── character_generator.py # Local texture synthesis + Gemini AI API
│   │   ├── font_builder.py        # fontTools TTF/OTF compiler & ZIP exporters
│   │   └── sample_factory.py      # 3 built-in starter object-letter samples
│   ├── uploads/
│   ├── generated/
│   ├── exports/
│   └── samples/
└── frontend/
    ├── public/
    │   └── index.html
    └── src/
        ├── styles.css             # Creative & Artistic dark studio theme
        ├── api.js                 # REST API client
        ├── icons.js               # Inline SVG icons
        └── app.js                 # Complete 6-page interactive studio
```

## Quick Start (Windows)

Double-click `start.bat`, or run in PowerShell / CMD:

```powershell
cd C:\Users\Admin\.gemini\antigravity\scratch\Object2Font
.\backend\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

Then open **http://127.0.0.1:8000** in your browser.

## Optional Upgrades

- **Google Gemini AI generation**: Click **AI & Engine Settings** in the bottom-left sidebar and paste your Gemini API key.
- **Neural background removal (`rembg`)**:
  ```powershell
  .\backend\.venv\Scripts\python.exe -m pip install rembg
  ```
- **Potrace SVG tracing**: If `potrace.exe` is installed on your `PATH`, Object2Font automatically detects and uses it alongside OpenCV smooth Bezier vectorization.

## Installing Generated Fonts on Windows

1. Export **`.TTF`** or **`.OTF`** from the **Export & Fonts** page.
2. Right-click the downloaded file → **Install** (or double-click → **Install**).
3. Restart Word, Photoshop, Figma, or PowerPoint and choose your new typeface family name.
