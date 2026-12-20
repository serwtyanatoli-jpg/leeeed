"""Master-grade supersampled Obsidian Pulse 4-diode icon generator for leeeed."""
from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

DIODE_COLORS = [
    (255, 22, 68),    # e1 — crimson pulse
    (176, 30, 255),   # e2 — electric violet
    (28, 118, 255),   # e3 — cobalt neon
    (0, 230, 255),    # e4 — cyan plasma
]


def render_master_icon(size: int = 512) -> Image.Image:
    """Renders an ultra-clean 2026 Obsidian squircle with 4 soft optical-bloom LED crystals."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 1. Obsidian squircle base with rich vertical depth gradient
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    pad = int(size * 0.045)
    rad = int(size * 0.24)
    md.rounded_rectangle((pad, pad, size - pad, size - pad), radius=rad, fill=255)

    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    for y in range(size):
        t = y / max(1, size - 1)
        r = int(20 * (1 - t) + 6 * t)
        g = int(23 * (1 - t) + 8 * t)
        b = int(34 * (1 - t) + 14 * t)
        gd.line((0, y, size, y), fill=(r, g, b, 255))
    img.paste(grad, (0, 0), mask)

    # 2. Wide atmospheric multi-color neon glow filling the Obsidian glass
    bloom = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bloom)
    cy = int(size * 0.50)
    xs = [int(size * f) for f in (0.215, 0.405, 0.595, 0.785)]
    for cx, (r, g, b) in zip(xs, DIODE_COLORS):
        gr = int(size * 0.20)
        bd.ellipse((cx - gr, cy - gr, cx + gr, cy + gr), fill=(r, g, b, 195))
    bloom = bloom.filter(ImageFilter.GaussianBlur(radius=size * 0.095))
    bloom_clipped = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bloom_clipped.paste(bloom, (0, 0), mask)
    img = Image.alpha_composite(img, bloom_clipped)

    # 3. Subtle recessed smoked-glass LED channel pill
    rail = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rail)
    rx0, rx1 = int(size * 0.105), int(size * 0.895)
    ry0, ry1 = int(size * 0.345), int(size * 0.655)
    rd.rounded_rectangle(
        (rx0, ry0, rx1, ry1),
        radius=int(size * 0.155),
        fill=(5, 7, 12, 185),
        outline=(255, 255, 255, 42),
        width=max(2, int(size * 0.009)),
    )
    img = Image.alpha_composite(img, rail)

    # 4. Luminous 4 LED diodes: soft outer halo + crisp saturated body + diffused hot-white inner core
    outer_halo = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    hd = ImageDraw.Draw(outer_halo)
    outer_r = int(size * 0.105)
    for cx, (r, g, b) in zip(xs, DIODE_COLORS):
        hd.ellipse((cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r), fill=(r, g, b, 240))
    outer_halo = outer_halo.filter(ImageFilter.GaussianBlur(radius=size * 0.032))
    img = Image.alpha_composite(img, outer_halo)

    body = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bod = ImageDraw.Draw(body)
    core_r = int(size * 0.072)
    for cx, (r, g, b) in zip(xs, DIODE_COLORS):
        bod.ellipse((cx - core_r, cy - core_r, cx + core_r, cy + core_r), fill=(r, g, b, 255))
    img = Image.alpha_composite(img, body)

    # Centered optical hot-spot (Gaussian blurred so it glows like a real LED die, zero hard edges!)
    hotspot = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    hsd = ImageDraw.Draw(hotspot)
    hot_r = int(size * 0.044)
    for cx, (r, g, b) in zip(xs, DIODE_COLORS):
        # Slightly tinted white core
        tr = min(255, int(r * 0.25 + 255 * 0.75))
        tg = min(255, int(g * 0.25 + 255 * 0.75))
        tb = min(255, int(b * 0.25 + 255 * 0.75))
        hsd.ellipse((cx - hot_r, cy - hot_r, cx + hot_r, cy + hot_r), fill=(tr, tg, tb, 250))
    hotspot = hotspot.filter(ImageFilter.GaussianBlur(radius=size * 0.018))
    img = Image.alpha_composite(img, hotspot)

    # 5. Subtle top glass highlight & Obsidian silver-chrome border
    sheen = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheen)
    sd.ellipse((-int(size * 0.1), -int(size * 0.55), int(size * 1.1), int(size * 0.36)), fill=(255, 255, 255, 16))
    sheen_clipped = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sheen_clipped.paste(sheen, (0, 0), mask)
    img = Image.alpha_composite(img, sheen_clipped)

    rim = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rmd = ImageDraw.Draw(rim)
    rmd.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=rad,
        outline=(255, 255, 255, 62),
        width=max(2, int(size * 0.016)),
    )
    img = Image.alpha_composite(img, rim)
    return img


def generate_app_ico(out_path: Path, png_preview_path: Path | None = None) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    master = render_master_icon(512)
    if png_preview_path is not None:
        master.resize((256, 256), Image.Resampling.LANCZOS).save(str(png_preview_path), format="PNG")
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    master.save(str(out_path), format="ICO", sizes=sizes)
    return out_path
