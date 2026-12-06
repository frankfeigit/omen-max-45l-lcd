"""Persistent configuration management for OMEN MAX 45L LCD Control."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "omen-max-45l-lcd"
CONFIG_PATH = CONFIG_DIR / "config.json"

VALID_MODES = ("dual_temp", "telemetry", "gauges", "clock", "image", "gif", "off")
VALID_ROTATIONS = (0, 90, 180, 270)
VALID_FITS = ("cover", "contain")
VALID_TEMP_UNITS = ("C", "F")

ACCENT_PRESETS: dict[str, tuple[str, str]] = {
    "omen": ("E41E26", "FF6B35"),
    "cyber": ("E040FB", "00E5FF"),
    "cyan": ("00E5FF", "0066FF"),
    "emerald": ("00D084", "00E5FF"),
    "amber": ("FFAA00", "FF3D00"),
    "purple": ("A020F0", "FF2E93"),
    "ice": ("E0F7FA", "00B0FF"),
    "white": ("FFFFFF", "B0BEC5"),
}

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "dual_temp",
    "brightness": 80,
    "rotation": 0,
    "temp_unit": "C",
    "accent_start": "E41E26",
    "accent_end": "FF6B35",
    "interval": 1.5,
    "keepalive_sec": 20.0,
    "jpeg_quality": 90,
    "image_path": "",
    "image_fit": "cover",
    "gif_path": "",
    "gif_max_fps": 12.0,
}


def normalize_hex(value: str, fallback: str = "E41E26") -> str:
    """Normalize a hex color or preset name to uppercase RRGGBB."""
    if not isinstance(value, str):
        return fallback
    s = value.strip()
    if s.lower() in ACCENT_PRESETS:
        return ACCENT_PRESETS[s.lower()][0]
    s = s.lstrip("#").upper()
    if len(s) == 6 and all(c in "0123456789ABCDEF" for c in s):
        return s
    return fallback


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    """Convert RRGGBB hex string to (R, G, B) tuple."""
    h = normalize_hex(hex_str)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def sanitize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and merge user configuration with safe defaults."""
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(raw, dict):
        cfg.update(raw)

    if cfg.get("mode") not in VALID_MODES:
        cfg["mode"] = DEFAULT_CONFIG["mode"]

    try:
        cfg["brightness"] = max(0, min(100, int(cfg.get("brightness", 80))))
    except (TypeError, ValueError):
        cfg["brightness"] = DEFAULT_CONFIG["brightness"]

    try:
        rot = int(cfg.get("rotation", 0)) % 360
        cfg["rotation"] = rot if rot in VALID_ROTATIONS else DEFAULT_CONFIG["rotation"]
    except (TypeError, ValueError):
        cfg["rotation"] = DEFAULT_CONFIG["rotation"]

    unit = str(cfg.get("temp_unit", "C")).upper()
    cfg["temp_unit"] = unit if unit in VALID_TEMP_UNITS else "C"

    cfg["accent_start"] = normalize_hex(str(cfg.get("accent_start", "")), DEFAULT_CONFIG["accent_start"])
    cfg["accent_end"] = normalize_hex(str(cfg.get("accent_end", "")), DEFAULT_CONFIG["accent_end"])

    try:
        cfg["interval"] = max(0.25, min(30.0, float(cfg.get("interval", 1.5))))
    except (TypeError, ValueError):
        cfg["interval"] = DEFAULT_CONFIG["interval"]

    try:
        cfg["keepalive_sec"] = max(5.0, min(120.0, float(cfg.get("keepalive_sec", 20.0))))
    except (TypeError, ValueError):
        cfg["keepalive_sec"] = DEFAULT_CONFIG["keepalive_sec"]

    try:
        cfg["jpeg_quality"] = max(40, min(95, int(cfg.get("jpeg_quality", 90))))
    except (TypeError, ValueError):
        cfg["jpeg_quality"] = DEFAULT_CONFIG["jpeg_quality"]

    fit = str(cfg.get("image_fit", "cover")).lower()
    cfg["image_fit"] = fit if fit in VALID_FITS else "cover"

    cfg["image_path"] = str(cfg.get("image_path") or "")
    cfg["gif_path"] = str(cfg.get("gif_path") or "")

    try:
        cfg["gif_max_fps"] = max(1.0, min(20.0, float(cfg.get("gif_max_fps", 12.0))))
    except (TypeError, ValueError):
        cfg["gif_max_fps"] = DEFAULT_CONFIG["gif_max_fps"]

    return cfg


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Load configuration from disk, falling back cleanly to defaults."""
    if not path.exists():
        return dict(DEFAULT_CONFIG)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return sanitize_config(data)
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_CONFIG)


def save_config(cfg: dict[str, Any], path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Persist sanitized configuration atomically."""
    clean = sanitize_config(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return clean
