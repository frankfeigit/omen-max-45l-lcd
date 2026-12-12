"""Persistent display service & one-shot applier for HP OMEN MAX 45L LCD."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import CONFIG_PATH, load_config
from .protocol import (
    DeviceLock,
    OmenLCD,
    clear_runtime_state,
    encode_jpeg_frame,
    write_runtime_state,
)
from .sensors import TelemetryCollector
from .themes import load_gif_frames, load_static_image, render_frame_for_config


def is_user_service_active(unit: str = "omen-max-45l-lcd.service") -> bool:
    """Return True if the user systemd service is currently running."""
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", unit],
            check=False,
            timeout=2.0,
        )
        return res.returncode == 0
    except Exception:
        return False


def is_user_service_enabled(unit: str = "omen-max-45l-lcd.service") -> bool:
    """Return True if the user systemd service is enabled to auto-start on boot/login."""
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-enabled", "--quiet", unit],
            check=False,
            timeout=2.0,
        )
        return res.returncode == 0
    except Exception:
        return False


def enable_and_start_user_service(unit: str = "omen-max-45l-lcd.service") -> tuple[bool, str]:
    """Enable the user systemd service for auto-start on reboot and start it now."""
    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False, timeout=5.0)
        res = subprocess.run(
            ["systemctl", "--user", "enable", "--now", unit],
            capture_output=True,
            text=True,
            check=False,
            timeout=10.0,
        )
        if res.returncode == 0:
            return True, "Background service enabled (auto-starts on reboot) & running."
        return False, (res.stderr or res.stdout).strip() or f"exit code {res.returncode}"
    except Exception as exc:
        return False, str(exc)


def stop_and_disable_user_service(
    unit: str = "omen-max-45l-lcd.service",
    disable: bool = False,
) -> tuple[bool, str]:
    """Stop (and optionally disable) the user systemd service."""
    args = ["systemctl", "--user", "disable", "--now", unit] if disable else ["systemctl", "--user", "stop", unit]
    try:
        res = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            timeout=10.0,
        )
        if res.returncode == 0:
            return True, (
                "Background service stopped & auto-start disabled."
                if disable
                else "Background service stopped."
            )
        return False, (res.stderr or res.stdout).strip() or f"exit code {res.returncode}"
    except Exception as exc:
        return False, str(exc)


def reload_user_service(unit: str = "omen-max-45l-lcd.service") -> bool:
    """Ask a running user systemd service to reload config immediately via SIGHUP."""
    try:
        res = subprocess.run(
            ["systemctl", "--user", "kill", "-s", "HUP", unit],
            check=False,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        return res.returncode == 0
    except Exception:
        return False


def apply_once(cfg: dict[str, Any], device_path: str | None = None) -> tuple[int, int]:
    """Claim device, apply brightness, and send one rendered frame for cfg."""
    collector = TelemetryCollector()
    metrics = collector.snapshot()
    mode = cfg.get("mode", "dual_temp")
    brightness = 0 if mode == "off" else int(cfg.get("brightness", 80))
    rotation = int(cfg.get("rotation", 0))
    quality = int(cfg.get("jpeg_quality", 90))

    img = render_frame_for_config(cfg, metrics, elapsed=0.0)
    with DeviceLock(blocking=True):
        with OmenLCD(path=device_path, auto_claim=True) as lcd:
            lcd.set_brightness(brightness)
            return lcd.send_image(img, rotate=rotation, quality=quality)


def run_daemon(
    device_path: str | None = None,
    config_path: Path = CONFIG_PATH,
    override_cfg: dict[str, Any] | None = None,
) -> int:
    """Run the continuous LCD rendering daemon with hot-reload & auto-reconnect."""
    stop = False
    reload_requested = True

    def _on_stop(*_args):
        nonlocal stop
        stop = True

    def _on_hup(*_args):
        nonlocal reload_requested
        reload_requested = True

    signal.signal(signal.SIGTERM, _on_stop)
    signal.signal(signal.SIGINT, _on_stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _on_hup)

    collector = TelemetryCollector()
    lcd: OmenLCD | None = None
    lock: DeviceLock | None = None
    cfg: dict[str, Any] = {}
    last_mtime: float = -1.0
    last_brightness: int | None = None
    last_frame_at: float = 0.0
    last_claim_at: float = 0.0
    started = time.monotonic()
    clock_offset = time.time() - started

    # Media caches to avoid re-decoding images/GIFs on every tick
    cached_static_key: tuple[str, str, int, int] | None = None
    cached_static_jpeg: bytes | None = None
    cached_gif_key: tuple[str, str, int, int] | None = None
    cached_gif_frames: list[tuple[bytes, float]] = []
    gif_idx = 0

    def _close_hw():
        nonlocal lcd, lock, last_brightness
        clear_runtime_state()
        if lcd is not None:
            try:
                lcd.close()
            except OSError:
                pass
            lcd = None
        if lock is not None:
            try:
                lock.__exit__(None, None, None)
            except Exception:
                pass
            lock = None
        last_brightness = None

    def _maybe_reload_config() -> bool:
        nonlocal cfg, last_mtime, reload_requested
        if override_cfg is not None:
            if not cfg:
                cfg = dict(override_cfg)
                reload_requested = False
                return True
            return False

        try:
            mtime = config_path.stat().st_mtime if config_path.exists() else 0.0
        except OSError:
            mtime = 0.0

        if reload_requested or mtime != last_mtime:
            cfg = load_config(config_path)
            last_mtime = mtime
            reload_requested = False
            return True
        return False

    try:
        while not stop:
            config_changed = _maybe_reload_config()
            mode = cfg.get("mode", "dual_temp")
            target_brightness = 0 if mode == "off" else int(cfg.get("brightness", 80))
            rotation = int(cfg.get("rotation", 0))
            quality = int(cfg.get("jpeg_quality", 90))
            interval = float(cfg.get("interval", 1.5))
            keepalive = float(cfg.get("keepalive_sec", 20.0))

            try:
                # Detect wake from suspend/hibernate: wall clock jumps relative to monotonic
                cur_offset = time.time() - time.monotonic()
                if abs(cur_offset - clock_offset) > 5.0:
                    clock_offset = cur_offset
                    if lcd is not None:
                        print("omen-lcd: system resume detected; reconnecting LCD", flush=True)
                        _close_hw()
                        time.sleep(1.0)

                if lcd is None:
                    lock = DeviceLock(blocking=True)
                    lock.__enter__()
                    lcd = OmenLCD(path=device_path, auto_claim=False)
                    fw: list[str] = []
                    try:
                        fw = lcd.identify()
                    except Exception:
                        pass
                    lcd.claim()
                    write_runtime_state(lcd.path, fw)
                    last_claim_at = time.monotonic()
                    last_brightness = None
                    last_frame_at = 0.0
                    print(f"omen-lcd: connected to {lcd.path}", flush=True)

                now = time.monotonic()

                # Periodic claim keep-alive (matches OMEN Gaming Hub behavior)
                if now - last_claim_at >= 10.0:
                    lcd.claim()
                    last_claim_at = now

                if last_brightness != target_brightness or config_changed:
                    lcd.set_brightness(target_brightness)
                    last_brightness = target_brightness

                if mode == "off":
                    if config_changed or last_frame_at == 0.0:
                        lcd.clear()
                        last_frame_at = now
                    time.sleep(0.5)
                    continue

                if mode == "image":
                    img_path = cfg.get("image_path", "")
                    fit = cfg.get("image_fit", "cover")
                    key = (img_path, fit, rotation, quality)
                    if cached_static_key != key:
                        if img_path and Path(img_path).expanduser().is_file():
                            im = load_static_image(img_path, fit=fit)
                        else:
                            im = render_frame_for_config(cfg, collector.snapshot(), now - started)
                        cached_static_jpeg = encode_jpeg_frame(im, rotate=rotation, quality=quality)
                        cached_static_key = key
                        last_frame_at = 0.0

                    if cached_static_jpeg is not None and (
                        config_changed or now - last_frame_at >= keepalive
                    ):
                        lcd.send_jpeg(cached_static_jpeg)
                        last_frame_at = time.monotonic()
                    time.sleep(0.4)
                    continue

                if mode == "gif":
                    gif_path = cfg.get("gif_path", "")
                    fit = cfg.get("image_fit", "cover")
                    key = (gif_path, fit, rotation, quality)
                    if cached_gif_key != key:
                        cached_gif_frames = []
                        gif_idx = 0
                        if gif_path and Path(gif_path).expanduser().is_file():
                            raw_frames = load_gif_frames(gif_path, fit=fit)
                            for frame_im, dur in raw_frames:
                                cached_gif_frames.append(
                                    (encode_jpeg_frame(frame_im, rotate=rotation, quality=min(quality, 82)), dur)
                                )
                        cached_gif_key = key

                    if cached_gif_frames:
                        jpeg_bytes, dur = cached_gif_frames[gif_idx % len(cached_gif_frames)]
                        gif_idx = (gif_idx + 1) % len(cached_gif_frames)
                        t0 = time.monotonic()
                        lcd.send_jpeg(jpeg_bytes, inter_chunk_delay=0.0003)
                        last_frame_at = time.monotonic()
                        min_frame_dt = 1.0 / float(cfg.get("gif_max_fps", 12.0))
                        wait_s = max(min_frame_dt, dur) - (time.monotonic() - t0)
                        if wait_s > 0:
                            time.sleep(wait_s)
                    else:
                        if config_changed or now - last_frame_at >= keepalive:
                            im = render_frame_for_config(cfg, collector.snapshot(), now - started)
                            lcd.send_image(im, rotate=rotation, quality=quality)
                            last_frame_at = time.monotonic()
                        time.sleep(0.5)
                    continue

                # Dynamic sensor/clock themes (dual_temp, telemetry, gauges, clock)
                t0 = time.monotonic()
                metrics = collector.snapshot()
                frame_img = render_frame_for_config(cfg, metrics, elapsed=t0 - started)
                lcd.send_image(frame_img, rotate=rotation, quality=quality)
                last_frame_at = time.monotonic()

                # Responsive sleep in 0.25s slices so config edits / SIGTERM react quickly
                target_sleep = max(0.25, interval - (time.monotonic() - t0))
                end_sleep = time.monotonic() + target_sleep
                while not stop and time.monotonic() < end_sleep:
                    if _maybe_reload_config():
                        break
                    time.sleep(min(0.25, max(0.0, end_sleep - time.monotonic())))

            except (OSError, TimeoutError, FileNotFoundError) as exc:
                print(f"omen-lcd: {exc}; retrying in 3s", file=sys.stderr, flush=True)
                _close_hw()
                for _ in range(12):
                    if stop:
                        break
                    time.sleep(0.25)

    finally:
        # Clear display on clean exit so stale readings don't remain frozen on screen
        if lcd is not None:
            try:
                lcd.clear()
            except OSError:
                pass
        _close_hw()

    return 0
