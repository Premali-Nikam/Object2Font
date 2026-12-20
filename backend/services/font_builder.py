"""TrueType (.ttf) and OpenType (.otf) font compiler and pack exporter using fontTools."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from PIL import Image

from .character_generator import safe_char_filename
from .image_processor import extract_contours

UNITS_PER_EM = 1000
ASCENDER = 820
DESCENDER = -180
CAP_HEIGHT = 720
X_HEIGHT = 530


def _sanitize_family_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9 _-]+", "", name or "").strip()
    return cleaned or "Object2Font Custom"


def _ps_name(family: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", family)
    return f"{cleaned or 'Object2Font'}-Regular"


def _glyph_name(ch: str) -> str:
    code = ord(ch)
    if ch.isalnum() and code < 128:
        special_digits = {
            "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
            "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
        }
        return special_digits.get(ch, ch)
    return f"uni{code:04X}"


def _build_notdef_tt() -> Any:
    pen = TTGlyphPen(None)
    # Outer box (counter-clockwise in TTF? Actually TrueType prefers CW outer, CCW inner)
    pen.moveTo((60, 0))
    pen.lineTo((60, 700))
    pen.lineTo((540, 700))
    pen.lineTo((540, 0))
    pen.closePath()
    # Inner hole
    pen.moveTo((130, 70))
    pen.lineTo((470, 70))
    pen.lineTo((470, 630))
    pen.lineTo((130, 630))
    pen.closePath()
    return pen.glyph()


def _build_notdef_cff() -> Any:
    pen = T2CharStringPen(600, None)
    pen.moveTo((60, 0))
    pen.lineTo((540, 0))
    pen.lineTo((540, 700))
    pen.lineTo((60, 700))
    pen.closePath()
    pen.moveTo((130, 70))
    pen.lineTo((130, 630))
    pen.lineTo((470, 630))
    pen.lineTo((470, 70))
    pen.closePath()
    return pen.getCharString()


def _contour_to_font_coords(
    contours: list[list[tuple[float, float]]],
    img_w: int,
    img_h: int,
    char: str,
    side_bearing: int = 58,
) -> tuple[list[list[tuple[int, int]]], int, int]:
    """Scale and map mask contours (Y-down pixels) to OpenType font units (Y-up em-space)."""
    if not contours:
        return [], 420, 0

    all_x = [pt[0] for c in contours for pt in c]
    all_y = [pt[1] for c in contours for pt in c]
    x_min, x_max = min(all_x), max(all_x)
    y_min, y_max = min(all_y), max(all_y)
    bw = max(1.0, x_max - x_min)
    bh = max(1.0, y_max - y_min)

    # Target vertical height & baseline placement per character class
    if char in ".,":
        target_h = 185.0
        baseline_y = 0.0
    elif char == "-":
        target_h = 130.0
        baseline_y = 260.0
    elif char in "gjpqy":
        target_h = 680.0
        baseline_y = -150.0
    elif char.islower():
        if char in "bdfhklt":
            target_h = 700.0
            baseline_y = 0.0
        else:
            target_h = X_HEIGHT
            baseline_y = 0.0
    else:
        target_h = CAP_HEIGHT
        baseline_y = 0.0

    scale = target_h / bh
    # Keep wide punctuation/symbols balanced
    scaled_w = bw * scale
    if scaled_w > 980.0:
        scale *= 980.0 / scaled_w
        scaled_w = bw * scale

    font_contours: list[list[tuple[int, int]]] = []
    for c in contours:
        f_pts: list[tuple[int, int]] = []
        for px, py in c:
            fx = int(round((px - x_min) * scale + side_bearing))
            fy = int(round((y_max - py) * scale + baseline_y))
            f_pts.append((fx, fy))
        if len(f_pts) >= 3:
            font_contours.append(f_pts)

    advance_width = max(180, int(round(scaled_w + side_bearing * 2)))
    lsb = side_bearing
    return font_contours, advance_width, lsb


def _signed_area(pts: list[tuple[int, int]]) -> float:
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s * 0.5


def _load_glyph_contours(mask_path: str | Path, char: str, side_bearing: int) -> tuple[list[list[tuple[int, int]]], int, int]:
    p = Path(mask_path)
    if not p.exists():
        return [], 420, 0
    with Image.open(p) as img:
        mask = np.array(img.convert("L"), dtype=np.uint8)
    mask = (mask >= 127).astype(np.uint8) * 255
    contours = extract_contours(mask, epsilon_factor=0.0044)
    return _contour_to_font_coords(contours, mask.shape[1], mask.shape[0], char, side_bearing=side_bearing)


def build_fonts(
    project: dict[str, Any],
    glyphs: list[dict[str, Any]],
    out_dir: str | Path,
) -> dict[str, Any]:
    """Compile both .ttf (TrueType) and .otf (OpenType CFF) installable fonts for a project."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    settings = project.get("settings") or {}
    family = _sanitize_family_name(settings.get("font_family") or project.get("name") or "Object2Font")
    ps = _ps_name(family)
    letter_spacing = int(settings.get("letter_spacing", 0))
    word_spacing = max(140, min(680, int(settings.get("word_spacing", 260))))
    side_bearing = max(16, min(180, 56 + letter_spacing // 2))

    usable_glyphs = [
        g for g in glyphs if g.get("status") == "ready" and g.get("approved", True) and g.get("mask_path")
    ]

    glyph_order = [".notdef", "space"]
    cmap: dict[int, str] = {32: "space"}
    glyph_data: dict[str, tuple[list[list[tuple[int, int]]], int, int]] = {}

    for g in usable_glyphs:
        ch = g["char"]
        if not ch or len(ch) != 1:
            continue
        code = ord(ch)
        gname = _glyph_name(ch)
        if gname in glyph_data:
            continue
        contours, adv, lsb = _load_glyph_contours(g["mask_path"], ch, side_bearing=side_bearing)
        if not contours:
            continue
        glyph_order.append(gname)
        cmap[code] = gname
        glyph_data[gname] = (contours, adv, lsb)

    name_strings = {
        "familyName": family,
        "styleName": "Regular",
        "uniqueFontIdentifier": f"Object2Font-{ps}-v{project.get('font_version', 1)}",
        "fullName": f"{family} Regular",
        "psName": ps,
        "version": f"Version 1.{project.get('font_version', 0)}",
    }

    # ── 1. Compile TrueType (.ttf) ───────────────────────────────────────────
    tt_glyphs: dict[str, Any] = {
        ".notdef": _build_notdef_tt(),
        "space": TTGlyphPen(None).glyph(),
    }
    metrics: dict[str, tuple[int, int]] = {
        ".notdef": (600, 60),
        "space": (word_spacing, 0),
    }

    for gname, (contours, adv, lsb) in glyph_data.items():
        pen = TTGlyphPen(None)
        for c in contours:
            pts = list(c)
            # In Y-up font coordinates:
            # extract_contours gave outer positive signed area in Y-down, which flips sign in Y-up.
            # TrueType expects CW outer (negative signed area in Y-up) and CCW holes (positive).
            # We simply pass through the already consistently opposite winding from extract_contours!
            n = len(pts)
            mid0 = (int(round((pts[-1][0] + pts[0][0]) * 0.5)), int(round((pts[-1][1] + pts[0][1]) * 0.5)))
            pen.moveTo(mid0)
            for i in range(n):
                p = pts[i]
                pn = pts[(i + 1) % n]
                mid = (int(round((p[0] + pn[0]) * 0.5)), int(round((p[1] + pn[1]) * 0.5)))
                pen.qCurveTo(p, mid)
            pen.closePath()
        tt_glyphs[gname] = pen.glyph()
        metrics[gname] = (adv, lsb)

    ttf_file = out_path / f"{ps}.ttf"
    fb_ttf = FontBuilder(UNITS_PER_EM, isTTF=True)
    fb_ttf.setupGlyphOrder(glyph_order)
    fb_ttf.setupCharacterMap(cmap)
    fb_ttf.setupGlyf(tt_glyphs)
    fb_ttf.setupHorizontalMetrics(metrics)
    fb_ttf.setupHorizontalHeader(ascent=ASCENDER, descent=DESCENDER)
    fb_ttf.setupNameTable(name_strings)
    fb_ttf.setupOS2(
        sTypoAscender=ASCENDER,
        sTypoDescender=DESCENDER,
        usWinAscent=ASCENDER,
        usWinDescent=abs(DESCENDER),
    )
    fb_ttf.setupPost()
    fb_ttf.save(str(ttf_file))

    # ── 2. Compile OpenType CFF (.otf) ───────────────────────────────────────
    charstrings: dict[str, Any] = {
        ".notdef": _build_notdef_cff(),
        "space": T2CharStringPen(word_spacing, None).getCharString(),
    }

    for gname, (contours, adv, _lsb) in glyph_data.items():
        pen = T2CharStringPen(adv, None)
        for c in contours:
            # CFF expects CCW outer (positive signed area in Y-up) and CW holes (negative).
            # Reverse TrueType contour order to match CFF convention!
            pts = list(reversed(c))
            n = len(pts)
            mid0 = ((pts[-1][0] + pts[0][0]) * 0.5, (pts[-1][1] + pts[0][1]) * 0.5)
            pen.moveTo(mid0)
            for i in range(n):
                p = pts[i]
                pn = pts[(i + 1) % n]
                mid = ((p[0] + pn[0]) * 0.5, (p[1] + pn[1]) * 0.5)
                # Convert quadratic (prev, p, mid) to cubic control points
                prev = ((pts[i - 1][0] + p[0]) * 0.5, (pts[i - 1][1] + p[1]) * 0.5)
                c1 = (prev[0] + (2.0 / 3.0) * (p[0] - prev[0]), prev[1] + (2.0 / 3.0) * (p[1] - prev[1]))
                c2 = (mid[0] + (2.0 / 3.0) * (p[0] - mid[0]), mid[1] + (2.0 / 3.0) * (p[1] - mid[1]))
                pen.curveTo(c1, c2, mid)
            pen.closePath()
        charstrings[gname] = pen.getCharString()

    otf_file = out_path / f"{ps}.otf"
    fb_otf = FontBuilder(UNITS_PER_EM, isTTF=False)
    fb_otf.setupGlyphOrder(glyph_order)
    fb_otf.setupCharacterMap(cmap)
    fb_otf.setupCFF(
        psName=ps,
        fontInfo={"FullName": f"{family} Regular", "FamilyName": family, "Weight": "Regular"},
        charStringsDict=charstrings,
        privateDict={},
    )
    fb_otf.setupHorizontalMetrics(metrics)
    fb_otf.setupHorizontalHeader(ascent=ASCENDER, descent=DESCENDER)
    fb_otf.setupNameTable(name_strings)
    fb_otf.setupOS2(
        sTypoAscender=ASCENDER,
        sTypoDescender=DESCENDER,
        usWinAscent=ASCENDER,
        usWinDescent=abs(DESCENDER),
    )
    fb_otf.setupPost()
    fb_otf.save(str(otf_file))

    return {
        "family_name": family,
        "ps_name": ps,
        "glyph_count": len(glyph_data),
        "ttf_path": str(ttf_file),
        "otf_path": str(otf_file),
        "ttf_bytes": ttf_file.stat().st_size,
        "otf_bytes": otf_file.stat().st_size,
        "characters": sorted(chr(k) for k in cmap.keys() if k != 32),
    }


def export_asset_zip(
    project: dict[str, Any],
    glyphs: list[dict[str, Any]],
    kind: str,
    out_zip_path: str | Path,
) -> Path:
    """Create a downloadable ZIP archive of approved PNG character art or SVG vector glyphs."""
    zip_path = Path(out_zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    slug = _ps_name(project.get("name") or "Object2Font")

    with zipfile.ZipFile(str(zip_path), "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for g in glyphs:
            if g.get("status") != "ready" or not g.get("approved", True):
                continue
            ch = g["char"]
            stem = safe_char_filename(ch)
            if kind == "png":
                src = Path(g.get("image_path") or "")
                if src.exists():
                    zf.write(str(src), arcname=f"{slug}_png/{stem}.png")
            elif kind == "svg":
                src = Path(g.get("svg_path") or "")
                if src.exists():
                    zf.write(str(src), arcname=f"{slug}_svg/{stem}.svg")

        # Include manifest README
        manifest = {
            "project": project.get("name"),
            "export_type": kind,
            "material": project.get("material_label"),
            "glyphs": [g["char"] for g in glyphs if g.get("status") == "ready" and g.get("approved", True)],
        }
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))

    return zip_path
