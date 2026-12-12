"""System hardware telemetry collector for Ubuntu Linux (AMD/Intel CPU + NVIDIA/AMD GPU).

Optimized for HP OMEN MAX 45L (AMD Ryzen 7 9800X3D via k10temp + NVIDIA RTX 5090 via NVML),
while supporting generic Intel coretemp, AMD GPUs, RAM, and hwmon fans with zero subprocess
overhead during steady-state polling.
"""

from __future__ import annotations

import ctypes
import glob
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class SystemMetrics:
    cpu_temp_c: float | None
    cpu_usage_pct: float | None
    cpu_freq_ghz: float | None
    gpu_name: str | None
    gpu_temp_c: float | None
    gpu_usage_pct: float | None
    gpu_power_w: float | None
    vram_used_gib: float | None
    vram_total_gib: float | None
    ram_used_gib: float | None
    ram_total_gib: float | None
    ram_pct: float | None
    fans_rpm: list[tuple[str, int]]


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


class NvidiaTelemetry:
    """Zero-overhead NVML reader via libnvidia-ml.so.1, with nvidia-smi fallback."""

    def __init__(self) -> None:
        self._lib = None
        self._handle = None
        self._name: str | None = None
        self._last_init_attempt: float = 0.0
        self._init_nvml()

    def _init_nvml(self) -> None:
        self._last_init_attempt = time.monotonic()
        for soname in ("libnvidia-ml.so.1", "libnvidia-ml.so"):
            try:
                lib = ctypes.CDLL(soname)
            except OSError:
                continue
            try:
                if lib.nvmlInit_v2() != 0:
                    continue
                handle = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
                    continue
                self._lib = lib
                self._handle = handle
                buf = ctypes.create_string_buffer(96)
                if lib.nvmlDeviceGetName(handle, buf, 96) == 0:
                    self._name = buf.value.decode("utf-8", errors="replace").strip()
                return
            except Exception:
                continue

    def read(
        self,
    ) -> tuple[str | None, float | None, float | None, float | None, float | None, float | None]:
        """Return (name, temp_c, usage_pct, power_w, vram_used_gib, vram_total_gib)."""
        if self._lib is None and (time.monotonic() - self._last_init_attempt) >= 15.0:
            self._init_nvml()
        if self._lib is not None and self._handle is not None:
            temp_c: float | None = None
            usage_pct: float | None = None
            power_w: float | None = None
            vram_used: float | None = None
            vram_total: float | None = None

            t = ctypes.c_uint()
            if self._lib.nvmlDeviceGetTemperature(self._handle, 0, ctypes.byref(t)) == 0:
                temp_c = float(t.value)

            util = _NvmlUtilization()
            if self._lib.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(util)) == 0:
                usage_pct = float(util.gpu)

            pw = ctypes.c_uint()
            try:
                if self._lib.nvmlDeviceGetPowerUsage(self._handle, ctypes.byref(pw)) == 0:
                    power_w = pw.value / 1000.0
            except AttributeError:
                pass

            mem = _NvmlMemory()
            if self._lib.nvmlDeviceGetMemoryInfo(self._handle, ctypes.byref(mem)) == 0:
                vram_used = mem.used / (1024.0**3)
                vram_total = mem.total / (1024.0**3)

            return self._name, temp_c, usage_pct, power_w, vram_used, vram_total

        return self._read_nvidia_smi_fallback()

    @staticmethod
    def _read_nvidia_smi_fallback():
        try:
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=name,temperature.gpu,utilization.gpu,power.draw,memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
            ).strip()
            if not out:
                return None, None, None, None, None, None
            parts = [p.strip() for p in out.splitlines()[0].split(",")]
            if len(parts) < 6:
                return None, None, None, None, None, None

            def _flt(s: str) -> float | None:
                try:
                    return float(s)
                except ValueError:
                    return None

            mem_u = _flt(parts[4])
            mem_t = _flt(parts[5])
            return (
                parts[0],
                _flt(parts[1]),
                _flt(parts[2]),
                _flt(parts[3]),
                mem_u / 1024.0 if mem_u is not None else None,
                mem_t / 1024.0 if mem_t is not None else None,
            )
        except Exception:
            return None, None, None, None, None, None


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _read_str(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def read_cpu_temp_c(hwmon_root: str = "/sys/class/hwmon") -> float | None:
    """Read CPU package/die temperature from Linux hwmon (AMD k10temp/zenpower & Intel coretemp)."""
    # Priority order: AMD Ryzen (k10temp / zenpower), Intel (coretemp), generic CPU thermal
    priorities: list[tuple[str, tuple[str, ...]]] = [
        ("k10temp", ("Tctl", "Tdie", "Tccd1")),
        ("zenpower", ("Tctl", "Tdie", "Tccd1")),
        ("coretemp", ("Package id 0", "Package")),
        ("cpu_thermal", ("",)),
        ("x86_pkg_temp", ("",)),
    ]

    hwmon_dirs: dict[str, list[Path]] = {}
    for name_file in sorted(glob.glob(f"{hwmon_root}/hwmon*/name")):
        driver = _read_str(Path(name_file))
        hwmon_dirs.setdefault(driver, []).append(Path(name_file).parent)

    for driver, preferred_labels in priorities:
        for d in hwmon_dirs.get(driver, []):
            temp_inputs = sorted(d.glob("temp*_input"))
            # First pass: preferred labels in priority order
            for want in preferred_labels:
                for inp in temp_inputs:
                    lbl_file = inp.with_name(inp.name.replace("_input", "_label"))
                    lbl = _read_str(lbl_file)
                    if not want or lbl == want or lbl.startswith(want):
                        milli = _read_int(inp)
                        if milli is not None:
                            c = milli / 1000.0
                            if 0.0 < c < 130.0:
                                return c
            # Second pass: any sane temp input on this CPU sensor
            for inp in temp_inputs:
                milli = _read_int(inp)
                if milli is not None:
                    c = milli / 1000.0
                    if 0.0 < c < 130.0:
                        return c
    return None


def read_cpu_freq_ghz() -> float | None:
    """Return average active CPU frequency in GHz."""
    freqs: list[int] = []
    for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        val = _read_int(Path(path))
        if val and val > 0:
            freqs.append(val)
    if freqs:
        return (sum(freqs) / len(freqs)) / 1_000_000.0
    return None


def read_ram_gib() -> tuple[float | None, float | None, float | None]:
    """Read (used_gib, total_gib, percent) from /proc/meminfo."""
    try:
        info: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2:
                info[parts[0].rstrip(":")] = int(parts[1])
        total_kb = info.get("MemTotal")
        avail_kb = info.get("MemAvailable")
        if total_kb and avail_kb is not None and total_kb > 0:
            used_kb = max(0, total_kb - avail_kb)
            total_gib = total_kb / (1024.0 * 1024.0)
            used_gib = used_kb / (1024.0 * 1024.0)
            pct = 100.0 * used_kb / total_kb
            return used_gib, total_gib, pct
    except OSError:
        pass
    return None, None, None


def read_fans_rpm(hwmon_root: str = "/sys/class/hwmon") -> list[tuple[str, int]]:
    """Read active non-zero fan RPM sensors from Linux hwmon."""
    fans: list[tuple[str, int]] = []
    for d_str in sorted(glob.glob(f"{hwmon_root}/hwmon*")):
        d = Path(d_str)
        driver = _read_str(d / "name")
        for fan_inp in sorted(d.glob("fan*_input")):
            rpm = _read_int(fan_inp)
            if rpm is None or rpm <= 0:
                continue
            lbl = _read_str(fan_inp.with_name(fan_inp.name.replace("_input", "_label")))
            if not lbl:
                idx = fan_inp.name.replace("fan", "").replace("_input", "")
                lbl = f"{driver} #{idx}" if driver else f"Fan {idx}"
            fans.append((lbl, rpm))
    return fans


def read_amd_gpu_temp_c(hwmon_root: str = "/sys/class/hwmon") -> float | None:
    """Fallback GPU temp reader for systems without an NVIDIA discrete GPU."""
    for name_file in sorted(glob.glob(f"{hwmon_root}/hwmon*/name")):
        if _read_str(Path(name_file)) != "amdgpu":
            continue
        d = Path(name_file).parent
        for inp in sorted(d.glob("temp*_input")):
            milli = _read_int(inp)
            if milli is not None:
                c = milli / 1000.0
                if 0.0 < c < 130.0:
                    return c
    return None


class TelemetryCollector:
    """Stateful collector for smooth non-blocking CPU usage + hardware sensors."""

    def __init__(self) -> None:
        self._gpu = NvidiaTelemetry()
        self._prev_cpu = self._read_proc_stat()

    @staticmethod
    def _read_proc_stat() -> tuple[int, int] | None:
        try:
            line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
            vals = [int(x) for x in line.split()[1:9]]
            total = sum(vals)
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            return total, idle
        except (OSError, ValueError, IndexError):
            return None

    def _cpu_usage_pct(self) -> float | None:
        cur = self._read_proc_stat()
        if cur is None:
            return None
        prev = self._prev_cpu
        if prev is not None and (cur[0] - prev[0]) < 8:
            time.sleep(0.08)
            cur = self._read_proc_stat() or cur
        self._prev_cpu = cur
        if prev is None:
            return 0.0
        dt = cur[0] - prev[0]
        di = cur[1] - prev[1]
        if dt <= 0:
            return 0.0
        return max(0.0, min(100.0, 100.0 * (dt - di) / dt))

    def snapshot(self) -> SystemMetrics:
        cpu_temp = read_cpu_temp_c()
        cpu_usage = self._cpu_usage_pct()
        cpu_freq = read_cpu_freq_ghz()

        gpu_name, gpu_temp, gpu_usage, gpu_power, vram_used, vram_total = self._gpu.read()
        if gpu_temp is None:
            gpu_temp = read_amd_gpu_temp_c()
            if gpu_temp is not None and gpu_name is None:
                gpu_name = "AMD GPU"

        ram_used, ram_total, ram_pct = read_ram_gib()
        fans = read_fans_rpm()

        return SystemMetrics(
            cpu_temp_c=cpu_temp,
            cpu_usage_pct=cpu_usage,
            cpu_freq_ghz=cpu_freq,
            gpu_name=gpu_name,
            gpu_temp_c=gpu_temp,
            gpu_usage_pct=gpu_usage,
            gpu_power_w=gpu_power,
            vram_used_gib=vram_used,
            vram_total_gib=vram_total,
            ram_used_gib=ram_used,
            ram_total_gib=ram_total,
            ram_pct=ram_pct,
            fans_rpm=fans,
        )


def format_temp(temp_c: float | None, unit: str = "C") -> tuple[str, str]:
    """Format temperature value and unit symbol."""
    u = "°F" if str(unit).upper() == "F" else "°C"
    if temp_c is None:
        return "--", u
    val = (temp_c * 9.0 / 5.0 + 32.0) if u == "°F" else temp_c
    return f"{val:.0f}", u
