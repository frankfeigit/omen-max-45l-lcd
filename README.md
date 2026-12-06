# HP OMEN MAX 45L (GT23-0xxx) CPU Cooler LCD Controller for Ubuntu Linux

Native Ubuntu Linux driver, CLI, GNOME/GTK4 desktop GUI, and systemd background service for the 2.1" round 480×480 IPS LCD screen on the **HP OMEN AIO liquid cooler** (`USB 03f0:7397`, `LCD-PUMP`).

Built specifically for **Ubuntu 26.04 LTS** on the **HP OMEN MAX 45L (GT23-0xxx, AMD Ryzen 7 9800X3D + NVIDIA GeForce RTX 5090)**, with full compatibility for generic Intel/AMD CPUs and NVIDIA/AMD GPUs. Uses Ubuntu's system Python 3, Pillow, NVML (`libnvidia-ml.so.1`), and native GTK4 + Libadwaita — zero `pip` packages required.

---

## Hardware & Protocol Architecture

- **USB Identity**: `03f0:7397` (`HP, Inc LCD-PUMP`, Witmod HID LCD controller).
- **Dual HID Interfaces**:
  - **Interface 0**: Boot Mouse (`EP 0x83` IN only) — strictly ignored and never written to.
  - **Interface 1**: Vendor HID (`Usage Page 0xFF1A`, `Usage 0x93`, `EP 0x81` IN 512B, `EP 0x02` OUT 1024B) — auto-detected dynamically via `/sys/class/hidraw/*/device` + `ep_02` check.
- **Verified Safe Opcodes** (non-destructive query & live display only; flash-write opcodes are intentionally omitted):
  - `0x41` (RID `0x01`, 64B): Claim / keep-alive handshake.
  - `0x46` (RID `0x01`, 64B): Firmware & build timestamp identification.
  - `0x6C` (RID `0x02`, 1024B): Backlight brightness (`0–100`) and FPS config (`0x19` = 25).
  - `0x6E` (RID `0x02`, 1024B chunks): Live 480×480 baseline JPEG frame stream (`11`-byte big-endian header + up to `1013` bytes payload per packet, clamped safely under `65535` bytes).

---

## Features

- **4 Built-in Live Themes**:
  - `dual_temp` — High-contrast conic gradient ring with large CPU & GPU temperatures and load %.
  - `telemetry` — OMEN System Monitor with animated sweep ring, CPU/GPU temps, loads, watts, RAM & VRAM bars, and fan RPM.
  - `gauges` — Side-by-side circular arc thermal gauges with automatic warm/hot color ramp + clock & RAM.
  - `clock` — Bold digital clock with second-hand progress ring, date, and compact CPU/GPU temp strip.
- **Custom Media**: Display static images (`PNG`, `JPG`, `WEBP`, `BMP`) or looping **Animated GIFs** with `cover` (fill circle) or `contain` (letterbox) scaling.
- **Hardware Telemetry**: Native AMD `k10temp` (`Tctl`/`Tdie`/`Tccd1`), `zenpower`, Intel `coretemp`, zero-overhead NVIDIA NVML (`ctypes`), AMD GPU fallback, `/proc/meminfo`, and hwmon fans.
- **Native GNOME Desktop App (`omen-lcd gui`)**: Live circular 480×480 preview, preset accent swatches, custom gradient color pickers, brightness slider, 0°/90°/180°/270° rotation, file pickers, and one-click systemd service toggle.
- **Clean Shutdown & Auto-Reconnect**: Daemon automatically reconnects after USB suspend/resume, hot-reloads config changes via `SIGHUP`, and sends a blank black frame on stop so stale temperatures never stay frozen on screen.

---

## Installation

```bash
cd /home/fei/Projects/omen-max-45l-lcd
sudo bash install.sh
```

No reboot is required — `udevadm trigger` grants immediate access to `/dev/hidraw*` for your user.

Enable automatic live monitoring on login:
```bash
systemctl --user daemon-reload
systemctl --user enable --now omen-max-45l-lcd.service
```

---

## Usage

### Desktop GUI (GNOME / Wayland)
Open **OMEN MAX 45L LCD Control** from Ubuntu Applications, or run:
```bash
omen-lcd gui
```

### Command Line (`omen-lcd`)
```bash
# Inspect LCD hardware, firmware, permissions, and live sensors
omen-lcd probe

# Switch display themes & accent presets (omen, cyber, cyan, emerald, amber, purple, ice, white)
omen-lcd mode dual_temp --accent omen --brightness 80
omen-lcd mode telemetry --accent cyan
omen-lcd mode gauges --unit C
omen-lcd mode clock

# Display a custom image or animated GIF
omen-lcd image ~/Pictures/logo.png --fit cover
omen-lcd gif ~/Pictures/animation.gif --max-fps 12

# Adjust brightness (0-100) or rotation (0, 90, 180, 270)
omen-lcd brightness 70
omen-lcd rotate 0

# Turn the screen off
omen-lcd off

# Render a 480x480 preview PNG without touching hardware
omen-lcd preview /tmp/preview.png --theme telemetry --round-mask
```

---

## Credits & References

Protocol documentation informed by community reverse-engineering of the HP OMEN AIO LCD-PUMP (`03f0:7397`):
- [`elladann/omen-lcd`](https://github.com/elladann/omen-lcd)
- [`Xedecimal/omen-led-lcd`](https://github.com/Xedecimal/omen-led-lcd)
