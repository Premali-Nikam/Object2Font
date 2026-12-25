"""Dual-mode character generation engine: Local Object-Texture Synthesis & Gemini AI API."""

from __future__ import annotations

import base64
import hashlib
import io
import math
from pathlib import Path
from typing import Any
from urllib.parse import quote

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


def _compute_tubular_height_and_normals(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute inflated 3D tubular height field (0..1) and unit surface normals (nx, ny) for a binary mask."""
    bin_mask = (mask > 100).astype(np.uint8)
    dist = cv2.distanceTransform(bin_mask, cv2.DIST_L2, 5).astype(np.float32)
    fg = bin_mask > 0
    if not np.any(fg):
        z = np.zeros_like(dist)
        return z, z, z, fg

    # Use 96th percentile as tube radius so wide junctions don't flatten slender strokes
    max_d = max(1.0, float(np.percentile(dist[fg], 96)))
    d_norm = np.clip(dist / max_d, 0.0, 1.0)
    # Softly smooth distance transform first to eliminate sharp medial-axis creases on corners (B, S, E)
    d_smooth = cv2.GaussianBlur(d_norm, (15, 15), 4.0)
    # Spherical/inflated profile makes tube edges curve steeply like real 3D chrome/balloons
    height = np.sqrt(np.clip(1.0 - (1.0 - np.clip(d_smooth, 0.0, 1.0)) ** 2, 0.0, 1.0))
    # Smooth gently to keep highlights glossy & continuous
    ksize = max(7, int(round(max_d * 0.55)) | 1)
    ksize = min(23, ksize)
    height_smooth = cv2.GaussianBlur(height, (ksize, ksize), max(1.8, ksize * 0.28))

    gx = cv2.Sobel(height_smooth, cv2.CV_32F, 1, 0, ksize=5)
    gy = cv2.Sobel(height_smooth, cv2.CV_32F, 0, 1, ksize=5)
    # Scale z component to match apparent curvature steepness
    gz = np.full_like(gx, float(np.percentile(np.hypot(gx[fg], gy[fg]), 68)) * 0.55 + 1e-4)
    mag = np.sqrt(gx * gx + gy * gy + gz * gz) + 1e-6
    nx = -gx / mag
    ny = -gy / mag
    return height_smooth, nx, ny, fg


def _fill_sparse_grid(accum: np.ndarray, weights: np.ndarray, sigma: float = 2.0) -> np.ndarray:
    """Normalized Gaussian convolution to smoothly fill sparse MatCap normal bins."""
    w_blur = cv2.GaussianBlur(weights, (0, 0), sigmaX=sigma, sigmaY=sigma)
    out = np.zeros_like(accum)
    valid = w_blur > 1e-4
    for c in range(accum.shape[2]):
        c_blur = cv2.GaussianBlur(accum[:, :, c], (0, 0), sigmaX=sigma, sigmaY=sigma)
        out[:, :, c] = np.where(valid, c_blur / np.maximum(w_blur, 1e-4), 0.0)
    return out


def extract_material_profile(ref_paths: list[str | Path]) -> dict[str, Any]:
    """Extract exact vertical LAB gradient, 2D normal-mapped MatCap reflections, and texture patches."""
    patches, mean_rgb = _extract_object_patches(ref_paths)

    grad_bins = 128
    grad_samples: list[list[np.ndarray]] = [[] for _ in range(grad_bins)]

    mc_size = 65
    mc_accum = np.zeros((mc_size, mc_size, 3), dtype=np.float32)
    mc_weights = np.zeros((mc_size, mc_size), dtype=np.float32)

    rad_bins = 48
    rad_accum = np.zeros((rad_bins, 3), dtype=np.float32)
    rad_weights = np.zeros((rad_bins,), dtype=np.float32)

    all_specular_strength: list[float] = []
    all_highfreq: list[float] = []
    all_stroke_ratios: list[float] = []

    ref_lab_list: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []

    for ref_p in ref_paths:
        p = Path(ref_p)
        if not p.exists():
            continue
        rgba = np.array(load_rgba(p).resize((512, 512), Image.Resampling.LANCZOS), dtype=np.uint8)
        alpha = rgba[:, :, 3]
        fg_raw = alpha > 170
        if np.count_nonzero(fg_raw) < 120:
            continue

        # Tight bounding box so vertical gradient spans 0.0 (top) -> 1.0 (bottom) of the letter itself
        ys, xs = np.where(fg_raw)
        y0, y1 = int(ys.min()), int(ys.max())
        x0, x1 = int(xs.min()), int(xs.max())
        bh = max(1, y1 - y0)
        bw = max(1, x1 - x0)

        crop_rgb = rgba[y0 : y1 + 1, x0 : x1 + 1, :3]
        crop_mask = (alpha[y0 : y1 + 1, x0 : x1 + 1] > 170).astype(np.uint8) * 255
        crop_lab = cv2.cvtColor(crop_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)

        h_field, nx, ny, fg = _compute_tubular_height_and_normals(crop_mask)
        if not np.any(fg):
            continue

        # Distance transform gives stroke thickness ratio
        dt = cv2.distanceTransform((crop_mask > 100).astype(np.uint8), cv2.DIST_L2, 3)
        all_stroke_ratios.append(min(0.45, (float(np.percentile(dt[fg], 88)) * 2.0) / max(bw, bh)))

        # Collect row colors to compute exact robust median vertical gradient
        ch, cw = crop_lab.shape[:2]
        for row in range(ch):
            row_fg = fg[row]
            if np.count_nonzero(row_fg) < 4:
                continue
            b = int(min(grad_bins - 1, max(0, round((row / max(1, ch - 1)) * (grad_bins - 1)))))
            grad_samples[b].append(crop_lab[row, row_fg])

        # Track glossiness: require true metallic/glass contrast (bright highlights + darker mid/rims)
        # so matte white flowers/daisies don't falsely look like specular chrome!
        L_vals = crop_lab[:, :, 0][fg]
        spec_ratio = float(np.mean(L_vals > 235))
        dark_rim_ratio = float(np.mean(L_vals < 115))
        l_std = float(np.std(L_vals))
        all_specular_strength.append(
            min(1.0, spec_ratio * (1.0 if dark_rim_ratio > 0.03 else 0.15) + (dark_rim_ratio * 0.45 if l_std > 32 else 0.0))
        )

        gray = cv2.cvtColor(crop_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
        hp = gray - cv2.GaussianBlur(gray, (5, 5), 1.2)
        all_highfreq.append(float(np.std(hp[fg])))

        ref_lab_list.append((crop_lab, h_field, nx, ny, fg))

    # Build smooth robust median vertical gradient in LAB space
    gradient_lab = np.zeros((grad_bins, 3), dtype=np.float32)
    valid_idx = []
    for b in range(grad_bins):
        if grad_samples[b]:
            pts = np.concatenate(grad_samples[b], axis=0)
            gradient_lab[b] = np.median(pts, axis=0)
            valid_idx.append(b)

    if not valid_idx:
        mean_lab = cv2.cvtColor(np.uint8([[mean_rgb]]), cv2.COLOR_RGB2LAB)[0, 0].astype(np.float32)
        gradient_lab[:] = mean_lab
    else:
        vi = np.array(valid_idx, dtype=np.float32)
        all_i = np.arange(grad_bins, dtype=np.float32)
        for c in range(3):
            gradient_lab[:, c] = np.interp(all_i, vi, gradient_lab[valid_idx, c])
        # Stronger vertical smoothing prevents A's horizontal crossbar from printing a stripe across B/O/S!
        gradient_lab = cv2.GaussianBlur(gradient_lab[:, None, :], (1, 25), 6.0)[:, 0, :]

    # Measure top-to-bottom color gradient strength
    top_col = np.median(gradient_lab[: grad_bins // 4], axis=0)
    bot_col = np.median(gradient_lab[-grad_bins // 4 :], axis=0)
    gradient_strength = float(np.linalg.norm(top_col - bot_col))

    # Second pass: extract exact illumination/highlight/reflection MatCap deltas relative to vertical gradient
    for crop_lab, h_field, nx, ny, fg in ref_lab_list:
        ch = crop_lab.shape[0]
        row_t = np.linspace(0.0, grad_bins - 1, ch, dtype=np.float32)
        row_idx = np.clip(np.round(row_t).astype(np.int32), 0, grad_bins - 1)
        base_lab = gradient_lab[row_idx][:, None, :]  # (ch, 1, 3)

        delta_lab = crop_lab - base_lab
        # Clip extreme watermark speckles gently while keeping real chrome highlights/dark creases
        delta_lab[:, :, 0] = np.clip(delta_lab[:, :, 0], -155.0, 145.0)
        delta_lab[:, :, 1] = np.clip(delta_lab[:, :, 1], -48.0, 48.0)
        delta_lab[:, :, 2] = np.clip(delta_lab[:, :, 2], -48.0, 48.0)

        # Bin into 2D MatCap by surface normal (nx, ny)
        bx = np.clip(np.round((nx[fg] * 0.5 + 0.5) * (mc_size - 1)).astype(np.int32), 0, mc_size - 1)
        by = np.clip(np.round((ny[fg] * 0.5 + 0.5) * (mc_size - 1)).astype(np.int32), 0, mc_size - 1)
        d_fg = delta_lab[fg]

        for c in range(3):
            np.add.at(mc_accum[:, :, c], (by, bx), d_fg[:, c])
        np.add.at(mc_weights, (by, bx), 1.0)

        # Also bin by normalized tube height (Fresnel rim -> bright band -> inner core)
        rb = np.clip(np.round(h_field[fg] * (rad_bins - 1)).astype(np.int32), 0, rad_bins - 1)
        for c in range(3):
            np.add.at(rad_accum[:, c], rb, d_fg[:, c])
        np.add.at(rad_weights, rb, 1.0)

    # Multi-scale MatCap fill: crisp tight map for dense normals + wide smooth map for gaps
    mc_sharp = _fill_sparse_grid(mc_accum, mc_weights, sigma=1.15)
    mc_broad = _fill_sparse_grid(mc_accum, mc_weights, sigma=4.2)
    density = cv2.GaussianBlur(mc_weights, (0, 0), sigmaX=1.2, sigmaY=1.2)
    blend = np.clip(density / 8.0, 0.0, 1.0)[:, :, None]
    matcap_delta = mc_sharp * blend + mc_broad * (1.0 - blend)

    # Fill 1D radial fallback
    radial_delta = np.zeros_like(rad_accum)
    r_valid = np.where(rad_weights > 0)[0]
    if len(r_valid) > 0:
        ri = np.arange(rad_bins, dtype=np.float32)
        for c in range(3):
            vals = rad_accum[r_valid, c] / np.maximum(rad_weights[r_valid], 1.0)
            radial_delta[:, c] = np.interp(ri, r_valid.astype(np.float32), vals)
        radial_delta = cv2.GaussianBlur(radial_delta[:, None, :], (1, 5), 1.2)[:, 0, :]

    spec_score = float(np.mean(all_specular_strength)) if all_specular_strength else 0.0
    hf_score = float(np.mean(all_highfreq)) if all_highfreq else 20.0
    stroke_ratio = float(np.mean(all_stroke_ratios)) if all_stroke_ratios else 0.21

    # Detect glossy/gradient/3D materials automatically (chrome, balloons, glass, metallic, neon, smooth clay)
    use_matcap_auto = (gradient_strength >= 18.0) or (spec_score >= 0.10 and hf_score < 13.5)

    return {
        "patches": patches,
        "mean_rgb": mean_rgb,
        "gradient_lab": gradient_lab,
        "matcap_delta": matcap_delta,
        "radial_delta": radial_delta,
        "gradient_strength": round(gradient_strength, 2),
        "specular_score": round(spec_score, 3),
        "highfreq_score": round(hf_score, 2),
        "stroke_ratio": round(stroke_ratio, 3),
        "recommended_transfer": "matcap" if use_matcap_auto else "patch",
    }


def _synthesize_matcap_surface(
    mask: np.ndarray,
    profile: dict[str, Any],
    bevel_strength: float = 0.72,
    texture_scale: float = 1.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Render target letter mask using the reference letter's EXACT vertical gradient & MatCap highlights."""
    h, w = mask.shape
    ys, xs = np.where(mask > 100)
    if len(xs) == 0:
        return np.zeros((h, w, 3), dtype=np.uint8), mask

    # Smoothly round/puff the letter silhouette so corners curve like real 3D objects/balloons
    puff = max(3, min(11, int(round(4 + bevel_strength * 5))))
    if puff % 2 == 0:
        puff += 1
    blurred = cv2.GaussianBlur(mask, (puff * 2 + 1, puff * 2 + 1), puff * 0.75)
    smooth_mask = (blurred >= 118).astype(np.uint8) * 255

    height, nx, ny, fg = _compute_tubular_height_and_normals(smooth_mask)
    ys, xs = np.where(fg)
    y0, y1 = int(ys.min()), int(ys.max())
    bh = max(1.0, float(y1 - y0))

    gradient_lab = profile["gradient_lab"]
    matcap_delta = profile["matcap_delta"]
    radial_delta = profile["radial_delta"]
    g_len = gradient_lab.shape[0]
    mc_size = matcap_delta.shape[0]
    r_len = radial_delta.shape[0]

    # Map every target row y strictly to the reference's top-to-bottom gradient (purple top -> pink mid -> coral bottom!)
    row_t = np.clip((np.arange(h, dtype=np.float32) - y0) / bh, 0.0, 1.0) * (g_len - 1)
    row_lo = np.floor(row_t).astype(np.int32)
    row_hi = np.minimum(g_len - 1, row_lo + 1)
    row_frac = (row_t - row_lo)[:, None]
    base_rows = gradient_lab[row_lo] * (1.0 - row_frac) + gradient_lab[row_hi] * row_frac  # (h, 3)
    out_lab = np.broadcast_to(base_rows[:, None, :], (h, w, 3)).copy()

    # Sample the EXACT 2D MatCap reflection map using target surface normals (nx, ny)
    # Slightly stretch normal sampling with texture_scale for tighter/broader chrome bands
    norm_gain = float(max(0.75, min(1.35, 0.92 + (texture_scale - 1.0) * 0.35)))
    map_x = np.clip((nx * norm_gain * 0.5 + 0.5) * (mc_size - 1), 0.0, mc_size - 1.001).astype(np.float32)
    map_y = np.clip((ny * norm_gain * 0.5 + 0.5) * (mc_size - 1), 0.0, mc_size - 1.001).astype(np.float32)
    mc_sampled = cv2.remap(matcap_delta, map_x, map_y, interpolation=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

    # Sample 1D radial Fresnel tube curve (bright center ridge + crisp dark reflection rim)
    h_idx = np.clip(height * (r_len - 1), 0.0, r_len - 1.001)
    h_lo = np.floor(h_idx).astype(np.int32)
    h_hi = np.minimum(r_len - 1, h_lo + 1)
    h_frac = (h_idx - h_lo)[:, :, None]
    rad_sampled = radial_delta[h_lo] * (1.0 - h_frac) + radial_delta[h_hi] * h_frac

    # Combine exact directional MatCap + radial Fresnel rim profile scaled by user's Bevel/Gloss slider
    highlight_gain = 0.65 + bevel_strength * 0.85
    combined_delta = (mc_sampled * 0.72 + rad_sampled * 0.34) * highlight_gain
    out_lab[fg] += combined_delta[fg]

    # Add subtle crisp key-light specular glint matching top-left chrome sheen
    lx, ly, lz = -0.45, -0.58, 0.68
    nz = np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.0, 1.0))
    ndotl = np.clip(nx * lx + ny * ly + nz * lz, 0.0, 1.0)
    spec_power = 28.0
    glint = (ndotl ** spec_power) * float(profile.get("specular_score", 0.1)) * bevel_strength * 145.0
    glint = np.clip(glint, 0.0, 52.0)
    out_lab[:, :, 0] += glint

    out_lab[:, :, 0] = np.clip(out_lab[:, :, 0], 0.0, 255.0)
    out_lab[:, :, 1] = np.clip(out_lab[:, :, 1], 0.0, 255.0)
    out_lab[:, :, 2] = np.clip(out_lab[:, :, 2], 0.0, 255.0)

    rgb = cv2.cvtColor(out_lab.astype(np.uint8), cv2.COLOR_LAB2RGB)
    return rgb, smooth_mask


def generate_local_character(
    char: str,
    ref_paths: list[str | Path],
    out_image_path: str | Path,
    out_mask_path: str | Path,
    out_svg_path: str | Path,
    style: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    variation_seed: int | None = None,
    cached_patches: dict[str, Any] | tuple[list[np.ndarray], np.ndarray] | None = None,
) -> dict[str, Any]:
    """Generate a single object-textured character locally without any external API.

    Automatically chooses between:
    - Exact Gradient + 3D MatCap Highlight Transfer (glossy/metallic/balloon/glass/gradient samples)
    - Crisp Alpha-Over Object Patch Layering (floral/leaf/wood/pebble/textured samples)
    """
    style = style or {}
    settings = settings or {}
    metrics = style.get("metrics") or {}

    base_seed = int(hashlib.md5(char.encode("utf-8")).hexdigest()[:8], 16)
    seed = base_seed if variation_seed is None else (base_seed ^ variation_seed)

    # Load or reuse precomputed material profile
    if isinstance(cached_patches, dict):
        profile = cached_patches
    elif isinstance(cached_patches, tuple):
        profile = extract_material_profile(ref_paths)
    else:
        profile = extract_material_profile(ref_paths)

    requested_mode = str(settings.get("transfer_mode", "auto")).lower()
    if requested_mode == "matcap":
        use_matcap = True
    elif requested_mode == "patch":
        use_matcap = False
    else:
        use_matcap = profile["recommended_transfer"] == "matcap"

    # Blend user slider with measured sample organic roughness (keep glossy MatCap letters super clean!)
    ref_rough = float(metrics.get("organic_irregularity", 0.42))
    user_rough = float(settings.get("organic_roughness", 0.45))
    roughness = max(0.0, min(1.0, (0.25 * ref_rough + 0.15 * user_rough) if use_matcap else (0.45 * ref_rough + 0.55 * user_rough)))

    ref_weight = float(metrics.get("stroke_weight", profile.get("stroke_ratio", 0.21)))
    stroke_scale = max(0.85, min(1.30, 0.90 + ref_weight * 0.85))
    texture_scale = float(settings.get("texture_scale", 1.0))
    bevel_strength = float(settings.get("bevel_strength", 0.55))
    shadow_strength = float(settings.get("shadow_strength", 0.45))
    threshold = int(settings.get("vector_threshold", 128))
    smoothing = float(settings.get("vector_smoothing", 2.0))

    canvas_size = 512
    mask = _render_char_mask(
        char=char,
        size=canvas_size,
        organic_roughness=roughness,
        stroke_scale=stroke_scale,
        seed=seed,
    )

    if use_matcap:
        surface, final_mask = _synthesize_matcap_surface(
            mask=mask,
            profile=profile,
            bevel_strength=bevel_strength,
            texture_scale=texture_scale,
        )
        # MatCap already embeds the reference letter's exact highlights/reflections — only add drop shadow!
        final_img = _apply_3d_relief_and_shadow(
            surface_rgb=surface,
            mask=final_mask,
            bevel_strength=0.0,
            shadow_strength=shadow_strength,
        )
        mask = final_mask
        src_tag = "matcap"
    else:
        surface = _synthesize_texture_surface(
            mask=mask,
            patches=profile["patches"],
            mean_rgb=profile["mean_rgb"],
            texture_scale=texture_scale,
            seed=seed + 17,
        )
        final_img = _apply_3d_relief_and_shadow(
            surface_rgb=surface,
            mask=mask,
            bevel_strength=bevel_strength,
            shadow_strength=shadow_strength,
        )
        src_tag = "local"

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
        "source": src_tag,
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
    model: str = "gemini-2.5-flash-image",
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
            err_msg = resp.text[:260]
            try:
                err_json = resp.json()
                err_msg = err_json.get("error", {}).get("message") or err_msg
            except Exception:
                pass
            if resp.status_code == 429:
                raise RuntimeError(f"Gemini quota/rate limit reached (429): {err_msg}")
            if resp.status_code == 404:
                raise RuntimeError(
                    f"Model '{model}' is not available (404). Open AI Settings and try 'gemini-2.5-flash-image' or 'gemini-3.1-flash-lite-image'."
                )
            raise RuntimeError(f"Gemini API error ({resp.status_code}): {err_msg}")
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


def _hex_to_color_name(hex_code: str) -> str:
    """Convert a hex color into a simple descriptive color word that image models understand reliably."""
    h = (hex_code or "").lstrip("#")
    if len(h) != 6:
        return ""
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return ""
    hsv = cv2.cvtColor(np.uint8([[[r, g, b]]]), cv2.COLOR_RGB2HSV)[0, 0]
    hue, sat, val = int(hsv[0]), int(hsv[1]), int(hsv[2])
    if val < 42:
        return "black"
    if sat < 35:
        return "white" if val > 210 else "silver" if val > 140 else "dark gray"
    if hue < 10 or hue >= 170:
        return "crimson red" if val < 150 else "red"
    if hue < 22:
        return "orange" if val > 165 else "brown"
    if hue < 36:
        return "gold" if sat > 120 else "cream"
    if hue < 82:
        return "green" if val > 130 else "dark green"
    if hue < 102:
        return "cyan"
    if hue < 130:
        return "blue"
    if hue < 152:
        return "purple"
    return "pink"


def _build_text_to_image_prompt(char: str, style: dict[str, Any] | None = None) -> str:
    """Build a crisp letter-first prompt with readable color names (no confusing hex codes)."""
    style = style or {}
    material = (style.get("material_label") or "sculptural physical objects").split("/")[0].strip().lower()
    palette = style.get("palette") or []
    color_words: list[str] = []
    for p in palette[:4]:
        name = _hex_to_color_name(p.get("hex", ""))
        if name and name not in color_words:
            color_words.append(name)
    color_phrase = f" in {' and '.join(color_words[:2])}" if color_words else ""

    if char in UPPERCASE:
        target = f'uppercase capital letter "{char}"'
    elif char in LOWERCASE:
        target = f'lowercase letter "{char}"'
    elif char in NUMBERS:
        target = f'number digit "{char}"'
    else:
        target = f'symbol "{char}"'

    return (
        f'Bold 3D {target} made entirely of {material}{color_phrase}, '
        f"single centered character, straight front view, plain flat solid white background, "
        f"clean studio lighting, sharp edges, no watermark, no extra text"
    )


def _finalize_external_image(
    img_bytes: bytes,
    char: str,
    source_tag: str,
    out_image_path: str | Path,
    out_mask_path: str | Path,
    out_svg_path: str | Path,
    settings: dict[str, Any] | None = None,
    trim_bottom_ratio: float = 0.0,
) -> dict[str, Any]:
    """Remove flat white background, crop/normalize, vectorize SVG, and save glyph assets."""
    settings = settings or {}
    raw = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
    if trim_bottom_ratio > 0.0:
        w, h = raw.size
        raw = raw.crop((0, 0, w, max(64, int(h * (1.0 - trim_bottom_ratio)))))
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
        "source": source_tag,
        "image_path": str(out_image_path),
        "mask_path": str(out_mask_path),
        "svg_path": str(out_svg_path),
    }


def _build_material_texture_prompt(style: dict[str, Any] | None = None) -> str:
    """Build a prompt for a dense, repeatable overhead material texture (which free diffusion models excel at)."""
    style = style or {}
    material = (style.get("material_label") or "sculptural physical objects").split("/")[0].strip().lower()
    palette = style.get("palette") or []
    color_words: list[str] = []
    for p in palette[:4]:
        name = _hex_to_color_name(p.get("hex", ""))
        if name and name not in color_words:
            color_words.append(name)
    color_phrase = f" in {' and '.join(color_words[:2])}" if color_words else ""
    return (
        f"Overhead flat-lay wallpaper texture of many tightly packed overlapping {material}{color_phrase}, "
        f"dense seamless pattern filling every corner edge to edge, macro studio lighting, photorealistic, "
        f"no frame, no text, no single isolated object"
    )


def fetch_pollinations_material_texture(
    style: dict[str, Any] | None = None,
    model: str = "flux",
    api_key: str = "",
    seed: int = 42,
    out_path: str | Path | None = None,
) -> Path:
    """Generate a single AI material texture via Pollinations.ai to synthesize a crisp, readable alphabet."""
    prompt = _build_material_texture_prompt(style)
    encoded = quote(prompt, safe="")
    clean_model = (model or "flux").strip()

    if api_key and api_key.strip():
        url = (
            f"https://gen.pollinations.ai/image/{encoded}"
            f"?model={quote(clean_model)}&width=512&height=512&seed={int(seed)}&nologo=true"
        )
        headers = {"Authorization": f"Bearer {api_key.strip()}"}
    else:
        url = (
            f"https://image.pollinations.ai/prompt/{encoded}"
            f"?model={quote(clean_model)}&width=512&height=512&seed={int(seed)}&nologo=true&enhance=false"
        )
        headers = {"User-Agent": "Object2Font/1.0"}

    with httpx.Client(timeout=90.0, follow_redirects=True) as client:
        resp = client.get(url, headers=headers)
        if resp.status_code == 429:
            raise RuntimeError("Pollinations.ai public rate limit hit (429). Wait a moment or use Local Engine.")
        if resp.status_code >= 400:
            raise RuntimeError(f"Pollinations.ai error ({resp.status_code}): {resp.text[:220]}")
        ctype = (resp.headers.get("content-type") or "").lower()
        if "image" not in ctype or len(resp.content) < 512:
            raise RuntimeError("Pollinations.ai did not return an image. Please retry in a few seconds.")

    raw = Image.open(io.BytesIO(resp.content)).convert("RGBA")
    if not (api_key and api_key.strip()):
        # Trim the bottom watermark strip from anonymous Pollinations responses
        w, h = raw.size
        raw = raw.crop((0, 0, w, max(64, int(h * 0.88))))
    target = Path(out_path) if out_path else Path("pollinations_texture.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    raw.save(str(target), format="PNG")
    return target


def generate_pollinations_character(
    char: str,
    out_image_path: str | Path,
    out_mask_path: str | Path,
    out_svg_path: str | Path,
    style: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    model: str = "flux",
    api_key: str = "",
    seed: int = 42,
    cached_texture_path: str | Path | None = None,
    cached_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a guaranteed-readable object letter using an AI-generated Pollinations material texture.

    Avoids text-to-image hallucinations on single glyphs by generating a rich flat-lay material
    texture via Pollinations.ai and shaping every character with exact crisp typography masks,
    organic edge displacement, 3D relief, and studio drop shadows.
    """
    settings = settings or {}
    if cached_profile is not None:
        profile = cached_profile
    else:
        tex_path = Path(cached_texture_path) if cached_texture_path else Path(out_image_path).with_name("_pol_material.png")
        if not tex_path.exists() or cached_texture_path is None:
            fetch_pollinations_material_texture(
                style=style,
                model=model,
                api_key=api_key,
                seed=seed,
                out_path=tex_path,
            )
        profile = extract_material_profile([tex_path])

    local_settings = dict(settings)
    # Apply AI material texture cleanly via patch synthesis (or matcap if user forced it)
    if str(local_settings.get("transfer_mode", "auto")).lower() == "auto":
        local_settings["transfer_mode"] = "patch"

    res = generate_local_character(
        char=char,
        ref_paths=[],
        out_image_path=out_image_path,
        out_mask_path=out_mask_path,
        out_svg_path=out_svg_path,
        style=style,
        settings=local_settings,
        variation_seed=seed,
        cached_patches=profile,
    )
    res["source"] = "pollinations"
    return res


def generate_huggingface_character(
    char: str,
    out_image_path: str | Path,
    out_mask_path: str | Path,
    out_svg_path: str | Path,
    api_key: str,
    model: str = "black-forest-labs/FLUX.1-schnell",
    style: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Generate a single object-letter image via Hugging Face Router Inference API (free token)."""
    if not api_key or not api_key.strip():
        raise ValueError("Hugging Face token is not configured. Open AI Settings to add your free hf_... token.")

    prompt = _build_text_to_image_prompt(char, style)
    clean_model = (model or "black-forest-labs/FLUX.1-schnell").strip()
    url = f"https://router.huggingface.co/hf-inference/models/{clean_model}"
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "inputs": prompt,
        "parameters": {"width": 512, "height": 512},
    }
    if seed is not None:
        payload["parameters"]["seed"] = int(seed)

    with httpx.Client(timeout=110.0) as client:
        resp = client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400:
            err_msg = resp.text[:240]
            try:
                err_json = resp.json()
                err_msg = err_json.get("error") or err_msg
            except Exception:
                pass
            if resp.status_code == 401:
                raise RuntimeError("Hugging Face token is invalid or missing Inference permission (401).")
            if resp.status_code == 403:
                raise RuntimeError(f"Hugging Face access denied (403). Accept the model license or check token scope: {err_msg}")
            if resp.status_code == 429:
                raise RuntimeError(f"Hugging Face rate limit / monthly credits reached (429): {err_msg}")
            if resp.status_code == 503:
                raise RuntimeError(f"Model '{clean_model}' is still loading (503). Retry in 20 seconds.")
            raise RuntimeError(f"Hugging Face error ({resp.status_code}): {err_msg}")

        ctype = (resp.headers.get("content-type") or "").lower()
        if "image" not in ctype or len(resp.content) < 512:
            raise RuntimeError(f"Hugging Face did not return image bytes ({ctype}).")

    return _finalize_external_image(
        resp.content,
        char=char,
        source_tag="huggingface",
        out_image_path=out_image_path,
        out_mask_path=out_mask_path,
        out_svg_path=out_svg_path,
        settings=settings,
    )


def extract_shared_patches(ref_paths: list[str | Path]) -> dict[str, Any]:
    """Convenience wrapper to precompute the full gradient + MatCap + patch profile once per batch."""
    return extract_material_profile(ref_paths)
