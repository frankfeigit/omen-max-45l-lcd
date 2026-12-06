"""480x480 round IPS display themes and media loaders for HP OMEN AIO LCD."""

from __future__ import annotations

import datetime
import functools
import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

from .config import hex_to_rgb
from .protocol import LCD_SIZE
from .sensors import SystemMetrics, format_temp

BOLD_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/noto/NotoSans-Bold.ttf",
)

REGULAR_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-M.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
)


@functools.lru_cache(maxsize=64)
def get_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = BOLD_FONT_CANDIDATES if bold else REGULAR_FONT_CANDIDATES
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _lerp_rgb(
    a: tuple[int, int, int], b: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def _temp_status_color(temp_c: float | None, default_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    if temp_c is None:
        return (110, 110, 120)
    if temp_c >= 85.0:
        return (255, 59, 48)
    if temp_c >= 72.0:
        return (255, 159, 10)
    return default_rgb


@functools.lru_cache(maxsize=16)
def _build_conic_ring_base(
    start_rgb: tuple[int, int, int],
    end_rgb: tuple[int, int, int],
    margin: int = 12,
    width: int = 22,
    bg_rgb: tuple[int, int, int] = (0, 0, 0),
) -> Image.Image:
    img = Image.new("RGB", (LCD_SIZE, LCD_SIZE), bg_rgb)
    draw = ImageDraw.Draw(img)
    box = (margin, margin, LCD_SIZE - margin, LCD_SIZE - margin)
    for deg in range(360):
        # Seamless gradient: start -> end -> start around the ring
        t = 1.0 - abs((deg / 360.0) * 2.0 - 1.0)
        col = _lerp_rgb(start_rgb, end_rgb, t)
        draw.arc(box, deg - 90, deg - 88, fill=col, width=width)
    return img


def render_dual_temp(metrics: SystemMetrics, cfg: dict[str, Any], _elapsed: float = 0.0) -> Image.Image:
    """High-contrast circular dual CPU/GPU temperature dial (legible across a room)."""
    start_rgb = hex_to_rgb(cfg.get("accent_start", "E41E26"))
    end_rgb = hex_to_rgb(cfg.get("accent_end", "FF6B35"))
    unit = cfg.get("temp_unit", "C")

    img = _build_conic_ring_base(start_rgb, end_rgb, margin=12, width=22).copy()
    d = ImageDraw.Draw(img)

    # Subtle inner border and center divider
    d.ellipse((42, 42, LCD_SIZE - 42, LCD_SIZE - 42), outline=(36, 36, 42), width=2)
    d.line((108, LCD_SIZE // 2, LCD_SIZE - 108, LCD_SIZE // 2), fill=(68, 68, 76), width=3)

    f_label = get_font(26, bold=True)
    f_val = get_font(102, bold=True)
    f_unit = get_font(36, bold=False)
    f_sub = get_font(20, bold=False)

    sections = [
        ("CPU", metrics.cpu_temp_c, metrics.cpu_usage_pct, 146, start_rgb),
        ("GPU", metrics.gpu_temp_c, metrics.gpu_usage_pct, 344, end_rgb),
    ]
    for title, temp_c, usage, cy, accent in sections:
        val_str, unit_str = format_temp(temp_c, unit)
        d.text((LCD_SIZE // 2, cy - 72), title, font=f_label, fill=accent, anchor="mm")
        num_x = LCD_SIZE // 2 - 14
        d.text((num_x, cy - 2), val_str, font=f_val, fill=(255, 255, 255), anchor="mm")
        bbox = d.textbbox((num_x, cy - 2), val_str, font=f_val, anchor="mm")
        d.text((bbox[2] + 6, cy - 30), unit_str, font=f_unit, fill=(205, 205, 212), anchor="lm")

        if usage is not None:
            sub = f"LOAD {usage:.0f}%"
            d.text((LCD_SIZE // 2, cy + 58), sub, font=f_sub, fill=(155, 160, 170), anchor="mm")

    return img


def render_telemetry(metrics: SystemMetrics, cfg: dict[str, Any], elapsed: float = 0.0) -> Image.Image:
    """Full OMEN System Monitor: CPU/GPU temp & load, RAM & VRAM bars, and fan RPM."""
    accent1 = hex_to_rgb(cfg.get("accent_start", "E41E26"))
    accent2 = hex_to_rgb(cfg.get("accent_end", "FF6B35"))
    unit = cfg.get("temp_unit", "C")

    img = Image.new("RGB", (LCD_SIZE, LCD_SIZE), (12, 10, 14))
    d = ImageDraw.Draw(img)

    # Outer bezel ring + subtle animated sweep
    d.ellipse((10, 10, LCD_SIZE - 10, LCD_SIZE - 10), outline=(48, 32, 38), width=7)
    sweep = (elapsed * 75.0) % 360.0
    d.arc((10, 10, LCD_SIZE - 10, LCD_SIZE - 10), sweep, sweep + 65, fill=accent1, width=7)

    f_hdr = get_font(20, bold=True)
    f_lbl = get_font(18, bold=True)
    f_big = get_font(52, bold=True)
    f_med = get_font(20, bold=False)
    f_sm = get_font(16, bold=False)

    d.text((240, 42), "OMEN TELEMETRY", font=f_hdr, fill=accent1, anchor="mm")

    # CPU & GPU cards side by side
    cpu_t, u_sym = format_temp(metrics.cpu_temp_c, unit)
    gpu_t, _ = format_temp(metrics.gpu_temp_c, unit)

    # CPU column (left)
    d.text((150, 82), "CPU", font=f_lbl, fill=(185, 185, 195), anchor="mm")
    d.text((150, 128), f"{cpu_t}{u_sym}", font=f_big, fill=(255, 255, 255), anchor="mm")
    cpu_sub = f"{metrics.cpu_usage_pct:.0f}%" if metrics.cpu_usage_pct is not None else "--%"
    if metrics.cpu_freq_ghz is not None:
        cpu_sub += f" · {metrics.cpu_freq_ghz:.1f}G"
    d.text((150, 170), cpu_sub, font=f_sm, fill=(165, 170, 182), anchor="mm")

    # Vertical divider
    d.line((240, 76, 240, 182), fill=(58, 54, 66), width=2)

    # GPU column (right)
    d.text((330, 82), "GPU", font=f_lbl, fill=(185, 185, 195), anchor="mm")
    d.text((330, 128), f"{gpu_t}{u_sym}", font=f_big, fill=(255, 255, 255), anchor="mm")
    gpu_sub = f"{metrics.gpu_usage_pct:.0f}%" if metrics.gpu_usage_pct is not None else "--%"
    if metrics.gpu_power_w is not None:
        gpu_sub += f" · {metrics.gpu_power_w:.0f}W"
    d.text((330, 170), gpu_sub, font=f_sm, fill=(165, 170, 182), anchor="mm")

    # Horizontal divider
    d.line((68, 198, 412, 198), fill=(52, 48, 60), width=2)

    # Progress bar helper
    def draw_bar(y: int, label: str, used: float | None, total: float | None, col: tuple[int, int, int]):
        d.text((70, y), label, font=f_lbl, fill=(185, 185, 195), anchor="lt")
        if used is not None and total and total > 0:
            val_txt = f"{used:.1f} / {total:.0f} GiB"
            frac = max(0.0, min(1.0, used / total))
        else:
            val_txt = "N/A"
            frac = 0.0
        d.text((410, y), val_txt, font=f_med, fill=(245, 245, 250), anchor="rt")
        bar_y0, bar_y1 = y + 30, y + 42
        d.rounded_rectangle((70, bar_y0, 410, bar_y1), radius=6, fill=(38, 34, 46))
        if frac > 0:
            fill_w = max(12, int(340 * frac))
            d.rounded_rectangle((70, bar_y0, 70 + fill_w, bar_y1), radius=6, fill=col)

    draw_bar(214, "RAM", metrics.ram_used_gib, metrics.ram_total_gib, accent1)
    draw_bar(278, "VRAM", metrics.vram_used_gib, metrics.vram_total_gib, accent2)

    # Footer: fan RPM or clock
    d.line((96, 344, 384, 344), fill=(52, 48, 60), width=2)
    if metrics.fans_rpm:
        fan_items = [f"{rpm} RPM" for _, rpm in metrics.fans_rpm[:2]]
        d.text((240, 370), "FAN  " + " · ".join(fan_items), font=f_med, fill=(210, 212, 222), anchor="mm")
    else:
        now_str = datetime.datetime.now().strftime("%H:%M:%S")
        d.text((240, 370), now_str, font=f_med, fill=(210, 212, 222), anchor="mm")

    gpu_short = (metrics.gpu_name or "LINUX HOST").replace("NVIDIA GeForce ", "")
    d.text((240, 408), gpu_short[:26], font=f_sm, fill=(135, 138, 150), anchor="mm")

    return img


def render_gauges(metrics: SystemMetrics, cfg: dict[str, Any], _elapsed: float = 0.0) -> Image.Image:
    """Side-by-side circular arc gauges for CPU & GPU with dynamic thermal color ramp."""
    accent1 = hex_to_rgb(cfg.get("accent_start", "00E5FF"))
    accent2 = hex_to_rgb(cfg.get("accent_end", "E41E26"))
    unit = cfg.get("temp_unit", "C")

    img = Image.new("RGB", (LCD_SIZE, LCD_SIZE), (6, 8, 12))
    d = ImageDraw.Draw(img)

    d.ellipse((12, 12, LCD_SIZE - 12, LCD_SIZE - 12), outline=(34, 38, 48), width=4)

    f_hdr = get_font(20, bold=True)
    f_val = get_font(54, bold=True)
    f_sub = get_font(18, bold=False)
    f_time = get_font(34, bold=True)

    d.text((240, 54), "THERMAL GAUGES", font=f_hdr, fill=(170, 178, 194), anchor="mm")

    def draw_gauge(cx: int, cy: int, r: int, label: str, temp_c: float | None, usage: float | None, base_col):
        box = (cx - r, cy - r, cx + r, cy + r)
        # 240-degree sweep from 150 deg to 390 deg
        d.arc(box, 150, 390, fill=(36, 40, 50), width=16)
        if temp_c is not None:
            frac = max(0.0, min(1.0, (temp_c - 20.0) / 80.0))
            span = max(4, round(240 * frac))
            col = _temp_status_color(temp_c, base_col)
            d.arc(box, 150, 150 + span, fill=col, width=16)
        val_s, u_s = format_temp(temp_c, unit)
        d.text((cx, cy - 34), label, font=f_hdr, fill=base_col, anchor="mm")
        d.text((cx, cy + 8), f"{val_s}{u_s}", font=f_val, fill=(255, 255, 255), anchor="mm")
        u_txt = f"{usage:.0f}%" if usage is not None else "--%"
        d.text((cx, cy + 56), u_txt, font=f_sub, fill=(175, 182, 195), anchor="mm")

    draw_gauge(136, 214, 92, "CPU", metrics.cpu_temp_c, metrics.cpu_usage_pct, accent1)
    draw_gauge(344, 214, 92, "GPU", metrics.gpu_temp_c, metrics.gpu_usage_pct, accent2)

    # Bottom status strip: RAM + Clock
    d.line((100, 336, 380, 336), fill=(44, 48, 60), width=2)
    now_str = datetime.datetime.now().strftime("%H:%M")
    d.text((240, 372), now_str, font=f_time, fill=(245, 245, 250), anchor="mm")
    if metrics.ram_pct is not None:
        d.text(
            (240, 412),
            f"RAM {metrics.ram_used_gib:.1f}/{metrics.ram_total_gib:.0f} GiB ({metrics.ram_pct:.0f}%)",
            font=f_sub,
            fill=(155, 162, 176),
            anchor="mm",
        )
    return img


def render_clock(metrics: SystemMetrics, cfg: dict[str, Any], _elapsed: float = 0.0) -> Image.Image:
    """Clean digital clock with second-hand progress ring and CPU/GPU temperature strip."""
    accent1 = hex_to_rgb(cfg.get("accent_start", "E41E26"))
    accent2 = hex_to_rgb(cfg.get("accent_end", "FF6B35"))
    unit = cfg.get("temp_unit", "C")
    now = datetime.datetime.now()

    img = Image.new("RGB", (LCD_SIZE, LCD_SIZE), (0, 0, 0))
    d = ImageDraw.Draw(img)

    # Subtle tick marks around outer perimeter
    cx = cy = LCD_SIZE // 2
    for i in range(60):
        ang = math.radians(i * 6 - 90)
        r_out = 228
        r_in = 212 if i % 5 == 0 else 220
        col = (95, 98, 110) if i % 5 == 0 else (45, 48, 56)
        x0, y0 = cx + r_in * math.cos(ang), cy + r_in * math.sin(ang)
        x1, y1 = cx + r_out * math.cos(ang), cy + r_out * math.sin(ang)
        d.line((x0, y0, x1, y1), fill=col, width=3 if i % 5 == 0 else 2)

    # Seconds progress arc
    sec_deg = max(3, int((now.second + now.microsecond / 1_000_000.0) * 6.0))
    d.arc((18, 18, LCD_SIZE - 18, LCD_SIZE - 18), -90, -90 + sec_deg, fill=accent1, width=10)

    f_time = get_font(112, bold=True)
    f_date = get_font(28, bold=False)
    f_temp = get_font(26, bold=True)

    d.text((240, 148), now.strftime("%a, %b %-d").upper(), font=f_date, fill=accent2, anchor="mm")
    d.text((240, 232), now.strftime("%H:%M"), font=f_time, fill=(255, 255, 255), anchor="mm")

    cpu_t, u_sym = format_temp(metrics.cpu_temp_c, unit)
    gpu_t, _ = format_temp(metrics.gpu_temp_c, unit)
    d.line((115, 310, 365, 310), fill=(54, 56, 66), width=2)
    d.text(
        (240, 352),
        f"CPU {cpu_t}{u_sym}   ·   GPU {gpu_t}{u_sym}",
        font=f_temp,
        fill=(210, 214, 224),
        anchor="mm",
    )
    return img


def load_static_image(path: str | Path, fit: str = "cover") -> Image.Image:
    """Load and resize/crop a user image (PNG/JPG/WEBP/BMP) to 480x480 RGB."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"Image file not found: {p}")

    with Image.open(p) as raw:
        img = ImageOps.exif_transpose(raw)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
            img = Image.alpha_composite(bg, rgba).convert("RGB")
        else:
            img = img.convert("RGB")

        if fit == "contain":
            contained = ImageOps.contain(img, (LCD_SIZE, LCD_SIZE), method=Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", (LCD_SIZE, LCD_SIZE), (0, 0, 0))
            ox = (LCD_SIZE - contained.width) // 2
            oy = (LCD_SIZE - contained.height) // 2
            canvas.paste(contained, (ox, oy))
            return canvas

        return ImageOps.fit(img, (LCD_SIZE, LCD_SIZE), method=Image.Resampling.LANCZOS)


def load_gif_frames(
    path: str | Path,
    fit: str = "cover",
    max_frames: int = 300,
) -> list[tuple[Image.Image, float]]:
    """Decode an animated GIF into [(480x480 RGB Image, duration_sec), ...]."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"GIF file not found: {p}")

    frames: list[tuple[Image.Image, float]] = []
    with Image.open(p) as im:
        for idx, raw_frame in enumerate(ImageSequence.Iterator(im)):
            if idx >= max_frames:
                break
            dur_ms = raw_frame.info.get("duration", im.info.get("duration", 100))
            try:
                dur_sec = max(0.04, min(5.0, float(dur_ms) / 1000.0))
            except (TypeError, ValueError):
                dur_sec = 0.1

            rgba = raw_frame.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
            rgb = Image.alpha_composite(bg, rgba).convert("RGB")

            if fit == "contain":
                contained = ImageOps.contain(rgb, (LCD_SIZE, LCD_SIZE), method=Image.Resampling.LANCZOS)
                canvas = Image.new("RGB", (LCD_SIZE, LCD_SIZE), (0, 0, 0))
                canvas.paste(
                    contained,
                    ((LCD_SIZE - contained.width) // 2, (LCD_SIZE - contained.height) // 2),
                )
                out = canvas
            else:
                out = ImageOps.fit(rgb, (LCD_SIZE, LCD_SIZE), method=Image.Resampling.LANCZOS)

            frames.append((out, dur_sec))

    if not frames:
        raise ValueError(f"No frames decoded from {p}")
    return frames


def render_frame_for_config(
    cfg: dict[str, Any],
    metrics: SystemMetrics,
    elapsed: float = 0.0,
) -> Image.Image:
    """Render a single 480x480 RGB frame matching the active configuration."""
    mode = cfg.get("mode", "dual_temp")
    if mode == "off":
        return Image.new("RGB", (LCD_SIZE, LCD_SIZE), (0, 0, 0))
    if mode == "dual_temp":
        return render_dual_temp(metrics, cfg, elapsed)
    if mode == "telemetry":
        return render_telemetry(metrics, cfg, elapsed)
    if mode == "gauges":
        return render_gauges(metrics, cfg, elapsed)
    if mode == "clock":
        return render_clock(metrics, cfg, elapsed)
    if mode == "image":
        img_path = cfg.get("image_path", "")
        if img_path and Path(img_path).expanduser().is_file():
            return load_static_image(img_path, fit=cfg.get("image_fit", "cover"))
        return _render_placeholder("NO IMAGE SELECTED", "Choose an image in GUI or CLI")
    if mode == "gif":
        gif_path = cfg.get("gif_path", "")
        if gif_path and Path(gif_path).expanduser().is_file():
            frames = load_gif_frames(gif_path, fit=cfg.get("image_fit", "cover"), max_frames=1)
            return frames[0][0]
        return _render_placeholder("NO GIF SELECTED", "Choose a GIF in GUI or CLI")
    return render_dual_temp(metrics, cfg, elapsed)


def _render_placeholder(title: str, subtitle: str) -> Image.Image:
    img = Image.new("RGB", (LCD_SIZE, LCD_SIZE), (14, 14, 18))
    d = ImageDraw.Draw(img)
    d.ellipse((14, 14, LCD_SIZE - 14, LCD_SIZE - 14), outline=(70, 72, 84), width=4)
    d.text((240, 215), title, font=get_font(26, bold=True), fill=(230, 230, 238), anchor="mm")
    d.text((240, 260), subtitle, font=get_font(18, bold=False), fill=(150, 155, 168), anchor="mm")
    return img


def apply_circular_preview_mask(img: Image.Image) -> Image.Image:
    """Apply a round RGBA bezel mask for crisp GUI display previews."""
    rgba = img.convert("RGBA").resize((LCD_SIZE, LCD_SIZE), Image.Resampling.LANCZOS)
    mask = Image.new("L", (LCD_SIZE, LCD_SIZE), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((2, 2, LCD_SIZE - 3, LCD_SIZE - 3), fill=255)
    out = Image.new("RGBA", (LCD_SIZE, LCD_SIZE), (0, 0, 0, 0))
    out.paste(rgba, (0, 0), mask)
    od = ImageDraw.Draw(out)
    od.ellipse((2, 2, LCD_SIZE - 3, LCD_SIZE - 3), outline=(90, 94, 108, 220), width=4)
    return out
