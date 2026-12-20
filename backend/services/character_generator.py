"""Dual-mode character generation engine: Local Object-Texture Synthesis & Gemini AI API."""

from __future__ import annotations

import base64
import hashlib
import io
import math
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .image_processor import (
    build_binary_mask,
    crop_and_normalize,
    load_rgba,
    mask_to_svg,
    remove_background,
    save_png,
)

UPPERCASE = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
LOWERCASE = list("abcdefghijklmnopqrstuvwxyz")
NUMBERS = list("0123456789")
PUNCTUATION = list("!?.,:;-+*/&@#()")

ALL_CHARSETS: dict[str, list[str]] = {
    "uppercase": UPPERCASE,
    "lowercase": LOWERCASE,
    "numbers": NUMBERS,
    "punctuation": PUNCTUATION,
    "core": UPPERCASE + NUMBERS,
    "full": UPPERCASE + LOWERCASE + NUMBERS + PUNCTUATION,
}


def char_category(ch: str) -> str:
    if ch in UPPERCASE:
        return "uppercase"
    if ch in LOWERCASE:
        return "lowercase"
    if ch in NUMBERS:
        return "numbers"
    return "punctuation"


def safe_char_filename(ch: str) -> str:
    """Create a filesystem-safe unique filename stem for any printable character on Windows."""
    if ch.isupper() and ch.isalpha():
        return f"U_{ch}"
    if ch.islower() and ch.isalpha():
        return f"L_{ch}"
    if ch.isdigit():
        return f"N_{ch}"
    return f"P_{ord(ch):03d}"


def _find_base_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\ARIALBD.TTF",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\calibrib.ttf",
        r"C:\Windows\Fonts\impact.ttf",
        r"C:\Windows\Fonts\verdanab.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _render_char_mask(
    char: str,
    size: int = 512,
    organic_roughness: float = 0.45,
    stroke_scale: float = 1.0,
    seed: int = 0,
) -> np.ndarray:
    """Render a high-resolution, organically textured silhouette mask for a target character."""
    rng = np.random.default_rng(seed)

    # Slightly smaller baseline placement for punctuation / lowercase consistency
    if char in UPPERCASE or char in NUMBERS:
        font_px = int(size * 0.78)
    elif char in LOWERCASE:
        font_px = int(size * 0.74)
    else:
        font_px = int(size * 0.64)

    font = _find_base_font(font_px)
    mask_img = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask_img)
    bbox = draw.textbbox((0, 0), char, font=font)
    tw = max(1, bbox[2] - bbox[0])
    th = max(1, bbox[3] - bbox[1])

    # Keep glyphs centered proportionally inside canvas
    x = (size - tw) / 2.0 - bbox[0]
    y = (size - th) / 2.0 - bbox[1]
    if char in "gjpqy":
        y += size * 0.04
    elif char in ".,":
        y = size * 0.80 - bbox[3]

    draw.text((x, y), char, fill=255, font=font)
    mask = np.array(mask_img, dtype=np.uint8)

    # Adjust stroke weight subtly to match reference sample boldness
    dilation = int(round((stroke_scale - 1.0) * 14))
    if dilation > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dilation * 2 + 1, dilation * 2 + 1))
        mask = cv2.dilate(mask, k, iterations=1)
    elif dilation < 0:
        kd = abs(dilation)
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kd * 2 + 1, kd * 2 + 1))
        mask = cv2.erode(mask, k, iterations=1)

    # Apply organic edge displacement matching object irregularity
    rough = max(0.0, min(1.0, organic_roughness))
    if rough > 0.06:
        # Smooth low-frequency noise field so edges look handcrafted/botanical, not jagged
        grid_n = 36
        noise_x = rng.normal(0.0, 1.0, (grid_n, grid_n)).astype(np.float32)
        noise_y = rng.normal(0.0, 1.0, (grid_n, grid_n)).astype(np.float32)
        disp_x = cv2.resize(noise_x, (size, size), interpolation=cv2.INTER_CUBIC)
        disp_y = cv2.resize(noise_y, (size, size), interpolation=cv2.INTER_CUBIC)
        amp = rough * 9.5

        yy, xx = np.meshgrid(np.arange(size, dtype=np.float32), np.arange(size, dtype=np.float32), indexing="ij")
        map_x = np.clip(xx + disp_x * amp, 0, size - 1)
        map_y = np.clip(yy + disp_y * amp, 0, size - 1)
        warped = cv2.remap(mask, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderValue=0)

        # Add subtle scalloped organic bumps along boundary for floral/leaf-like objects
        if rough > 0.35:
            fine_noise = rng.normal(0.0, 1.0, (72, 72)).astype(np.float32)
            fine = cv2.resize(fine_noise, (size, size), interpolation=cv2.INTER_CUBIC)
            blurred = cv2.GaussianBlur(warped.astype(np.float32), (11, 11), 3.0)
            edge_band = (blurred > 35) & (blurred < 220)
            bump = blurred + fine * (rough * 72.0) * edge_band
            mask = np.clip(bump, 0, 255).astype(np.uint8)
        else:
            mask = warped

        mask = (cv2.GaussianBlur(mask, (3, 3), 0.7) >= 120).astype(np.uint8) * 255

    return mask


def _extract_object_patches(
    ref_paths: list[str | Path],
    patch_size: int = 86,
    max_patches: int = 38,
) -> tuple[list[np.ndarray], np.ndarray]:
    """Extract rich opaque RGBA texture patches directly from reference object letter(s)."""
    patches: list[np.ndarray] = []
    all_colors: list[np.ndarray] = []
    half = patch_size // 2

    for ref_p in ref_paths:
        p = Path(ref_p)
        if not p.exists():
            continue
        rgba = np.array(load_rgba(p).resize((512, 512), Image.Resampling.LANCZOS), dtype=np.uint8)
        alpha = rgba[:, :, 3]
        fg = alpha > 160
        if np.count_nonzero(fg) > 50:
            all_colors.append(rgba[:, :, :3][fg])

        # Prefer interior pixels whose neighborhood is mostly foreground
        fg_float = fg.astype(np.float32)
        density = cv2.boxFilter(fg_float, -1, (patch_size, patch_size))
        ys, xs = np.where(density > 0.72)

        if len(xs) < 10:
            ys, xs = np.where(density > 0.42)
        if len(xs) < 5:
            ys, xs = np.where(fg)
        if len(xs) == 0:
            continue

        rng = np.random.default_rng(77 + len(patches))
        pick_count = min(max_patches, max(8, len(xs) // 300))
        idxs = rng.choice(len(xs), size=min(pick_count, len(xs)), replace=False)
        for idx in idxs:
            cx, cy = int(xs[idx]), int(ys[idx])
            x0 = max(0, min(512 - patch_size, cx - half))
            y0 = max(0, min(512 - patch_size, cy - half))
            crop = rgba[y0 : y0 + patch_size, x0 : x0 + patch_size].copy()
            # Fill sparse transparent corners with nearby median color to prevent dark seams
            c_alpha = crop[:, :, 3]
            if np.mean(c_alpha > 120) < 0.45:
                continue
            patches.append(crop)

    if all_colors:
        merged = np.concatenate(all_colors, axis=0)
        mean_rgb = np.median(merged, axis=0).astype(np.uint8)
    else:
        mean_rgb = np.array([180, 180, 190], dtype=np.uint8)

    return patches, mean_rgb


def _create_soft_brush(size: int) -> np.ndarray:
    """Crisp interior, feathered outer rim so stamped objects stay sharp and vivid (never muddy)."""
    yy, xx = np.mgrid[0:size, 0:size]
    c = (size - 1) * 0.5
    dist = np.sqrt((xx - c) ** 2 + (yy - c) ** 2) / max(1.0, c)
    # Keep inner 68% completely opaque, feather smoothly only across the outer rim
    alpha = np.clip((1.0 - dist) / 0.32, 0.0, 1.0)
    return (alpha * alpha * (3.0 - 2.0 * alpha)).astype(np.float32)


def _synthesize_texture_surface(
    mask: np.ndarray,
    patches: list[np.ndarray],
    mean_rgb: np.ndarray,
    texture_scale: float = 1.0,
    seed: int = 0,
) -> np.ndarray:
    """Fill a letter mask by crisply layering actual object patches from the reference sample(s).

    Uses alpha-over compositing (not multi-layer averaging) so distinct petals, leaves,
    pebbles, wood grain, and highlights stay razor sharp across the entire alphabet.
    """
    rng = np.random.default_rng(seed)
    h, w = mask.shape

    # Seed base canvas with a slightly deeper material tone so edges look rich and dimensional
    canvas_rgb = np.zeros((h, w, 3), dtype=np.float32)
    canvas_rgb[:, :] = np.clip(mean_rgb.astype(np.float32) * 0.88, 0, 255)

    if not patches:
        return np.clip(canvas_rgb, 0, 255).astype(np.uint8)

    # First lay down a crisp tiled seamless base from a large patch so no gap ever looks flat
    base_tile = patches[0]
    bt_size = int(round(max(80, min(190, 128 * max(0.6, min(1.6, texture_scale))))))
    bt_res = cv2.resize(base_tile, (bt_size, bt_size), interpolation=cv2.INTER_CUBIC)[:, :, :3].astype(np.float32)
    for ty in range(0, h, bt_size):
        for tx in range(0, w, bt_size):
            tile = np.rot90(bt_res, int(rng.integers(0, 4)))
            th = min(bt_size, h - ty)
            tw = min(bt_size, w - tx)
            canvas_rgb[ty : ty + th, tx : tx + tw] = tile[:th, :tw]

    ys, xs = np.where(mask > 80)
    if len(xs) == 0:
        return np.clip(canvas_rgb, 0, 255).astype(np.uint8)

    scale = max(0.55, min(1.85, texture_scale))
    stamp_size = int(round(max(58, min(164, 102 * scale))))
    brush = _create_soft_brush(stamp_size)

    # Moderate spacing so each stamped object remains distinct & readable
    step = max(24, int(stamp_size * 0.48))
    grid_ys = np.arange(0, h, step)
    grid_xs = np.arange(0, w, step)

    centers: list[tuple[int, int]] = []
    for gy in grid_ys:
        for gx in grid_xs:
            y0, y1 = max(0, gy - 14), min(h, gy + 14)
            x0, x1 = max(0, gx - 14), min(w, gx + 14)
            if np.any(mask[y0:y1, x0:x1] > 90):
                jx = int(np.clip(gx + rng.integers(-step // 3, step // 3 + 1), 0, w - 1))
                jy = int(np.clip(gy + rng.integers(-step // 3, step // 3 + 1), 0, h - 1))
                centers.append((jx, jy))

    rng.shuffle(centers)
    half = stamp_size // 2

    for cx, cy in centers:
        patch = patches[int(rng.integers(0, len(patches)))]
        rot_k = int(rng.integers(0, 4))
        p_work = np.rot90(patch, rot_k)
        if rng.random() > 0.5:
            p_work = np.fliplr(p_work)

        p_res = cv2.resize(p_work, (stamp_size, stamp_size), interpolation=cv2.INTER_CUBIC)
        # Subtle contrast & brightness jitter preserves vibrant object colors
        gain = float(rng.uniform(0.95, 1.05))
        p_rgb = np.clip(p_res[:, :, :3].astype(np.float32) * gain, 0, 255)
        p_alpha = (p_res[:, :, 3].astype(np.float32) / 255.0) * brush

        x0 = cx - half
        y0 = cy - half
        x1 = x0 + stamp_size
        y1 = y0 + stamp_size

        ix0, iy0 = max(0, x0), max(0, y0)
        ix1, iy1 = min(w, x1), min(h, y1)
        if ix1 <= ix0 or iy1 <= iy0:
            continue

        px0, py0 = ix0 - x0, iy0 - y0
        px1, py1 = px0 + (ix1 - ix0), py0 + (iy1 - iy0)

        a = p_alpha[py0:py1, px0:px1, None]
        dst = canvas_rgb[iy0:iy1, ix0:ix1]
        canvas_rgb[iy0:iy1, ix0:ix1] = p_rgb[py0:py1, px0:px1] * a + dst * (1.0 - a)

    return np.clip(canvas_rgb, 0, 255).astype(np.uint8)


def _apply_3d_relief_and_shadow(
    surface_rgb: np.ndarray,
    mask: np.ndarray,
    bevel_strength: float = 0.55,
    shadow_strength: float = 0.45,
) -> Image.Image:
    """Add crisp physical depth (subtle bevel lighting + rim highlight + contact shadow)."""
    h, w = mask.shape
    mask_f = (cv2.GaussianBlur(mask, (5, 5), 1.0).astype(np.float32)) / 255.0

    # Distance transform gives rounded sculptural surface height
    dist = cv2.distanceTransform((mask > 100).astype(np.uint8), cv2.DIST_L2, 5)
    max_d = max(1.0, float(np.percentile(dist[mask > 100], 95)) if np.any(mask > 100) else 1.0)
    height = np.clip(dist / max_d, 0.0, 1.0)
    height = cv2.GaussianBlur(height, (9, 9), 2.5)

    # Surface normals from gradient of height
    gx = cv2.Sobel(height, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(height, cv2.CV_32F, 0, 1, ksize=3)
    # Key light from top-left (-0.65, -0.65, 0.65)
    light = (-gx * 0.72 - gy * 0.72) * bevel_strength * 28.0
    ao = 0.86 + 0.14 * np.clip(height * 1.4, 0.0, 1.0)

    lit = surface_rgb.astype(np.float32) * ao[:, :, None] + light[:, :, None]
    lit = np.clip(lit, 0, 255).astype(np.uint8)

    fg_rgba = np.zeros((h, w, 4), dtype=np.uint8)
    fg_rgba[:, :, :3] = lit
    fg_rgba[:, :, 3] = np.clip(mask_f * 255.0, 0, 255).astype(np.uint8)
    fg_img = Image.fromarray(fg_rgba, mode="RGBA")

    if shadow_strength <= 0.02:
        return fg_img

    # Soft studio drop shadow underneath
    sh_alpha = fg_img.split()[3].filter(ImageFilter.GaussianBlur(radius=7.5))
    sh_arr = np.array(sh_alpha, dtype=np.float32) * min(0.65, shadow_strength * 0.72)
    shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sh_solid = Image.new("RGBA", (w, h), (8, 10, 14, 255))
    shadow_layer.paste(sh_solid, (4, 8), Image.fromarray(np.clip(sh_arr, 0, 255).astype(np.uint8), mode="L"))
    return Image.alpha_composite(shadow_layer, fg_img)


def generate_local_character(
    char: str,
    ref_paths: list[str | Path],
    out_image_path: str | Path,
    out_mask_path: str | Path,
    out_svg_path: str | Path,
    style: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    variation_seed: int | None = None,
    cached_patches: tuple[list[np.ndarray], np.ndarray] | None = None,
) -> dict[str, Any]:
    """Generate a single object-textured character locally without any external API."""
    style = style or {}
    settings = settings or {}
    metrics = style.get("metrics") or {}

    base_seed = int(hashlib.md5(char.encode("utf-8")).hexdigest()[:8], 16)
    seed = base_seed if variation_seed is None else (base_seed ^ variation_seed)

    # Blend user slider with measured sample organic roughness
    ref_rough = float(metrics.get("organic_irregularity", 0.42))
    user_rough = float(settings.get("organic_roughness", 0.45))
    roughness = max(0.0, min(1.0, 0.45 * ref_rough + 0.55 * user_rough))

    ref_weight = float(metrics.get("stroke_weight", 0.21))
    stroke_scale = max(0.85, min(1.30, 0.90 + ref_weight * 0.85))
    texture_scale = float(settings.get("texture_scale", 1.0))
    bevel_strength = float(settings.get("bevel_strength", 0.55))
    shadow_strength = float(settings.get("shadow_strength", 0.45))
    threshold = int(settings.get("vector_threshold", 128))
    smoothing = float(settings.get("vector_smoothing", 2.0))

    canvas_size = 512
    if cached_patches is not None:
        patches, mean_rgb = cached_patches
    else:
        patches, mean_rgb = _extract_object_patches(ref_paths)

    mask = _render_char_mask(
        char=char,
        size=canvas_size,
        organic_roughness=roughness,
        stroke_scale=stroke_scale,
        seed=seed,
    )
    surface = _synthesize_texture_surface(
        mask=mask,
        patches=patches,
        mean_rgb=mean_rgb,
        texture_scale=texture_scale,
        seed=seed + 17,
    )
    final_img = _apply_3d_relief_and_shadow(
        surface_rgb=surface,
        mask=mask,
        bevel_strength=bevel_strength,
        shadow_strength=shadow_strength,
    )

    save_png(final_img, out_image_path)

    # Build clean vector mask from the silhouette (without drop shadow inflating the contour!)
    vec_mask = build_binary_mask(
        Image.fromarray(
            np.dstack([surface, mask]),
            mode="RGBA",
        ),
        threshold=threshold,
        smoothing=smoothing,
    )
    save_png(Image.fromarray(vec_mask, mode="L"), out_mask_path)
    svg_str = mask_to_svg(vec_mask, fill_color="#111118")
    Path(out_svg_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_svg_path).write_text(svg_str, encoding="utf-8")

    return {
        "char": char,
        "category": char_category(char),
        "source": "local",
        "image_path": str(out_image_path),
        "mask_path": str(out_mask_path),
        "svg_path": str(out_svg_path),
    }


def _image_to_b64_png(path: str | Path, max_dim: int = 512) -> str:
    img = load_rgba(path)
    # Place onto clean white background for Gemini image understanding
    bg = Image.new("RGB", img.size, (255, 255, 255))
    bg.paste(img, mask=img.split()[3])
    if max(bg.size) > max_dim:
        bg.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    bg.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def generate_gemini_character(
    char: str,
    ref_paths: list[str | Path],
    out_image_path: str | Path,
    out_mask_path: str | Path,
    out_svg_path: str | Path,
    api_key: str,
    model: str = "gemini-2.0-flash-exp-image-generation",
    style: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a single object-letter image via Google Gemini API using the reference sample(s)."""
    if not api_key or not api_key.strip():
        raise ValueError("Gemini API key is not configured. Open AI Settings to add your key or use Local Mode.")

    style = style or {}
    settings = settings or {}
    style_prompt = style.get("prompt") or "Match the exact physical object material, color palette, and texture of the reference image."
    case_hint = (
        f"uppercase capital letter '{char}'"
        if char in UPPERCASE
        else f"lowercase letter '{char}'"
        if char in LOWERCASE
        else f"digit number '{char}'"
        if char in NUMBERS
        else f"punctuation symbol '{char}'"
    )

    parts: list[dict[str, Any]] = [
        {
            "text": (
                f"Generate the {case_hint} as a single isolated sculptural physical typography piece.\n"
                f"Strictly replicate the exact physical object material, color palette, textures, scale, and lighting from the reference letter image(s) attached.\n"
                f"Style details: {style_prompt}\n"
                f"Output ONLY the single centered character '{char}' on a pure solid flat white #FFFFFF background. "
                f"No extra characters, no frame, no watermark, no text captions."
            )
        }
    ]
    for rp in ref_paths[:3]:
        if Path(rp).exists():
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/png",
                        "data": _image_to_b64_png(rp, max_dim=512),
                    }
                }
            )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key.strip()}"
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
    }

    with httpx.Client(timeout=90.0) as client:
        resp = client.post(url, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Gemini API error ({resp.status_code}): {resp.text[:320]}")
        data = resp.json()

    img_bytes: bytes | None = None
    for cand in data.get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                img_bytes = base64.b64decode(inline["data"])
                break
        if img_bytes:
            break

    if not img_bytes:
        raise RuntimeError("Gemini API did not return an image. Check the selected model name and API quota.")

    raw = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
    transparent = remove_background(raw, tolerance=30)
    normalized = crop_and_normalize(transparent, canvas_size=512, padding_ratio=0.08)
    save_png(normalized, out_image_path)

    threshold = int(settings.get("vector_threshold", 128))
    smoothing = float(settings.get("vector_smoothing", 2.0))
    vec_mask = build_binary_mask(normalized, threshold=threshold, smoothing=smoothing)
    save_png(Image.fromarray(vec_mask, mode="L"), out_mask_path)
    svg_str = mask_to_svg(vec_mask, fill_color="#111118")
    Path(out_svg_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_svg_path).write_text(svg_str, encoding="utf-8")

    return {
        "char": char,
        "category": char_category(char),
        "source": "ai",
        "image_path": str(out_image_path),
        "mask_path": str(out_mask_path),
        "svg_path": str(out_svg_path),
    }


def extract_shared_patches(ref_paths: list[str | Path]) -> tuple[list[np.ndarray], np.ndarray]:
    """Convenience wrapper to precompute patches once when generating a batch of characters."""
    return _extract_object_patches(ref_paths)
