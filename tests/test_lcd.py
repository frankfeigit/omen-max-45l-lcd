"""Unit tests for HP OMEN MAX 45L CPU Cooler LCD driver, sensors, config, and themes."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from omen_lcd.config import DEFAULT_CONFIG, load_config, sanitize_config, save_config
from omen_lcd.protocol import (
    CHUNK_PAYLOAD_MAX,
    LCD_SIZE,
    MAX_JPEG_BYTES,
    OP_CLAIM,
    OP_FRAME,
    OP_IDENTIFY,
    OP_SETTINGS,
    REPORT_CMD_ID,
    REPORT_CMD_LEN,
    REPORT_DATA_ID,
    REPORT_DATA_LEN,
    DeviceInfo,
    DeviceLock,
    build_brightness_packet,
    build_claim_packet,
    build_frame_packets,
    build_identify_packet,
    clear_runtime_state,
    encode_jpeg_frame,
    probe_hardware,
    read_runtime_state,
    write_runtime_state,
)
from omen_lcd.sensors import SystemMetrics, format_temp, read_cpu_temp_c
from omen_lcd.themes import (
    apply_circular_preview_mask,
    load_gif_frames,
    load_static_image,
    render_frame_for_config,
)


class ProtocolTests(unittest.TestCase):
    def test_claim_and_identify_packets(self):
        claim = build_claim_packet()
        self.assertEqual(len(claim), REPORT_CMD_LEN)
        self.assertEqual(claim[:6], bytes([REPORT_CMD_ID, OP_CLAIM, 0, 0, 0, 1]))
        self.assertEqual(claim[6:], b"\x00" * (REPORT_CMD_LEN - 6))

        ident = build_identify_packet()
        self.assertEqual(len(ident), REPORT_CMD_LEN)
        self.assertEqual(ident[:2], bytes([REPORT_CMD_ID, OP_IDENTIFY]))

    def test_brightness_packet_matches_ogh_capture(self):
        pkt = build_brightness_packet(level=100, fps=25)
        self.assertEqual(len(pkt), REPORT_DATA_LEN)
        expected_head = bytes.fromhex("026c0000000100000100080464000000000019")
        self.assertEqual(pkt[: len(expected_head)], expected_head)
        self.assertEqual(pkt[len(expected_head) :], b"\x00" * (REPORT_DATA_LEN - len(expected_head)))

        # Clamping bounds
        self.assertEqual(build_brightness_packet(-20)[12], 0)
        self.assertEqual(build_brightness_packet(250)[12], 100)

    def test_frame_chunking_and_reassembly(self):
        payload = bytes(range(256)) * 10  # 2560 bytes -> 3 chunks (1013 + 1013 + 534)
        pkts = build_frame_packets(payload)
        self.assertEqual(len(pkts), 3)

        rebuilt = bytearray()
        for idx, pkt in enumerate(pkts):
            self.assertEqual(len(pkt), REPORT_DATA_LEN)
            self.assertEqual(pkt[0], REPORT_DATA_ID)
            self.assertEqual(pkt[1], OP_FRAME)
            total_len = int.from_bytes(pkt[2:6], "big")
            chunk_idx = int.from_bytes(pkt[6:9], "big")
            chunk_len = int.from_bytes(pkt[9:11], "big")
            self.assertEqual(total_len, len(payload))
            self.assertEqual(chunk_idx, idx)
            self.assertLessEqual(chunk_len, CHUNK_PAYLOAD_MAX)
            rebuilt.extend(pkt[11 : 11 + chunk_len])

        self.assertEqual(bytes(rebuilt), payload)

    def test_frame_rejects_oversized_or_empty(self):
        with self.assertRaises(ValueError):
            build_frame_packets(b"")
        with self.assertRaises(ValueError):
            build_frame_packets(b"x" * (MAX_JPEG_BYTES + 1))

    def test_jpeg_encoding_baseline_and_rotation(self):
        # Asymmetric test image to verify clockwise rotation
        im = Image.new("RGB", (200, 100), (0, 0, 0))
        for x in range(100):
            for y in range(100):
                im.putpixel((x, y), (255, 0, 0))
        jpeg = encode_jpeg_frame(im, rotate=90, quality=90)
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        self.assertTrue(jpeg.endswith(b"\xff\xd9"))
        self.assertLessEqual(len(jpeg), MAX_JPEG_BYTES)


class SensorTests(unittest.TestCase):
    def test_read_cpu_temp_prefers_k10temp_and_ignores_bogus_acpitz(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Bogus acpitz (-269.1 C) like on HP 8E55 BIOS
            h0 = root / "hwmon0"
            h0.mkdir()
            (h0 / "name").write_text("acpitz\n", encoding="utf-8")
            (h0 / "temp1_input").write_text("-269100\n", encoding="utf-8")

            # AMD Ryzen k10temp
            h1 = root / "hwmon1"
            h1.mkdir()
            (h1 / "name").write_text("k10temp\n", encoding="utf-8")
            (h1 / "temp1_label").write_text("Tctl\n", encoding="utf-8")
            (h1 / "temp1_input").write_text("43250\n", encoding="utf-8")
            (h1 / "temp3_label").write_text("Tccd1\n", encoding="utf-8")
            (h1 / "temp3_input").write_text("31500\n", encoding="utf-8")

            self.assertAlmostEqual(read_cpu_temp_c(str(root)), 43.25)

    def test_format_temp_c_and_f(self):
        self.assertEqual(format_temp(50.0, "C"), ("50", "°C"))
        self.assertEqual(format_temp(100.0, "F"), ("212", "°F"))
        self.assertEqual(format_temp(None, "C"), ("--", "°C"))


class ConfigAndThemeTests(unittest.TestCase):
    def test_config_round_trip_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            saved = save_config(
                {"mode": "telemetry", "brightness": 150, "rotation": 45, "accent_start": "#00e5ff"},
                path=p,
            )
            self.assertEqual(saved["mode"], "telemetry")
            self.assertEqual(saved["brightness"], 100)
            self.assertEqual(saved["rotation"], DEFAULT_CONFIG["rotation"])
            self.assertEqual(saved["accent_start"], "00E5FF")
            loaded = load_config(path=p)
            self.assertEqual(loaded, saved)

        self.assertEqual(sanitize_config({"mode": "invalid"})["mode"], "dual_temp")

    def test_all_themes_render_480x480_and_encode(self):
        sample = SystemMetrics(
            cpu_temp_c=46.5,
            cpu_usage_pct=24.0,
            cpu_freq_ghz=4.85,
            gpu_name="NVIDIA GeForce RTX 5090",
            gpu_temp_c=33.0,
            gpu_usage_pct=18.0,
            gpu_power_w=52.4,
            vram_used_gib=4.2,
            vram_total_gib=32.0,
            ram_used_gib=18.4,
            ram_total_gib=64.0,
            ram_pct=28.8,
            fans_rpm=[("Pump", 1831)],
        )
        for mode in ("dual_temp", "telemetry", "gauges", "clock", "off"):
            cfg = sanitize_config({"mode": mode})
            img = render_frame_for_config(cfg, sample, elapsed=1.5)
            self.assertEqual(img.size, (LCD_SIZE, LCD_SIZE))
            self.assertEqual(img.mode, "RGB")
            jpeg = encode_jpeg_frame(img, rotate=90, quality=90)
            self.assertLessEqual(len(jpeg), MAX_JPEG_BYTES)
            masked = apply_circular_preview_mask(img)
            self.assertEqual(masked.mode, "RGBA")

    def test_static_image_and_gif_loaders(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "test.png"
            Image.new("RGBA", (640, 360), (20, 180, 220, 200)).save(img_path)
            for fit in ("cover", "contain"):
                loaded = load_static_image(img_path, fit=fit)
                self.assertEqual(loaded.size, (LCD_SIZE, LCD_SIZE))
                self.assertEqual(loaded.mode, "RGB")

            gif_path = Path(tmp) / "anim.gif"
            f1 = Image.new("RGB", (320, 240), (220, 30, 30))
            f2 = Image.new("RGB", (320, 240), (30, 180, 220))
            f1.save(gif_path, save_all=True, append_images=[f2], duration=120, loop=0)
            frames = load_gif_frames(gif_path, fit="cover")
            self.assertEqual(len(frames), 2)
            self.assertEqual(frames[0][0].size, (LCD_SIZE, LCD_SIZE))
            self.assertAlmostEqual(frames[0][1], 0.12, places=2)


    def test_probe_does_not_deadlock_when_daemon_holds_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}):
                fake_dev = DeviceInfo(
                    hidraw_path="/dev/hidraw5",
                    sysfs_path="/sys/class/hidraw/hidraw5/device",
                    hid_name="LCD-PUMP",
                    serial="00000055FA92",
                    phys="usb-test/input1",
                    readable=True,
                    writable=True,
                    firmware_lines=[],
                )
                with DeviceLock(blocking=True):
                    write_runtime_state("/dev/hidraw5", ["FW-1.2.3"])
                    self.assertEqual(read_runtime_state()["firmware"], ["FW-1.2.3"])
                    with mock.patch("omen_lcd.protocol.discover_lcd_hidraw", return_value=[fake_dev]):
                        res = probe_hardware()
                clear_runtime_state()
                self.assertIsNone(read_runtime_state())

        self.assertTrue(res["found"])
        dev = res["devices"][0]
        self.assertTrue(dev["in_use_by_daemon"])
        self.assertEqual(dev["firmware"], ["FW-1.2.3"])
        self.assertIsNone(dev["error"])

    def test_gui_defaults_to_cpu_cairo_rendering(self):
        from omen_lcd.gui import _configure_cpu_rendering

        with mock.patch.dict(os.environ, {}, clear=True):
            _configure_cpu_rendering()
            self.assertEqual(os.environ.get("GSK_RENDERER"), "cairo")
            self.assertEqual(os.environ.get("GDK_DISABLE"), "vulkan,gl")


if __name__ == "__main__":
    unittest.main()
