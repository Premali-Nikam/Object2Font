"""Image processing, background removal, masking, and SVG vectorization."""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

# Optional neural background removal if the user installs `rembg`
try:
    import rembg  # type: ignore

    HAS_REMBG = True
except Exception:
    HAS_REMBG = False

HAS_POTRACE = shutil.which("potrace") is not None


def load_rgba(path: str | Path) -> Image.Image:
    with Image.open(path) as img:
        return ImageOps.exif_transpose(img).convert("RGBA")


def save_png(img: Image.Image, path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out), format="PNG")
    return out


def remove_background(
    img: Image.Image,
    tolerance: int = 38,
    use_rembg: bool = False,
) -> Image.Image:
    """Remove solid/studio backgrounds from an object letter photo.

    Uses `rembg` if requested and installed; otherwise runs a fast, clean
    corner-sampled LAB color distance + edge-connected floodfill + alpha feathering
    algorithm that preserves inner holes (like inside A, O, B, P, 8).
    """
    rgba = img.convert("RGBA")

    if use_rembg and HAS_REMBG:
        try:
            return rembg.remove(rgba).convert("RGBA")
        except Exception:
            pass

    arr = np.array(rgba, dtype=np.uint8)
    alpha_in = arr[:, :, 3]

    # If the image already carries meaningful transparency, just clean tiny specks
    transparent_ratio = float(np.mean(alpha_in < 20))
    if transparent_ratio > 0.12:
        cleaned = alpha_in.copy()
        cleaned[cleaned < 12] = 0
        arr[:, :, 3] = cleaned
        return Image.fromarray(arr, mode="RGBA")

    rgb = arr[:, :, :3]
    h, w = rgb.shape[:2]

    # Convert to perceptual LAB color space
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)

    # Sample border strip pixels to estimate background colors robustly
    border = max(3, min(14, min(h, w) // 24))
    border_pixels = np.concatenate(
        [
            lab[:border, :, :].reshape(-1, 3),
            lab[-border:, :, :].reshape(-1, 3),
            lab[:, :border, :].reshape(-1, 3),
            lab[:, -border:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_median = np.median(border_pixels, axis=0)

    # Distance of every pixel from estimated border background color
    dist = np.linalg.norm(lab - bg_median, axis=2)

    # Adaptive tolerance threshold in LAB space
    tol = float(max(8, min(95, tolerance)))
    bg_candidate = (dist <= tol).astype(np.uint8)

    # Flood-fill connected background regions starting from all 4 borders
    flood = np.zeros((h, w), dtype=np.uint8)
    num_labels, labels = cv2.connectedComponents(bg_candidate, connectivity=8)

    border_labels = set()
    border_labels.update(np.unique(labels[0, :]).tolist())
    border_labels.update(np.unique(labels[-1, :]).tolist())
    border_labels.update(np.unique(labels[:, 0]).tolist())
    border_labels.update(np.unique(labels[:, -1]).tolist())
    border_labels.discard(0)

    for lbl in border_labels:
        flood[labels == lbl] = 255

    # Also remove very clean interior holes that strongly match background color
    # (e.g., the triangular counter inside letter A or circle inside O)
    strong_hole_tol = tol * 0.72
    strong_hole = (dist <= strong_hole_tol).astype(np.uint8)
    h_num, h_labels, h_stats, _ = cv2.connectedComponentsWithStats(strong_hole, connectivity=4)
    min_hole_area = max(30, int(h * w * 0.0025))
    for lbl in range(1, h_num):
        if h_stats[lbl, cv2.CC_STAT_AREA] >= min_hole_area:
            flood[h_labels == lbl] = 255

    fg_mask = 255 - flood

    # Remove tiny isolated foreground speckles
    f_num, f_labels, f_stats, _ = cv2.connectedComponentsWithStats(fg_mask, connectivity=8)
    min_fg_area = max(25, int(h * w * 0.0008))
    clean_fg = np.zeros_like(fg_mask)
    for lbl in range(1, f_num):
        if f_stats[lbl, cv2.CC_STAT_AREA] >= min_fg_area:
            clean_fg[f_labels == lbl] = 255

    # Fallback if tolerance ate almost everything
    if np.count_nonzero(clean_fg) < h * w * 0.02:
        return rgba

    # Soft feathering along boundary so object edges look crisp, not jagged
    edge_soft = cv2.GaussianBlur(clean_fg, (3, 3), 0.7)
    arr[:, :, 3] = np.minimum(alpha_in, edge_soft)
    return Image.fromarray(arr, mode="RGBA")


def crop_and_normalize(
    img: Image.Image,
    canvas_size: int = 512,
    padding_ratio: float = 0.09,
    alpha_threshold: int = 18,
) -> Image.Image:
    """Tightly crop to non-transparent content and center on a square RGBA canvas."""
    rgba = img.convert("RGBA")
    arr = np.array(rgba)
    alpha = arr[:, :, 3]
    ys, xs = np.where(alpha > alpha_threshold)

    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    if len(xs) == 0 or len(ys) == 0:
        return canvas

    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    crop = rgba.crop((x0, y0, x1, y1))

    target = max(16, int(canvas_size * (1.0 - padding_ratio * 2.0)))
    cw, ch = crop.size
    scale = min(target / cw, target / ch)
    nw, nh = max(1, int(round(cw * scale))), max(1, int(round(ch * scale)))
    resized = crop.resize((nw, nh), Image.Resampling.LANCZOS)

    px = (canvas_size - nw) // 2
    py = (canvas_size - nh) // 2
    canvas.paste(resized, (px, py), resized)
    return canvas


def process_reference_image(
    src_path: str | Path,
    dst_path: str | Path,
    remove_bg: bool = True,
    bg_tolerance: int = 38,
    canvas_size: int = 640,
) -> Path:
    img = load_rgba(src_path)
    # Limit oversized uploads for fast processing
    max_dim = 1280
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    if remove_bg:
        img = remove_background(img, tolerance=bg_tolerance)
    norm = crop_and_normalize(img, canvas_size=canvas_size, padding_ratio=0.07)
    return save_png(norm, dst_path)


def apply_glyph_transform(
    img: Image.Image,
    transform: dict[str, Any],
    canvas_size: int = 512,
) -> Image.Image:
    """Apply editor transforms (scale, offset, rotation, brightness, contrast) on RGBA image."""
    rgba = img.convert("RGBA")
    if rgba.size != (canvas_size, canvas_size):
        rgba = rgba.resize((canvas_size, canvas_size), Image.Resampling.LANCZOS)

    brightness = float(transform.get("brightness", 1.0))
    contrast = float(transform.get("contrast", 1.0))
    if abs(brightness - 1.0) > 0.01 or abs(contrast - 1.0) > 0.01:
        r, g, b, a = rgba.split()
        rgb = Image.merge("RGB", (r, g, b))
        if abs(brightness - 1.0) > 0.01:
            rgb = ImageEnhance.Brightness(rgb).enhance(max(0.2, min(2.5, brightness)))
        if abs(contrast - 1.0) > 0.01:
            rgb = ImageEnhance.Contrast(rgb).enhance(max(0.2, min(2.5, contrast)))
        r, g, b = rgb.split()
        rgba = Image.merge("RGBA", (r, g, b, a))

    rotation = float(transform.get("rotation", 0.0))
    scale = max(0.25, min(2.2, float(transform.get("scale", 1.0))))
    offset_x = float(transform.get("offset_x", 0.0))  # fraction of canvas (-0.5..0.5)
    offset_y = float(transform.get("offset_y", 0.0))

    if abs(rotation) > 0.1:
        rgba = rgba.rotate(-rotation, resample=Image.Resampling.BICUBIC, expand=False)

    if abs(scale - 1.0) > 0.005:
        nw = max(4, int(round(canvas_size * scale)))
        nh = max(4, int(round(canvas_size * scale)))
        scaled = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
        tmp = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
        tmp.paste(scaled, ((canvas_size - nw) // 2, (canvas_size - nh) // 2), scaled)
        rgba = tmp

    if abs(offset_x) > 0.001 or abs(offset_y) > 0.001:
        dx = int(round(offset_x * canvas_size))
        dy = int(round(offset_y * canvas_size))
        tmp = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
        tmp.paste(rgba, (dx, dy), rgba)
        rgba = tmp

    return rgba


def build_binary_mask(
    rgba_img: Image.Image,
    threshold: int = 128,
    invert: bool = False,
    smoothing: float = 2.0,
) -> np.ndarray:
    """Create a clean binary glyph mask (255 = ink/object, 0 = background)."""
    arr = np.array(rgba_img.convert("RGBA"), dtype=np.uint8)
    alpha = arr[:, :, 3]
    transparent_ratio = float(np.mean(alpha < 40))

    if transparent_ratio > 0.08:
        # Use alpha silhouette combined lightly with contrast if user moves threshold
        gray = alpha.astype(np.float32)
        mask = (gray >= max(8, min(245, threshold))).astype(np.uint8) * 255
    else:
        # Opaque image: derive mask from luminance against white/light bg
        lum = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2GRAY)
        mask = (lum <= max(8, min(245, threshold))).astype(np.uint8) * 255

    if invert:
        mask = 255 - mask

    # Smooth edges before contour tracing
    k = int(round(max(0.0, min(6.0, smoothing))))
    if k >= 1:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=1)
        blur_k = 2 * k + 1
        blurred = cv2.GaussianBlur(mask, (blur_k, blur_k), 0)
        mask = (blurred >= 127).astype(np.uint8) * 255

    # Remove tiny dust components
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    h, w = mask.shape
    min_area = max(18, int(h * w * 0.00055))
    clean = np.zeros_like(mask)
    for lbl in range(1, num_labels):
        if stats[lbl, cv2.CC_STAT_AREA] >= min_area:
            clean[labels == lbl] = 255
    return clean


def mask_to_preview_image(mask: np.ndarray, ink_color: tuple[int, int, int] = (245, 245, 250)) -> Image.Image:
    """Render a transparent PNG preview of a binary mask."""
    h, w = mask.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[:, :, 0] = ink_color[0]
    rgba[:, :, 1] = ink_color[1]
    rgba[:, :, 2] = ink_color[2]
    rgba[:, :, 3] = mask
    return Image.fromarray(rgba, mode="RGBA")


def extract_contours(mask: np.ndarray, epsilon_factor: float = 0.0042) -> list[list[tuple[float, float]]]:
    """Extract normalized closed polygon contours from a binary mask using RETR_TREE hierarchy.

    Returns a list of contours with coordinates in image pixel space `(x, y)`.
    Uses even-odd compatible winding orientation (outer CCW, holes CW in Y-down space).
    """
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_NONE)
    if hierarchy is None or len(contours) == 0:
        return []

    hierarchy = hierarchy[0]
    h, w = mask.shape
    min_area = max(22.0, h * w * 0.00045)
    result: list[list[tuple[float, float]]] = []

    for idx, cnt in enumerate(contours):
        area = cv2.contourArea(cnt)
        if area < min_area:
            continue

        # Compute nesting depth to know whether this is an outer ring or a hole
        depth = 0
        parent = hierarchy[idx][3]
        while parent != -1:
            depth += 1
            parent = hierarchy[parent][3]

        peri = cv2.arcLength(cnt, True)
        eps = max(0.85, epsilon_factor * peri)
        approx = cv2.approxPolyDP(cnt, eps, True)
        if len(approx) < 3:
            continue

        pts = [(float(p[0][0]), float(p[0][1])) for p in approx]

        # Ensure proper signed area orientation (shoelace formula in Y-down coords)
        signed_area = 0.0
        n = len(pts)
        for i in range(n):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % n]
            signed_area += x1 * y2 - x2 * y1
        signed_area *= 0.5

        is_hole = depth % 2 == 1
        # Outer contours positive signed area, holes negative
        if (not is_hole and signed_area < 0) or (is_hole and signed_area > 0):
            pts.reverse()

        result.append(pts)

    return result


def _pts_to_smooth_svg_path(pts: list[tuple[float, float]]) -> str:
    """Convert closed polygon points to smooth closed quadratic Bezier SVG path."""
    n = len(pts)
    if n < 3:
        return ""
    if n == 3:
        return (
            f"M {pts[0][0]:.2f} {pts[0][1]:.2f} "
            f"L {pts[1][0]:.2f} {pts[1][1]:.2f} "
            f"L {pts[2][0]:.2f} {pts[2][1]:.2f} Z"
        )
    mid0 = ((pts[-1][0] + pts[0][0]) * 0.5, (pts[-1][1] + pts[0][1]) * 0.5)
    parts = [f"M {mid0[0]:.2f} {mid0[1]:.2f}"]
    for i in range(n):
        p = pts[i]
        p_next = pts[(i + 1) % n]
        mid = ((p[0] + p_next[0]) * 0.5, (p[1] + p_next[1]) * 0.5)
        parts.append(f"Q {p[0]:.2f} {p[1]:.2f} {mid[0]:.2f} {mid[1]:.2f}")
    parts.append("Z")
    return " ".join(parts)


def mask_to_svg(
    mask: np.ndarray,
    fill_color: str = "#111116",
    epsilon_factor: float = 0.0040,
    use_potrace: bool = True,
) -> str:
    """Convert a binary glyph mask into a crisp standalone SVG document."""
    h, w = mask.shape

    if use_potrace and HAS_POTRACE:
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                pbm = Path(tmpdir) / "glyph.pbm"
                out_svg = Path(tmpdir) / "glyph.svg"
                # Potrace treats black pixels as foreground
                Image.fromarray(255 - mask, mode="L").convert("1").save(str(pbm))
                subprocess.run(
                    ["potrace", str(pbm), "-s", "-o", str(out_svg), "--turdsize", "6"],
                    check=True,
                    capture_output=True,
                    timeout=15,
                )
                svg_text = out_svg.read_text(encoding="utf-8")
                return svg_text
        except Exception:
            pass

    contours = extract_contours(mask, epsilon_factor=epsilon_factor)
    path_d = " ".join(_pts_to_smooth_svg_path(c) for c in contours)
    if not path_d:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'width="{w}" height="{h}"></svg>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="{w}" height="{h}">'
        f'<path d="{path_d}" fill="{fill_color}" fill-rule="evenodd" />'
        f"</svg>"
    )


def regenerate_glyph_artifacts(
    image_path: str | Path,
    mask_path: str | Path,
    svg_path: str | Path,
    transform: dict[str, Any],
    source_image_path: str | Path | None = None,
    canvas_size: int = 512,
) -> dict[str, Any]:
    """Rebuild mask and SVG (and optionally transformed image) from a glyph image."""
    src = Path(source_image_path) if source_image_path else Path(image_path)
    rgba = load_rgba(src)
    transformed = apply_glyph_transform(rgba, transform, canvas_size=canvas_size)
    if source_image_path is not None:
        save_png(transformed, image_path)

    threshold = int(transform.get("threshold", 128))
    invert = bool(transform.get("invert", False))
    smoothing = float(transform.get("smoothing", 2.0))
    mask = build_binary_mask(transformed, threshold=threshold, invert=invert, smoothing=smoothing)

    save_png(Image.fromarray(mask, mode="L"), mask_path)
    svg_str = mask_to_svg(mask, fill_color="#111118")
    Path(svg_path).parent.mkdir(parents=True, exist_ok=True)
    Path(svg_path).write_text(svg_str, encoding="utf-8")

    fg_ratio = float(np.mean(mask > 127))
    return {
        "ink_coverage": round(fg_ratio, 4),
        "has_contours": fg_ratio > 0.005,
        "svg_bytes": len(svg_str.encode("utf-8")),
    }
