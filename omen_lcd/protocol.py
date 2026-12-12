"""USB HID protocol driver for the HP OMEN AIO CPU Cooler LCD (03f0:7397, 'LCD-PUMP').

Protocol verified against Linux hidraw captures and OMEN Gaming Hub's WitmodHid
helper (OMENLCDDisplayHelper):
  - USB VID 0x03F0 (HP Inc.), PID 0x7397 ('LCD-PUMP'), 2.1" round 480x480 IPS LCD.
  - Exposes two HID interfaces:
      * Interface 0: Boot Mouse (EP 0x83 IN only) — NEVER written to.
      * Interface 1: Vendor HID (Usage Page 0xFF1A, Usage 0x93), EP 0x81 IN (512B),
        EP 0x02 OUT (1024B). Report ID 0x01 = 64B command, Report ID 0x02 = 1024B data.
  - Safety boundary: Only non-destructive query, claim, brightness, and live-frame
    opcodes (0x41, 0x46, 0x6C, 0x6E) are implemented. Firmware-flash opcodes are
    intentionally omitted.
"""

from __future__ import annotations

import errno
import fcntl
import glob
import io
import json
import math
import os
import select
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

VID = 0x03F0
PID = 0x7397
LCD_SIZE = 480

REPORT_CMD_ID = 0x01
REPORT_CMD_LEN = 64

REPORT_DATA_ID = 0x02
REPORT_DATA_LEN = 1024
DATA_HEADER_LEN = 11
CHUNK_PAYLOAD_MAX = REPORT_DATA_LEN - DATA_HEADER_LEN  # 1013 bytes
MAX_JPEG_BYTES = 65535  # Verified safe upper bound for pump MCU JPEG decoder

OP_CLAIM = 0x41
OP_IDENTIFY = 0x46
OP_SETTINGS = 0x6C
OP_FRAME = 0x6E


@dataclass
class DeviceInfo:
    hidraw_path: str
    sysfs_path: str
    hid_name: str
    serial: str
    phys: str
    readable: bool
    writable: bool
    firmware_lines: list[str]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _parse_uevent(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in _read_text(path).splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _interface_has_out_ep02(hid_dev_dir: Path) -> bool:
    """Verify the parent USB interface exposes Interrupt OUT endpoint 0x02."""
    usb_if_dir = hid_dev_dir.parent
    if (usb_if_dir / "ep_02").exists():
        return True
    for ep_addr in usb_if_dir.glob("ep_*/bEndpointAddress"):
        if _read_text(ep_addr).lower() == "02":
            return True
    return False


def discover_lcd_hidraw() -> list[DeviceInfo]:
    """Find all matching HP OMEN 03f0:7397 data hidraw interfaces."""
    want_id = f"{VID:08X}:{PID:08X}"
    found: list[DeviceInfo] = []

    for node_str in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        node_dir = Path(node_str)
        hid_dev = (node_dir / "device").resolve()
        uevent = _parse_uevent(hid_dev / "uevent")
        hid_id = uevent.get("HID_ID", "").upper()
        if want_id not in hid_id:
            continue
        if not _interface_has_out_ep02(hid_dev):
            continue

        dev_path = f"/dev/{node_dir.name}"
        found.append(
            DeviceInfo(
                hidraw_path=dev_path,
                sysfs_path=str(hid_dev),
                hid_name=uevent.get("HID_NAME", ""),
                serial=uevent.get("HID_UNIQ", ""),
                phys=uevent.get("HID_PHYS", ""),
                readable=os.access(dev_path, os.R_OK),
                writable=os.access(dev_path, os.W_OK),
                firmware_lines=[],
            )
        )
    return found


def find_hidraw() -> str:
    """Return the /dev/hidrawN path of the OMEN LCD data interface."""
    devices = discover_lcd_hidraw()
    if not devices:
        raise FileNotFoundError(
            "HP OMEN LCD-PUMP (USB 03f0:7397, data endpoint 0x02) not found."
        )
    return devices[0].hidraw_path


def build_claim_packet() -> bytes:
    """Build 64-byte RID-1 claim / keep-alive handshake packet (op 0x41)."""
    return bytes([REPORT_CMD_ID, OP_CLAIM, 0x00, 0x00, 0x00, 0x01]).ljust(REPORT_CMD_LEN, b"\x00")


def build_identify_packet() -> bytes:
    """Build 64-byte RID-1 device & firmware identify packet (op 0x46)."""
    return bytes([REPORT_CMD_ID, OP_IDENTIFY]).ljust(REPORT_CMD_LEN, b"\x00")


def build_brightness_packet(level: int, fps: int = 25) -> bytes:
    """Build 1024-byte RID-2 display settings packet (op 0x6C).

    Matches OMEN Gaming Hub's Apply_Config frame:
      02 6c 00 00 00 01 00 00 01 00 08 04 <brightness> 00 00 00 00 00 <fps> 00...
    """
    level = max(0, min(100, int(level)))
    fps = max(1, min(60, int(fps)))
    block = bytes([0x04, level, 0x00, 0x00, 0x00, 0x00, 0x00, fps])
    header = (
        bytes([REPORT_DATA_ID, OP_SETTINGS])
        + (1).to_bytes(4, "big")
        + (1).to_bytes(3, "big")
        + len(block).to_bytes(2, "big")
    )
    return (header + block).ljust(REPORT_DATA_LEN, b"\x00")


def build_frame_packets(jpeg_bytes: bytes) -> list[bytes]:
    """Chunk a baseline 480x480 JPEG payload into 1024-byte RID-2 op 0x6E reports."""
    if not jpeg_bytes:
        raise ValueError("JPEG payload must not be empty")
    total_len = len(jpeg_bytes)
    if total_len > MAX_JPEG_BYTES:
        raise ValueError(
            f"JPEG payload ({total_len} bytes) exceeds verified safe limit ({MAX_JPEG_BYTES} bytes)"
        )

    num_chunks = max(1, math.ceil(total_len / CHUNK_PAYLOAD_MAX))
    packets: list[bytes] = []
    for idx in range(num_chunks):
        part = jpeg_bytes[idx * CHUNK_PAYLOAD_MAX : (idx + 1) * CHUNK_PAYLOAD_MAX]
        header = (
            bytes([REPORT_DATA_ID, OP_FRAME])
            + total_len.to_bytes(4, "big")
            + idx.to_bytes(3, "big")
            + len(part).to_bytes(2, "big")
        )
        packets.append((header + part).ljust(REPORT_DATA_LEN, b"\x00"))
    return packets


def encode_jpeg_frame(
    img: Image.Image,
    rotate: int = 0,
    quality: int = 90,
    max_bytes: int = MAX_JPEG_BYTES,
) -> bytes:
    """Convert any PIL Image to a 480x480 baseline JPEG within max_bytes."""
    frame = img.convert("RGB")
    if frame.size != (LCD_SIZE, LCD_SIZE):
        frame = frame.resize((LCD_SIZE, LCD_SIZE), Image.Resampling.LANCZOS)

    rot = int(rotate) % 360
    if rot:
        # Clockwise degrees -> PIL rotates counter-clockwise
        frame = frame.rotate(-rot)

    qualities = [max(40, min(95, int(quality)))]
    for fallback_q in (82, 74, 65, 55, 45, 35):
        if fallback_q < qualities[-1]:
            qualities.append(fallback_q)

    last_data = b""
    for q in qualities:
        buf = io.BytesIO()
        frame.save(buf, format="JPEG", quality=q, progressive=False, subsampling=2)
        last_data = buf.getvalue()
        if len(last_data) <= max_bytes:
            return last_data

    raise ValueError(
        f"Unable to compress 480x480 frame under {max_bytes} bytes (got {len(last_data)} bytes)"
    )


def _lock_path() -> Path:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir and os.path.isdir(runtime_dir):
        return Path(runtime_dir) / "omen-max-45l-lcd.lock"
    return Path(f"/tmp/omen-max-45l-lcd-{os.getuid()}.lock")


def _state_path() -> Path:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir and os.path.isdir(runtime_dir):
        return Path(runtime_dir) / "omen-max-45l-lcd.state.json"
    return Path(f"/tmp/omen-max-45l-lcd-{os.getuid()}.state.json")


def write_runtime_state(hidraw_path: str, firmware_lines: list[str]) -> None:
    """Publish active daemon device metadata so probes never block on DeviceLock."""
    path = _state_path()
    tmp = path.with_suffix(".json.tmp")
    payload = {
        "pid": os.getpid(),
        "hidraw_path": hidraw_path,
        "firmware": list(firmware_lines),
        "updated_at": time.time(),
    }
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def read_runtime_state() -> dict[str, Any] | None:
    """Read active daemon metadata if present."""
    path = _state_path()
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, json.JSONDecodeError):
        pass
    return None


def clear_runtime_state() -> None:
    """Remove runtime state file on daemon shutdown."""
    try:
        _state_path().unlink(missing_ok=True)
    except OSError:
        pass


class DeviceLock:
    """Advisory file lock so CLI, GUI, and systemd service never interleave USB packets."""

    def __init__(self, blocking: bool = True):
        self.blocking = blocking
        self._fd: int | None = None

    def __enter__(self) -> "DeviceLock":
        path = _lock_path()
        self._fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
        flags = fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB)
        fcntl.flock(self._fd, flags)
        return self

    def __exit__(self, *_exc) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


class OmenLCD:
    """High-level interface to the HP OMEN AIO LCD-PUMP HID data interface."""

    def __init__(self, path: str | None = None, auto_claim: bool = False):
        self.path = path or find_hidraw()
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
        except PermissionError as exc:
            raise PermissionError(
                f"Permission denied opening {self.path}. "
                "Install udev rules via 'sudo ./install.sh' (or run with sudo)."
            ) from exc
        if auto_claim:
            self.claim()

    def close(self) -> None:
        if getattr(self, "fd", None) is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def __enter__(self) -> "OmenLCD":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _write_exact(self, packet: bytes, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        view = memoryview(packet)
        written = 0
        while written < len(packet):
            try:
                n = os.write(self.fd, view[written:])
                if n <= 0:
                    raise OSError(errno.EIO, "Zero-byte HID report write")
                written += n
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out writing HID report to {self.path}")
                select.select([], [self.fd], [], min(0.05, remaining))

    def drain(self, timeout: float = 0.0, gap: float = 0.05, max_reads: int = 64) -> list[bytes]:
        replies: list[bytes] = []
        wait = timeout
        for _ in range(max_reads):
            ready, _, _ = select.select([self.fd], [], [], wait)
            if not ready:
                break
            try:
                data = os.read(self.fd, 2048)
            except BlockingIOError:
                break
            if not data:
                break
            replies.append(data)
            wait = gap
        return replies

    def claim(self) -> list[bytes]:
        """Send op 0x41 claim/keep-alive handshake."""
        self.drain()
        self._write_exact(build_claim_packet())
        return self.drain(timeout=0.25, gap=0.05)

    def identify(self) -> list[str]:
        """Send op 0x46 and decode firmware/build ASCII strings."""
        self.drain()
        self._write_exact(build_identify_packet())
        replies = self.drain(timeout=0.8, gap=0.35)
        lines: list[str] = []
        for rep in replies:
            if len(rep) > 6 and rep[0] == REPORT_CMD_ID and rep[1] == OP_IDENTIFY:
                text = rep[6:].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
                if text:
                    lines.append(text)
        return lines

    def set_brightness(self, level: int, fps: int = 25) -> list[bytes]:
        """Set display backlight brightness (0-100; 0 = dark)."""
        self.drain()
        self._write_exact(build_brightness_packet(level=level, fps=fps))
        return self.drain(timeout=0.25, gap=0.05)

    def send_jpeg(self, jpeg_bytes: bytes, inter_chunk_delay: float = 0.0005) -> int:
        """Send a pre-encoded baseline JPEG frame over op 0x6E."""
        packets = build_frame_packets(jpeg_bytes)
        for pkt in packets:
            self._write_exact(pkt)
            if inter_chunk_delay > 0:
                time.sleep(inter_chunk_delay)
        self.drain()
        return len(packets)

    def send_image(
        self,
        img: Image.Image,
        rotate: int = 0,
        quality: int = 90,
        inter_chunk_delay: float = 0.0005,
    ) -> tuple[int, int]:
        """Encode and transmit a PIL Image to the LCD. Returns (jpeg_bytes, num_packets)."""
        jpeg = encode_jpeg_frame(img, rotate=rotate, quality=quality)
        n_pkts = self.send_jpeg(jpeg, inter_chunk_delay=inter_chunk_delay)
        return len(jpeg), n_pkts

    def clear(self) -> None:
        """Send a solid black 480x480 frame so stale readings are never left on screen."""
        self.send_image(Image.new("RGB", (LCD_SIZE, LCD_SIZE), (0, 0, 0)), rotate=0, quality=60)


def probe_hardware() -> dict[str, Any]:
    """Read-only probe of HP OMEN LCD hardware, permissions, and firmware identity.

    Uses a non-blocking DeviceLock so probing (from CLI or GUI) never deadlocks
    while the background systemd daemon holds the HID device open.
    """
    devices = discover_lcd_hidraw()
    results: list[dict[str, Any]] = []
    for dev in devices:
        fw: list[str] = []
        error: str | None = None
        in_use_by_daemon = False
        if dev.readable and dev.writable:
            try:
                with DeviceLock(blocking=False):
                    with OmenLCD(dev.hidraw_path, auto_claim=False) as lcd:
                        fw = lcd.identify()
            except BlockingIOError:
                in_use_by_daemon = True
                state = read_runtime_state()
                if state and state.get("hidraw_path") == dev.hidraw_path:
                    fw = list(state.get("firmware") or [])
            except Exception as exc:
                error = str(exc)
        else:
            error = "Permission denied (install udev rules with 'sudo ./install.sh')"

        results.append(
            {
                "hidraw_path": dev.hidraw_path,
                "hid_name": dev.hid_name,
                "vid_pid": f"{VID:04x}:{PID:04x}",
                "serial": dev.serial,
                "phys": dev.phys,
                "readable": dev.readable,
                "writable": dev.writable,
                "in_use_by_daemon": in_use_by_daemon,
                "firmware": fw,
                "error": error,
            }
        )
    return {"found": bool(results), "devices": results}
