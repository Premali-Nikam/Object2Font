"""Generates built-in high-craft demo object-letter samples for instant exploration."""

from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont


def _find_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\ARIALBD.TTF",
        r"C:\Windows\Fonts\impact.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\calibrib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _letter_mask(char: str = "A", size: int = 640) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    font = _find_bold_font(int(size * 0.80))
    bbox = draw.textbbox((0, 0), char, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (size - tw) / 2 - bbox[0]
    y = (size - th) / 2 - bbox[1]
    draw.text((x, y), char, fill=255, font=font)
    return mask


def _mask_points(mask: Image.Image, count: int, rng: random.Random) -> list[tuple[int, int]]:
    w, h = mask.size
    px = mask.load()
    pts: list[tuple[int, int]] = []
    attempts = 0
    while len(pts) < count and attempts < count * 30:
        attempts += 1
        x = rng.randint(12, w - 12)
        y = rng.randint(12, h - 12)
        if px[x, y] > 180:
            pts.append((x, y))
    return pts


def _draw_daisy(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, angle: float, tint: tuple[int, int, int]) -> None:
    petals = 11
    for i in range(petals):
        a = angle + (2 * math.pi * i) / petals
        px = cx + math.cos(a) * r * 0.56
        py = cy + math.sin(a) * r * 0.56
        prx = r * 0.48
        pry = r * 0.22
        # Rotate petal polygon
        pts = []
        for s in range(12):
            t = 2 * math.pi * s / 12
            lx = math.cos(t) * prx
            ly = math.sin(t) * pry
            rx = px + lx * math.cos(a) - ly * math.sin(a)
            ry = py + lx * math.sin(a) + ly * math.cos(a)
            pts.append((rx, ry))
        draw.polygon(pts, fill=tint, outline=(228, 224, 214, 255))
    # Golden center
    cr = r * 0.30
    draw.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=(244, 182, 34, 255), outline=(196, 128, 12, 255))
    hl = cr * 0.45
    draw.ellipse((cx - hl * 0.9, cy - hl * 1.1, cx + hl * 0.5, cy + hl * 0.3), fill=(255, 224, 102, 255))


def _draw_leaf(draw: ImageDraw.ImageDraw, cx: float, cy: float, length: float, angle: float, base_col: tuple[int, int, int], vein_col: tuple[int, int, int]) -> None:
    width = length * 0.46
    pts = []
    steps = 16
    for i in range(steps):
        t = (i / (steps - 1)) * 2 * math.pi
        # Pointed leaf contour
        lx = math.cos(t) * (length * 0.5)
        ly = math.sin(t) * (width * 0.5) * (0.65 + 0.35 * (1.0 - math.cos(t)) * 0.5)
        rx = cx + lx * math.cos(angle) - ly * math.sin(angle)
        ry = cy + lx * math.sin(angle) + ly * math.cos(angle)
        pts.append((rx, ry))
    draw.polygon(pts, fill=base_col + (255,), outline=vein_col + (255,))
    # Center vein
    x0 = cx - math.cos(angle) * length * 0.42
    y0 = cy - math.sin(angle) * length * 0.42
    x1 = cx + math.cos(angle) * length * 0.42
    y1 = cy + math.sin(angle) * length * 0.42
    draw.line((x0, y0, x1, y1), fill=vein_col + (210,), width=2)


def generate_daisy_sample(out_path: Path, char: str = "A") -> Path:
    rng = random.Random(101)
    size = 640
    mask = _letter_mask(char, size)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # Subtle green stem base under flowers
    base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    base_layer = Image.new("RGBA", (size, size), (56, 118, 52, 255))
    base.paste(base_layer, (0, 0), mask)
    canvas = Image.alpha_composite(canvas, base)

    draw = ImageDraw.Draw(canvas)
    pts = _mask_points(mask, 95, rng)
    for x, y in pts:
        r = rng.uniform(22, 34)
        shade = rng.randint(240, 255)
        tint = (shade, shade - rng.randint(0, 5), shade - rng.randint(2, 12), 255)
        _draw_daisy(draw, x, y, r, rng.uniform(0, math.pi), tint)

    # Add soft drop shadow for depth
    shadow = canvas.split()[3].filter(ImageFilter.GaussianBlur(8))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sh_img = Image.new("RGBA", (size, size), (15, 22, 15, 110))
    out.paste(sh_img, (4, 8), shadow)
    out = Image.alpha_composite(out, canvas)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(str(out_path), format="PNG")
    return out_path


def generate_leaf_sample(out_path: Path, char: str = "A") -> Path:
    rng = random.Random(202)
    size = 640
    mask = _letter_mask(char, size)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    base_layer = Image.new("RGBA", (size, size), (32, 92, 46, 255))
    canvas.paste(base_layer, (0, 0), mask)

    draw = ImageDraw.Draw(canvas)
    greens = [
        ((38, 128, 54), (104, 184, 84)),
        ((58, 152, 62), (132, 206, 98)),
        ((26, 102, 48), (78, 156, 72)),
        ((82, 168, 58), (168, 218, 110)),
    ]
    pts = _mask_points(mask, 165, rng)
    for x, y in pts:
        base_c, vein_c = rng.choice(greens)
        _draw_leaf(draw, x, y, rng.uniform(34, 62), rng.uniform(0, math.pi * 2), base_c, vein_c)

    shadow = canvas.split()[3].filter(ImageFilter.GaussianBlur(9))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sh_img = Image.new("RGBA", (size, size), (10, 26, 12, 120))
    out.paste(sh_img, (4, 8), shadow)
    out = Image.alpha_composite(out, canvas)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(str(out_path), format="PNG")
    return out_path


def generate_ember_wood_sample(out_path: Path, char: str = "A") -> Path:
    rng = random.Random(303)
    size = 640
    mask = _letter_mask(char, size)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    wood = Image.new("RGBA", (size, size), (146, 82, 42, 255))
    draw_w = ImageDraw.Draw(wood)
    # Procedural wood grain & knots
    for y in range(0, size, 4):
        shade = int(16 * math.sin(y * 0.08) + rng.randint(-12, 12))
        col = (
            max(60, min(220, 152 + shade)),
            max(35, min(160, 86 + shade // 2)),
            max(20, min(120, 44 + shade // 3)),
            255,
        )
        draw_w.line((0, y, size, y + rng.randint(-4, 4)), fill=col, width=4)
    for _ in range(45):
        cx = rng.randint(40, size - 40)
        cy = rng.randint(40, size - 40)
        r = rng.randint(8, 22)
        draw_w.ellipse((cx - r, cy - r * 0.5, cx + r, cy + r * 0.5), outline=(92, 46, 22, 180), width=2)

    canvas.paste(wood, (0, 0), mask)
    draw = ImageDraw.Draw(canvas)
    # Scattered warm amber pebbles / studs along strokes
    pts = _mask_points(mask, 90, rng)
    for x, y in pts:
        r = rng.uniform(7, 16)
        col = rng.choice([(226, 134, 62, 255), (186, 98, 44, 255), (242, 174, 96, 255), (118, 62, 32, 255)])
        draw.ellipse((x - r, y - r * 0.85, x + r, y + r * 0.85), fill=col, outline=(82, 40, 18, 200))
        draw.ellipse((x - r * 0.45, y - r * 0.55, x, y - r * 0.1), fill=(255, 228, 176, 150))

    shadow = canvas.split()[3].filter(ImageFilter.GaussianBlur(8))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sh_img = Image.new("RGBA", (size, size), (28, 14, 6, 125))
    out.paste(sh_img, (4, 8), shadow)
    out = Image.alpha_composite(out, canvas)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.save(str(out_path), format="PNG")
    return out_path


SAMPLE_CATALOG = [
    {
        "id": "daisy_floral",
        "name": "Daisy Floral",
        "char": "A",
        "material": "White & Golden Daisies",
        "description": "Layered white daisy petals with sunlit golden centers on lush stems.",
        "accent": "#f5c542",
        "factory": generate_daisy_sample,
    },
    {
        "id": "botanical_leaf",
        "name": "Botanical Leaves",
        "char": "A",
        "material": "Organic Green Foliage",
        "description": "Overlapping emerald and sage leaves with crisp botanical veins.",
        "accent": "#4ade80",
        "factory": generate_leaf_sample,
    },
    {
        "id": "amber_wood",
        "name": "Amber Wood",
        "char": "A",
        "material": "Carved Timber & Pebbles",
        "description": "Warm grained wood studded with sculpted terracotta and amber accents.",
        "accent": "#fb923c",
        "factory": generate_ember_wood_sample,
    },
]


def ensure_samples(samples_dir: Path) -> list[dict]:
    samples_dir.mkdir(parents=True, exist_ok=True)
    items = []
    for entry in SAMPLE_CATALOG:
        path = samples_dir / f"{entry['id']}.png"
        if not path.exists():
            entry["factory"](path, entry["char"])
        items.append(
            {
                "id": entry["id"],
                "name": entry["name"],
                "char": entry["char"],
                "material": entry["material"],
                "description": entry["description"],
                "accent": entry["accent"],
                "path": str(path),
            }
        )
    return items
