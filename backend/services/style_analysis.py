"""Visual style analysis for uploaded object-letter samples."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image


def _rgb_to_hex(rgb: tuple[int, int, int] | np.ndarray) -> str:
    r, g, b = [int(max(0, min(255, round(c)))) for c in rgb]
    return f"#{r:02x}{g:02x}{b:02x}"


def _extract_palette(pixels: np.ndarray, k: int = 5) -> list[dict[str, Any]]:
    if len(pixels) < k * 4:
        avg = pixels.mean(axis=0) if len(pixels) else np.array([180, 180, 180])
        return [{"hex": _rgb_to_hex(avg), "rgb": [int(c) for c in avg], "weight": 1.0}]

    # Downsample for instant K-means
    if len(pixels) > 6000:
        rng = np.random.default_rng(42)
        idx = rng.choice(len(pixels), size=6000, replace=False)
        sample = pixels[idx].astype(np.float32)
    else:
        sample = pixels.astype(np.float32)

    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 0.5)
    _, labels, centers = cv2.kmeans(sample, k, None, criteria, 4, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.flatten(), minlength=k).astype(np.float64)
    total = counts.sum() or 1.0

    order = np.argsort(-counts)
    palette = []
    for i in order:
        if counts[i] <= 0:
            continue
        rgb = centers[i]
        palette.append(
            {
                "hex": _rgb_to_hex(rgb),
                "rgb": [int(max(0, min(255, round(c)))) for c in rgb],
                "weight": round(float(counts[i] / total), 3),
            }
        )
    return palette


def _infer_material_label(
    palette: list[dict[str, Any]],
    edge_density: float,
    organic_score: float,
    mean_sat: float,
    mean_val: float,
    warmth: float,
) -> tuple[str, list[str]]:
    tags: list[str] = []
    if not palette:
        return "Custom Object Material", ["handcrafted", "textured"]

    r, g, b = palette[0]["rgb"]
    max_sat = max(
        cv2.cvtColor(np.uint8([[p["rgb"]]]), cv2.COLOR_RGB2HSV)[0, 0, 1] / 255.0
        for p in palette[:3]
    )

    # Check foliage / botanical greens
    green_dominance = sum(
        p["weight"] for p in palette if p["rgb"][1] > p["rgb"][0] * 1.08 and p["rgb"][1] > p["rgb"][2] * 1.08
    )
    yellow_weight = sum(
        p["weight"] for p in palette if p["rgb"][0] > 165 and p["rgb"][1] > 130 and p["rgb"][2] < 120
    )
    white_weight = sum(
        p["weight"] for p in palette if min(p["rgb"]) > 200
    )
    brown_weight = sum(
        p["weight"]
        for p in palette
        if p["rgb"][0] > p["rgb"][1] > p["rgb"][2] and 60 < p["rgb"][0] < 215
    )

    if white_weight > 0.32 and (yellow_weight > 0.04 or green_dominance > 0.06):
        label = "Floral / Daisy Petals"
        tags = ["botanical", "petals", "layered", "delicate"]
    elif green_dominance > 0.35:
        label = "Botanical Foliage / Leaves"
        tags = ["organic", "foliage", "natural", "veined"]
    elif brown_weight > 0.45 and warmth > 0.15:
        label = "Warm Wood / Bark / Terracotta"
        tags = ["earthy", "carved", "grain", "tactile"]
    elif mean_sat > 0.48 and edge_density < 0.22:
        label = "Glossy Candy / Plastic / Clay"
        tags = ["vibrant", "playful", "sculpted", "smooth"]
    elif mean_sat < 0.18 and mean_val > 0.52:
        label = "Stone / Paper / Ceramic"
        tags = ["minimal", "matte", "tactile", "neutral"]
    elif mean_sat < 0.22 and mean_val <= 0.52:
        label = "Brushed Metal / Charcoal / Slate"
        tags = ["industrial", "dense", "sharp", "sculptural"]
    elif max_sat > 0.5:
        label = "Colorful Crafted Objects"
        tags = ["artistic", "vivid", "assembled", "dimensional"]
    else:
        label = "Organic Textured Material"
        tags = ["handcrafted", "natural", "detailed", "dimensional"]

    if organic_score > 0.55:
        tags.append("irregular-edges")
    else:
        tags.append("clean-silhouette")
    if edge_density > 0.22:
        tags.append("high-detail")
    else:
        tags.append("smooth-surface")

    return label, tags[:5]


def analyze_references(image_paths: list[str | Path]) -> dict[str, Any]:
    """Analyze one or more processed RGBA reference letters and return a unified style profile."""
    all_fg_rgb: list[np.ndarray] = []
    edge_densities: list[float] = []
    texture_vars: list[float] = []
    organic_scores: list[float] = []
    aspect_ratios: list[float] = []
    stroke_weights: list[float] = []
    fill_ratios: list[float] = []

    for p in image_paths:
        path = Path(p)
        if not path.exists():
            continue
        with Image.open(path) as img:
            arr = np.array(img.convert("RGBA"), dtype=np.uint8)

        alpha = arr[:, :, 3]
        fg_mask = alpha > 40
        if np.count_nonzero(fg_mask) < 50:
            fg_mask = np.ones(alpha.shape, dtype=bool)

        fg_rgb = arr[:, :, :3][fg_mask]
        all_fg_rgb.append(fg_rgb)

        gray = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 70, 160)
        fg_area = float(np.count_nonzero(fg_mask)) or 1.0
        edge_densities.append(float(np.count_nonzero((edges > 0) & fg_mask)) / fg_area)

        # Laplacian variance measures fine texture micro-detail
        lap = cv2.Laplacian(gray, cv2.CV_32F)
        lap_std = float(np.std(lap[fg_mask]))
        texture_vars.append(min(1.0, lap_std / 55.0))

        # Bounding box & stroke proportion
        ys, xs = np.where(fg_mask)
        if len(xs) > 0 and len(ys) > 0:
            bw = max(1, int(xs.max() - xs.min()))
            bh = max(1, int(ys.max() - ys.min()))
            aspect_ratios.append(bw / bh)
            fill_ratios.append(fg_area / float(bw * bh))

            # Distance transform estimates average stroke radius
            bin_u8 = fg_mask.astype(np.uint8)
            dist = cv2.distanceTransform(bin_u8, cv2.DIST_L2, 3)
            dist_vals = dist[fg_mask]
            if len(dist_vals) > 0:
                stroke_px = float(np.percentile(dist_vals, 85)) * 2.0
                stroke_weights.append(min(0.45, stroke_px / max(bw, bh)))

            # Organic edge irregularity from contour perimeter^2 / (4*pi*area)
            cnts, _ = cv2.findContours(bin_u8, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            if cnts:
                largest = max(cnts, key=cv2.contourArea)
                area = max(1.0, float(cv2.contourArea(largest)))
                peri = float(cv2.arcLength(largest, True))
                # High complexity implies petals/leaves/objects sticking out
                compactness = (peri * peri) / (4.0 * np.pi * area)
                organic_scores.append(max(0.0, min(1.0, (compactness - 1.6) / 6.5)))

    if not all_fg_rgb:
        return {
            "palette": [],
            "material_label": "No sample uploaded",
            "style_tags": [],
            "metrics": {},
            "prompt": "",
        }

    merged_rgb = np.concatenate(all_fg_rgb, axis=0)
    palette = _extract_palette(merged_rgb, k=5)

    # HSV summary on foreground pixels
    sample_rgb = merged_rgb[: min(10000, len(merged_rgb))].reshape(-1, 1, 3).astype(np.uint8)
    hsv = cv2.cvtColor(sample_rgb, cv2.COLOR_RGB2HSV).reshape(-1, 3)
    mean_sat = float(np.mean(hsv[:, 1]) / 255.0)
    mean_val = float(np.mean(hsv[:, 2]) / 255.0)
    r_mean, g_mean, b_mean = [float(x) for x in merged_rgb.mean(axis=0)]
    warmth = max(-1.0, min(1.0, (r_mean - b_mean) / 140.0))

    edge_density = float(np.mean(edge_densities)) if edge_densities else 0.15
    texture_roughness = float(np.mean(texture_vars)) if texture_vars else 0.45
    organic_score = float(np.mean(organic_scores)) if organic_scores else 0.45
    aspect_ratio = float(np.mean(aspect_ratios)) if aspect_ratios else 0.85
    stroke_ratio = float(np.mean(stroke_weights)) if stroke_weights else 0.2
    fill_ratio = float(np.mean(fill_ratios)) if fill_ratios else 0.48

    material_label, tags = _infer_material_label(
        palette, edge_density, organic_score, mean_sat, mean_val, warmth
    )

    color_names = ", ".join(p["hex"] for p in palette[:4])
    weight_desc = (
        "bold, chunky" if stroke_ratio > 0.24 else "medium-weight" if stroke_ratio > 0.15 else "slender, delicate"
    )
    edge_desc = (
        "intricately layered organic edges with natural protruding details"
        if organic_score > 0.52
        else "moderately sculpted tactile edges"
        if organic_score > 0.28
        else "clean, structured silhouette"
    )
    prompt = (
        f"Studio top-down photograph of a single physical typography character crafted from {material_label.lower()}. "
        f"Exact dominant color palette: {color_names}. "
        f"Maintain {weight_desc} letter proportions, {edge_desc}, consistent natural lighting, soft contact shadow, "
        f"and exact same material scale, texture, and object arrangement as the provided reference letter(s). "
        f"Centered on a pure solid flat white #FFFFFF background, isolated object, no extra text, no border, no watermark."
    )

    return {
        "palette": palette,
        "material_label": material_label,
        "style_tags": tags,
        "metrics": {
            "edge_density": round(edge_density, 3),
            "texture_roughness": round(texture_roughness, 3),
            "organic_irregularity": round(organic_score, 3),
            "saturation": round(mean_sat, 3),
            "brightness": round(mean_val, 3),
            "warmth": round(warmth, 3),
            "aspect_ratio": round(aspect_ratio, 3),
            "stroke_weight": round(stroke_ratio, 3),
            "fill_ratio": round(fill_ratio, 3),
            "sample_count": len(image_paths),
        },
        "weight_label": weight_desc,
        "prompt": prompt,
    }
