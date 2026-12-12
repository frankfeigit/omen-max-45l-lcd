"""Command-line interface for HP OMEN MAX 45L CPU Cooler LCD Control."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import (
    ACCENT_PRESETS,
    VALID_FITS,
    VALID_MODES,
    VALID_ROTATIONS,
    load_config,
    normalize_hex,
    save_config,
)
from .daemon import (
    apply_once,
    is_user_service_active,
    is_user_service_enabled,
    reload_user_service,
    run_daemon,
)
from .protocol import DeviceLock, OmenLCD, probe_hardware
from .sensors import TelemetryCollector
from .themes import apply_circular_preview_mask, render_frame_for_config


def _cmd_probe(args) -> int:
    hw = probe_hardware()
    collector = TelemetryCollector()
    metrics = collector.snapshot()

    if args.json:
        payload = {
            "hardware": hw,
            "service_active": is_user_service_active(),
            "service_enabled": is_user_service_enabled(),
            "sensors": {
                "cpu_temp_c": metrics.cpu_temp_c,
                "cpu_usage_pct": metrics.cpu_usage_pct,
                "cpu_freq_ghz": metrics.cpu_freq_ghz,
                "gpu_name": metrics.gpu_name,
                "gpu_temp_c": metrics.gpu_temp_c,
                "gpu_usage_pct": metrics.gpu_usage_pct,
                "gpu_power_w": metrics.gpu_power_w,
                "vram_used_gib": metrics.vram_used_gib,
                "vram_total_gib": metrics.vram_total_gib,
                "ram_used_gib": metrics.ram_used_gib,
                "ram_total_gib": metrics.ram_total_gib,
                "fans_rpm": metrics.fans_rpm,
            },
            "config": load_config(),
        }
        print(json.dumps(payload, indent=2))
        return 0

    print("=== HP OMEN MAX 45L CPU Cooler LCD Probe ===")
    if not hw["found"]:
        print("LCD Hardware : NOT FOUND (expected USB 03f0:7397 'LCD-PUMP')")
    else:
        for dev in hw["devices"]:
            access = "read/write OK" if dev["writable"] else "NO PERMISSION (run 'sudo ./install.sh')"
            print(f"LCD Hardware : {dev['hid_name']} ({dev['vid_pid']}) at {dev['hidraw_path']} [{access}]")
            print(f"USB Serial   : {dev['serial'] or 'N/A'}  ({dev['phys']})")
            if dev["firmware"]:
                print(f"Firmware     : {' | '.join(dev['firmware'])}")
            elif dev["error"]:
                print(f"Note         : {dev['error']}")

    svc_active = is_user_service_active()
    svc_enabled = is_user_service_enabled()
    print(
        f"User Service : {'active' if svc_active else 'inactive'} "
        f"(auto-start on reboot: {'enabled' if svc_enabled else 'DISABLED'})"
    )
    print("\n=== Live System Telemetry ===")
    cpu_t = f"{metrics.cpu_temp_c:.1f} °C" if metrics.cpu_temp_c is not None else "N/A"
    cpu_f = f"{metrics.cpu_freq_ghz:.2f} GHz" if metrics.cpu_freq_ghz is not None else "N/A"
    print(f"CPU          : {cpu_t}  (Freq: {cpu_f})")
    gpu_t = f"{metrics.gpu_temp_c:.1f} °C" if metrics.gpu_temp_c is not None else "N/A"
    gpu_u = f"{metrics.gpu_usage_pct:.0f}%" if metrics.gpu_usage_pct is not None else "N/A"
    gpu_w = f"{metrics.gpu_power_w:.1f} W" if metrics.gpu_power_w is not None else "N/A"
    print(f"GPU          : {metrics.gpu_name or 'N/A'} | {gpu_t} | Load {gpu_u} | Power {gpu_w}")
    if metrics.ram_used_gib is not None and metrics.ram_total_gib is not None:
        print(f"RAM          : {metrics.ram_used_gib:.1f} / {metrics.ram_total_gib:.1f} GiB ({metrics.ram_pct:.0f}%)")
    if metrics.vram_used_gib is not None and metrics.vram_total_gib is not None:
        print(f"VRAM         : {metrics.vram_used_gib:.1f} / {metrics.vram_total_gib:.1f} GiB")
    if metrics.fans_rpm:
        print("Fans         : " + ", ".join(f"{name}: {rpm} RPM" for name, rpm in metrics.fans_rpm))
    return 0


def _apply_or_notify(cfg: dict, device: str | None) -> None:
    if is_user_service_active():
        reload_user_service()
        print("Saved config and reloaded omen-max-45l-lcd.service.")
    else:
        n_bytes, n_pkts = apply_once(cfg, device_path=device)
        print(f"Applied to LCD ({n_bytes} bytes in {n_pkts} HID packets).")


def _cmd_mode(args) -> int:
    cfg = load_config()
    cfg["mode"] = args.theme
    if args.brightness is not None:
        cfg["brightness"] = args.brightness
    if args.rotate is not None:
        cfg["rotation"] = args.rotate
    if args.unit is not None:
        cfg["temp_unit"] = args.unit.upper()
    if args.interval is not None:
        cfg["interval"] = args.interval
    if args.accent:
        key = args.accent.lower()
        if key in ACCENT_PRESETS:
            cfg["accent_start"], cfg["accent_end"] = ACCENT_PRESETS[key]
        else:
            cfg["accent_start"] = normalize_hex(args.accent)
    if args.accent_end:
        cfg["accent_end"] = normalize_hex(args.accent_end)

    cfg = save_config(cfg)
    _apply_or_notify(cfg, args.device)
    return 0


def _cmd_brightness(args) -> int:
    cfg = load_config()
    cfg["brightness"] = max(0, min(100, args.level))
    cfg = save_config(cfg)
    if is_user_service_active():
        reload_user_service()
        print(f"Brightness set to {cfg['brightness']}% (daemon reloaded).")
    else:
        with DeviceLock(blocking=True):
            with OmenLCD(path=args.device, auto_claim=True) as lcd:
                lcd.set_brightness(cfg["brightness"])
        print(f"Brightness set to {cfg['brightness']}%.")
    return 0


def _cmd_rotate(args) -> int:
    cfg = load_config()
    cfg["rotation"] = args.degrees
    cfg = save_config(cfg)
    _apply_or_notify(cfg, args.device)
    return 0


def _cmd_image(args) -> int:
    p = Path(args.file).expanduser().resolve()
    if not p.is_file():
        print(f"Error: file not found: {p}", file=sys.stderr)
        return 1
    cfg = load_config()
    cfg["mode"] = "image"
    cfg["image_path"] = str(p)
    if args.fit:
        cfg["image_fit"] = args.fit
    if args.rotate is not None:
        cfg["rotation"] = args.rotate
    if args.brightness is not None:
        cfg["brightness"] = args.brightness
    cfg = save_config(cfg)
    _apply_or_notify(cfg, args.device)
    return 0


def _cmd_gif(args) -> int:
    p = Path(args.file).expanduser().resolve()
    if not p.is_file():
        print(f"Error: file not found: {p}", file=sys.stderr)
        return 1
    cfg = load_config()
    cfg["mode"] = "gif"
    cfg["gif_path"] = str(p)
    if args.fit:
        cfg["image_fit"] = args.fit
    if args.rotate is not None:
        cfg["rotation"] = args.rotate
    if args.brightness is not None:
        cfg["brightness"] = args.brightness
    if args.max_fps is not None:
        cfg["gif_max_fps"] = args.max_fps
    cfg = save_config(cfg)
    if args.foreground:
        return run_daemon(device_path=args.device, override_cfg=cfg)
    _apply_or_notify(cfg, args.device)
    if not is_user_service_active():
        print("Tip: start the background service ('systemctl --user start omen-max-45l-lcd.service') or pass --foreground to animate.")
    return 0


def _cmd_off(args) -> int:
    cfg = load_config()
    cfg["mode"] = "off"
    cfg = save_config(cfg)
    _apply_or_notify(cfg, args.device)
    return 0


def _cmd_preview(args) -> int:
    cfg = load_config()
    if args.theme:
        cfg["mode"] = args.theme
    if args.accent:
        key = args.accent.lower()
        if key in ACCENT_PRESETS:
            cfg["accent_start"], cfg["accent_end"] = ACCENT_PRESETS[key]
        else:
            cfg["accent_start"] = normalize_hex(args.accent)
    collector = TelemetryCollector()
    metrics = collector.snapshot()
    img = render_frame_for_config(cfg, metrics, elapsed=2.5)
    if args.round_mask:
        img = apply_circular_preview_mask(img)
    out = Path(args.output).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print(f"Saved 480x480 preview ({cfg['mode']}) -> {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="omen-lcd",
        description="HP OMEN MAX 45L (GT23-0xxx) CPU Cooler LCD Driver & Controller (USB 03f0:7397)",
    )
    p.add_argument("--device", help="Override /dev/hidrawN path (default: auto-detect)")
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("probe", help="Inspect LCD hardware, firmware, permissions, and live sensors")
    pr.add_argument("--json", action="store_true", help="Output JSON")
    pr.set_defaults(func=_cmd_probe)

    g = sub.add_parser("gui", help="Launch native Ubuntu GNOME (GTK4) desktop control app")
    g.set_defaults(func=lambda _args: _launch_gui())

    d = sub.add_parser("daemon", help="Run continuous background display daemon (used by systemd)")
    d.set_defaults(func=lambda a: run_daemon(device_path=a.device))

    m = sub.add_parser("mode", help="Select a live display theme and apply")
    m.add_argument("theme", choices=VALID_MODES)
    m.add_argument("--brightness", type=int, help="Backlight brightness (0-100)")
    m.add_argument("--rotate", type=int, choices=VALID_ROTATIONS, help="Clockwise rotation degrees")
    m.add_argument("--accent", help=f"Accent color hex or preset ({', '.join(ACCENT_PRESETS)})")
    m.add_argument("--accent-end", help="Secondary gradient hex color")
    m.add_argument("--unit", choices=("C", "F", "c", "f"), help="Temperature unit")
    m.add_argument("--interval", type=float, help="Refresh interval in seconds")
    m.set_defaults(func=_cmd_mode)

    b = sub.add_parser("brightness", help="Set LCD backlight brightness (0-100)")
    b.add_argument("level", type=int)
    b.set_defaults(func=_cmd_brightness)

    r = sub.add_parser("rotate", help="Set clockwise screen rotation (0, 90, 180, 270)")
    r.add_argument("degrees", type=int, choices=VALID_ROTATIONS)
    r.set_defaults(func=_cmd_rotate)

    im = sub.add_parser("image", help="Display a custom image (PNG, JPG, WEBP)")
    im.add_argument("file", help="Path to image file")
    im.add_argument("--fit", choices=VALID_FITS, default=None, help="cover or contain")
    im.add_argument("--rotate", type=int, choices=VALID_ROTATIONS)
    im.add_argument("--brightness", type=int)
    im.set_defaults(func=_cmd_image)

    gf = sub.add_parser("gif", help="Play an animated GIF on the cooler LCD")
    gf.add_argument("file", help="Path to animated GIF")
    gf.add_argument("--fit", choices=VALID_FITS, default=None, help="cover or contain")
    gf.add_argument("--rotate", type=int, choices=VALID_ROTATIONS)
    gf.add_argument("--brightness", type=int)
    gf.add_argument("--max-fps", type=float, help="Cap animation frame rate (default 12)")
    gf.add_argument("--foreground", action="store_true", help="Stream immediately in foreground")
    gf.set_defaults(func=_cmd_gif)

    off = sub.add_parser("off", help="Turn the LCD screen black (brightness 0)")
    off.set_defaults(func=_cmd_off)

    pv = sub.add_parser("preview", help="Render a 480x480 preview PNG without writing to hardware")
    pv.add_argument("output", help="Output PNG path")
    pv.add_argument("--theme", choices=VALID_MODES, help="Override theme")
    pv.add_argument("--accent", help="Accent preset or hex")
    pv.add_argument("--round-mask", action="store_true", help="Apply circular bezel mask")
    pv.set_defaults(func=_cmd_preview)

    return p


def _launch_gui() -> int:
    from .gui import launch_gui

    return launch_gui()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PermissionError as exc:
        print(f"Permission error: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"Not found: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
