"""Honest hardware discovery for EVE (Windows / Android / Linux).

Standard library only: ``platform``, ``os``, ``shutil``, ``/proc`` and
``/sys`` on Linux/Android, guarded ``ctypes`` WinAPI calls on Windows,
and guarded ``subprocess`` calls (PowerShell/WMIC on Windows, ``getprop``
on Android, ``lspci``/``nvidia-smi`` on Linux) with hard timeouts.

Honesty contract — the whole point of this module:

- A field that cannot be measured on this machine is ``None`` and the
  section's ``unavailable`` dict explains *why* (``field -> reason``).
- Nothing is guessed, defaulted, or filled from a "typical" value.
  Derived values (used RAM, memory pressure, GPU integrated/discrete
  classification) say so in ``sources``/``notes`` and name their inputs.
- An empty GPU list does **not** mean "no GPU": ``detection_status``
  distinguishes ``"detected"``, ``"none_detected"`` (an authoritative
  enumeration really returned nothing) and ``"unavailable"`` (we could
  not enumerate at all).
- Library presence is not device support: CUDA/Vulkan report
  ``available=None`` when only a library was found but no usable device
  was verified.
- Storage speed is opt-in and bounded (small temp file, always deleted);
  by default it is ``None`` with the reason "not measured".

Every section is a plain JSON-serializable dict.  ``discover_hardware()``
never raises: a failing probe degrades to ``None`` + reason.

Testability: ``HardwareDiscovery`` accepts an injected ``system``,
``proc_root``/``sys_root`` (simulated Linux/Android filesystems) and a
``runner`` callable (simulated PowerShell/getprop output).  Simulated
inputs must be labelled as such by the caller; this module never
fabricates a reading on its own.
"""

from __future__ import annotations

import ctypes.util
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
_MAX_STORAGE_SPEED_BYTES = 16 * 1024 * 1024
_MAX_CPU_SAMPLE_SECONDS = 1.0

_PCI_VENDORS = {
    "0x10de": "NVIDIA", "0x1002": "AMD", "0x8086": "Intel",
    "0x5143": "Qualcomm", "0x13b5": "ARM", "0x1010": "Imagination",
    "0x1a03": "ASPEED", "0x15ad": "VMware", "0x1234": "QEMU",
    "0x1af4": "Red Hat (virtio)", "0x1414": "Microsoft",
}
_ARM_IMPLEMENTERS = {
    "0x41": "ARM", "0x42": "Broadcom", "0x43": "Cavium",
    "0x44": "DEC", "0x46": "Fujitsu", "0x48": "HiSilicon",
    "0x49": "Infineon", "0x4d": "Motorola/Freescale", "0x4e": "NVIDIA",
    "0x50": "APM", "0x51": "Qualcomm", "0x53": "Samsung",
    "0x56": "Marvell", "0x61": "Apple", "0x66": "Faraday",
    "0x69": "Intel", "0x70": "Phytium", "0xc0": "Ampere",
}
# flag/feature name -> friendly instruction-set label
_X86_INSTRUCTIONS = [
    ("sse", "SSE"), ("sse2", "SSE2"), ("pni", "SSE3"), ("ssse3", "SSSE3"),
    ("sse4_1", "SSE4.1"), ("sse4_2", "SSE4.2"), ("avx", "AVX"),
    ("avx2", "AVX2"), ("avx512f", "AVX-512F"), ("fma", "FMA"),
    ("aes", "AES-NI"), ("sha_ni", "SHA"), ("avx_vnni", "AVX-VNNI"),
    ("amx_tile", "AMX"),
]
_ARM_INSTRUCTIONS = [
    ("asimd", "NEON"), ("sve", "SVE"), ("sve2", "SVE2"), ("aes", "AES"),
    ("sha1", "SHA1"), ("sha2", "SHA2"), ("crc32", "CRC32"),
    ("atomics", "LSE atomics"), ("fp16", "FP16"), ("i8mm", "I8MM"),
    ("bf16", "BF16"),
]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _section(fields: dict) -> dict:
    section = dict(fields)
    section["unavailable"] = {}
    section["sources"] = {}
    return section


def _unavailable(section: dict, field: str, reason: str) -> None:
    section[field] = None
    section["unavailable"][field] = reason


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return int(text.strip().split()[0], 0)
    except (ValueError, IndexError):
        return None


def _default_runner(argv: list[str], timeout: float):
    """Run a fixed, internal command. No shell, hard timeout."""
    if shutil.which(argv[0]) is None:
        return None
    try:
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _runner_stdout(runner, argv: list[str], timeout: float) -> str | None:
    """Normalise a runner result (CompletedProcess-like or str) to stdout."""
    try:
        result = runner(argv, timeout)
    except Exception:
        return None
    if result is None:
        return None
    if isinstance(result, str):
        return result or None
    if getattr(result, "returncode", 1) != 0:
        return None
    out = getattr(result, "stdout", None)
    return out if out else None


# ---------------------------------------------------------------------------
# Pure parsers (unit-testable with clearly-labelled simulated input)
# ---------------------------------------------------------------------------

def parse_cpuinfo(text: str) -> list[dict]:
    """Parse /proc/cpuinfo into one dict per processor block."""
    blocks: list[dict] = []
    current: dict = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        if ":" in line:
            key, _, value = line.partition(":")
            current[key.strip().lower()] = value.strip()
    if current:
        blocks.append(current)
    # ARM cpuinfo often appends a trailing Hardware/Model block with no
    # "processor" key; keep it — callers use it for model/vendor.
    return blocks


def parse_meminfo(text: str) -> dict[str, int]:
    """Parse /proc/meminfo into {field: bytes} (kB fields converted)."""
    result: dict[str, int] = {}
    for line in text.splitlines():
        match = re.match(r"^(\w+):\s+(\d+)\s*(kB)?", line)
        if match:
            value = int(match.group(2))
            result[match.group(1)] = value * 1024 if match.group(3) else value
    return result


def parse_mounts(text: str) -> list[dict]:
    """Parse /proc/mounts (octal escapes in paths decoded)."""
    mounts = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        decode = lambda s: re.sub(r"\\([0-7]{3})",
                                  lambda m: chr(int(m.group(1), 8)), s)
        mounts.append({"device": decode(parts[0]),
                       "mountpoint": decode(parts[1]),
                       "filesystem": parts[2]})
    return mounts


def parse_getprop(text: str) -> dict[str, str]:
    """Parse Android `getprop` dump lines: ``[key]: [value]``."""
    props = {}
    for line in text.splitlines():
        match = re.match(r"^\[(.+?)\]:\s*\[(.*)\]\s*$", line.strip())
        if match:
            props[match.group(1)] = match.group(2)
    return props


def parse_nvidia_smi_csv(text: str) -> list[dict]:
    """Parse `nvidia-smi --query-gpu=name,memory.total,driver_version
    --format=csv,noheader,nounits` output (memory in MiB)."""
    devices = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2 or not parts[0]:
            continue
        vram = None
        try:
            vram = int(float(parts[1])) * 1024 * 1024
        except ValueError:
            pass
        devices.append({"vendor": "NVIDIA", "model": parts[0],
                        "vram_bytes": vram,
                        "driver_version": parts[2] if len(parts) > 2 else None})
    return devices


def parse_lspci(text: str) -> list[dict]:
    """Extract display-class devices from `lspci` output."""
    devices = []
    for line in text.splitlines():
        match = re.match(
            r"^\S+\s+(VGA compatible controller|3D controller|"
            r"Display controller):\s*(.+)$", line.strip())
        if match:
            name = re.sub(r"\s*\(rev [^)]*\)\s*$", "", match.group(2)).strip()
            devices.append({"model": name})
    return devices


def classify_gpu_kind(vendor: str | None,
                      model: str | None) -> tuple[str | None, str]:
    """Integrated vs discrete, only when the name is real evidence.

    Returns (kind, evidence).  Ambiguous names yield (None, reason) —
    never a guess dressed up as a fact.
    """
    name = (model or "").lower()
    if not name:
        return None, "no GPU model name to classify from"
    integrated_hints = (
        "uhd graphics", "hd graphics", "iris", "intel(r) graphics",
        "adreno", "mali", "powervr", "apple m", "radeon graphics",
        "vega", "radeon(tm) graphics", "microsoft basic",
        "virtio", "qxl", "bochs", "vmware", "aspeed",
    )
    discrete_hints = (
        "geforce", "rtx", "gtx", "quadro", "tesla", "radeon rx",
        "radeon pro", "radeon vii", "arc a", "arc b", "firepro",
    )
    for hint in discrete_hints:
        if hint in name:
            return "discrete", f"model name contains {hint!r}"
    for hint in integrated_hints:
        if hint in name:
            return "integrated", f"model name contains {hint!r}"
    if vendor == "NVIDIA":
        return None, ("NVIDIA model name does not distinguish a discrete "
                      "card from a soldered/mobile part")
    return None, "model name does not prove integrated or discrete"


def memory_pressure(available_ratio: float | None,
                    psi_some_avg10: float | None = None) -> str | None:
    """Heuristic pressure level from measured inputs (labelled as such).

    Thresholds are EVE's own convention, not an OS-reported fact.
    """
    if available_ratio is None and psi_some_avg10 is None:
        return None
    score = 0
    if available_ratio is not None:
        if available_ratio < 0.05:
            score = max(score, 3)
        elif available_ratio < 0.15:
            score = max(score, 2)
        elif available_ratio < 0.30:
            score = max(score, 1)
    if psi_some_avg10 is not None:  # % of last 10s stalled on memory
        if psi_some_avg10 >= 20:
            score = max(score, 3)
        elif psi_some_avg10 >= 5:
            score = max(score, 2)
        elif psi_some_avg10 >= 1:
            score = max(score, 1)
    return ("low", "moderate", "high", "critical")[score]


def _instruction_sets(flags_text: str | None) -> list[str] | None:
    if not flags_text:
        return None
    flags = set(flags_text.lower().split())
    # 'aes' exists in both worlds (AES-NI vs ARM AES); pick one table.
    table = (_ARM_INSTRUCTIONS if flags & {"asimd", "sve", "sve2"}
             else _X86_INSTRUCTIONS)
    found = []
    for flag, label in table:
        if flag in flags and label not in found:
            found.append(label)
    return found or None


def _vendor_from_model(model: str | None) -> str | None:
    if not model:
        return None
    lowered = model.lower()
    for needle, vendor in (("intel", "Intel"), ("amd", "AMD"),
                           ("nvidia", "NVIDIA"), ("qualcomm", "Qualcomm"),
                           ("apple", "Apple"), ("arm", "ARM"),
                           ("microsoft", "Microsoft"), ("vmware", "VMware")):
        if needle in lowered:
            return vendor
    return None


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

class HardwareDiscovery:
    """One discovery pass.  All probes are guarded; nothing raises."""

    def __init__(self, *, system: str | None = None,
                 proc_root: str | Path = "/proc",
                 sys_root: str | Path = "/sys",
                 disk_path: str | Path | None = None,
                 runner=None, environ: dict | None = None,
                 allow_subprocess: bool = True,
                 subprocess_timeout: float = 4.0,
                 cpu_sample_seconds: float = 0.1,
                 measure_storage_speed: bool = False,
                 storage_speed_bytes: int = 4 * 1024 * 1024):
        self.proc_root = Path(proc_root)
        self.sys_root = Path(sys_root)
        self.disk_path = Path(disk_path) if disk_path else Path.cwd()
        self.runner = runner if runner is not None else _default_runner
        self.environ = dict(os.environ if environ is None else environ)
        self.allow_subprocess = allow_subprocess
        self.timeout = max(0.1, min(float(subprocess_timeout), 15.0))
        self.cpu_sample_seconds = max(
            0.0, min(float(cpu_sample_seconds), _MAX_CPU_SAMPLE_SECONDS))
        self.measure_storage_speed = bool(measure_storage_speed)
        self.storage_speed_bytes = max(
            64 * 1024, min(int(storage_speed_bytes),
                           _MAX_STORAGE_SPEED_BYTES))
        self._simulated_fs = str(proc_root) != "/proc" or str(sys_root) != "/sys"
        detected = self._detect_system()
        self.system = system or detected
        # Injected system / simulated filesystem: never leak this host's
        # readings into a report about another (simulated) machine.
        self._host_match = self.system == detected and not self._simulated_fs
        self.is_windows = self.system.lower().startswith("win")
        self.is_android = self.system.lower() == "android"
        self.is_linux = self.system.lower() == "linux"
        # ctypes WinAPI is only touched on a real Windows host, never when
        # "Windows" was injected for simulation on another OS.
        self._real_windows = self.is_windows and sys.platform.startswith("win")
        self._android_props: dict[str, str] | None = None

    def _detect_system(self) -> str:
        if (self.environ.get("ANDROID_ROOT")
                or self.environ.get("ANDROID_DATA")
                or (sys.platform.startswith("linux")
                    and Path("/system/build.prop").exists())):
            return "Android"
        return platform.system() or "unknown"

    def _run(self, argv: list[str]) -> str | None:
        if not self.allow_subprocess:
            return None
        return _runner_stdout(self.runner, argv, self.timeout)

    def _powershell_json(self, script: str):
        out = self._run(["powershell", "-NoProfile", "-NonInteractive",
                         "-Command", script])
        if not out:
            return None
        try:
            return json.loads(out)
        except (ValueError, TypeError):
            return None

    def _getprop(self) -> dict[str, str]:
        if self._android_props is None:
            out = self._run(["getprop"])
            self._android_props = parse_getprop(out) if out else {}
        return self._android_props

    # -- CPU ---------------------------------------------------------------

    def cpu(self) -> dict:
        cpu = _section({
            "vendor": None, "model": None, "architecture": None,
            "physical_cores": None, "logical_threads": None,
            "available_threads": None, "frequency_current_mhz": None,
            "frequency_max_mhz": None, "frequency_min_mhz": None,
            "instruction_sets": None, "load_average": None,
            "utilization_percent": None, "temperature_celsius": None,
            "temperature_sensor": None,
        })
        try:
            if self.is_windows:
                self._cpu_windows(cpu)
            else:
                self._cpu_proc(cpu)
        except Exception as exc:  # a probe must never take EVE down
            cpu["unavailable"]["probe"] = f"CPU probe failed: {exc!r}"
        machine = platform.machine() or None
        if cpu["architecture"] is None and machine and self._host_match:
            cpu["architecture"] = machine
            cpu["sources"]["architecture"] = "platform.machine"
        if cpu["logical_threads"] is None and self._host_match \
                and not self.is_windows:
            cpu["logical_threads"] = os.cpu_count()
            if cpu["logical_threads"]:
                cpu["sources"]["logical_threads"] = "os.cpu_count"
        if self._host_match and hasattr(os, "sched_getaffinity"):
            try:
                cpu["available_threads"] = len(os.sched_getaffinity(0))
                cpu["sources"]["available_threads"] = "os.sched_getaffinity"
            except OSError:
                pass
        self._cpu_load(cpu)
        self._cpu_temperature(cpu)
        for field in ("vendor", "model", "architecture", "physical_cores",
                      "logical_threads", "frequency_current_mhz",
                      "frequency_max_mhz", "instruction_sets"):
            if cpu[field] is None and field not in cpu["unavailable"]:
                cpu["unavailable"][field] = "not reported by this platform"
        if cpu["frequency_min_mhz"] is None:
            cpu["unavailable"].setdefault(
                "frequency_min_mhz", "not reported by this platform")
        return cpu

    def _cpu_proc(self, cpu: dict) -> None:
        text = _read_text(self.proc_root / "cpuinfo")
        if text is None:
            cpu["unavailable"]["model"] = "/proc/cpuinfo not readable"
            return
        blocks = parse_cpuinfo(text)
        processors = [b for b in blocks if "processor" in b]
        first = processors[0] if processors else (blocks[0] if blocks else {})
        tail = blocks[-1] if blocks else {}
        model = (first.get("model name") or tail.get("model")
                 or tail.get("hardware") or first.get("cpu model"))
        if model:
            cpu["model"] = model
            cpu["sources"]["model"] = "/proc/cpuinfo"
        vendor = {"AuthenticAMD": "AMD", "GenuineIntel": "Intel"}.get(
            first.get("vendor_id"), first.get("vendor_id"))
        if not vendor and first.get("cpu implementer"):
            vendor = _ARM_IMPLEMENTERS.get(first["cpu implementer"].lower())
        if not vendor:
            vendor = _vendor_from_model(model)
        if vendor:
            cpu["vendor"] = vendor
            cpu["sources"]["vendor"] = "/proc/cpuinfo"
        if processors:
            cpu["logical_threads"] = len(processors)
            cpu["sources"]["logical_threads"] = "/proc/cpuinfo processor blocks"
            pairs = {(b.get("physical id"), b.get("core id"))
                      for b in processors
                      if b.get("physical id") is not None
                      and b.get("core id") is not None}
            if pairs:
                cpu["physical_cores"] = len(pairs)
                cpu["sources"]["physical_cores"] = (
                    "/proc/cpuinfo unique (physical id, core id) pairs")
            elif first.get("cpu cores"):
                try:
                    sockets = len({b.get("physical id") for b in processors
                                   if b.get("physical id") is not None}) or 1
                    cpu["physical_cores"] = int(first["cpu cores"]) * sockets
                    cpu["sources"]["physical_cores"] = "/proc/cpuinfo cpu cores"
                except ValueError:
                    pass
        if cpu["physical_cores"] is None:
            cpu["unavailable"]["physical_cores"] = (
                "/proc/cpuinfo does not expose core topology on this device")
        mhz = first.get("cpu mhz")
        if mhz:
            try:
                cpu["frequency_current_mhz"] = round(float(mhz), 1)
                cpu["sources"]["frequency_current_mhz"] = "/proc/cpuinfo cpu MHz"
            except ValueError:
                pass
        # cpufreq sysfs (kHz) — current/max/min where the kernel exposes it.
        freq_dir = self.sys_root / "devices/system/cpu/cpu0/cpufreq"
        for field, name in (("frequency_current_mhz", "scaling_cur_freq"),
                            ("frequency_max_mhz", "cpuinfo_max_freq"),
                            ("frequency_min_mhz", "cpuinfo_min_freq")):
            khz = _read_int(freq_dir / name)
            if khz:
                cpu[field] = round(khz / 1000.0, 1)
                cpu["sources"][field] = f"sysfs cpufreq {name}"
        flags = first.get("flags") or first.get("features")
        cpu["instruction_sets"] = _instruction_sets(flags)
        if cpu["instruction_sets"]:
            cpu["sources"]["instruction_sets"] = "/proc/cpuinfo flags/features"
        else:
            cpu["unavailable"]["instruction_sets"] = (
                "/proc/cpuinfo exposes no flags/features here")
        if self.is_android:
            props = self._getprop()
            soc = props.get("ro.soc.model") or props.get("ro.board.platform")
            if soc and cpu["model"] is None:
                cpu["model"] = soc
                cpu["sources"]["model"] = "getprop ro.soc.model"
            abi = props.get("ro.product.cpu.abi")
            if abi:
                cpu["architecture"] = abi
                cpu["sources"]["architecture"] = "getprop ro.product.cpu.abi"

    def _cpu_windows(self, cpu: dict) -> None:
        data = self._powershell_json(
            "Get-CimInstance Win32_Processor | Select-Object Name,"
            "Manufacturer,NumberOfCores,NumberOfLogicalProcessors,"
            "MaxClockSpeed,CurrentClockSpeed,Architecture | "
            "ConvertTo-Json -Compress")
        if data is None:  # WMIC fallback (deprecated but present on old Windows)
            out = self._run(["wmic", "cpu", "get",
                             "Name,Manufacturer,NumberOfCores,"
                             "NumberOfLogicalProcessors,MaxClockSpeed,"
                             "CurrentClockSpeed", "/format:list"])
            data = _parse_wmic_list(out) if out else None
            source = "wmic cpu"
        else:
            source = "PowerShell Win32_Processor"
        rows = data if isinstance(data, list) else ([data] if data else [])
        if not rows:
            ident = self.environ.get("PROCESSOR_IDENTIFIER")
            if ident:
                cpu["model"] = ident
                cpu["sources"]["model"] = "PROCESSOR_IDENTIFIER env"
            cpu["unavailable"]["physical_cores"] = (
                "PowerShell/WMIC CPU query unavailable or timed out")
            return
        first = rows[0]
        cpu["model"] = (first.get("Name") or "").strip() or None
        cpu["vendor"] = (first.get("Manufacturer") or "").strip() or \
            _vendor_from_model(cpu["model"])
        cores = sum(int(r["NumberOfCores"]) for r in rows
                    if r.get("NumberOfCores"))
        threads = sum(int(r["NumberOfLogicalProcessors"]) for r in rows
                      if r.get("NumberOfLogicalProcessors"))
        cpu["physical_cores"] = cores or None
        cpu["logical_threads"] = threads or None
        if first.get("MaxClockSpeed"):
            cpu["frequency_max_mhz"] = float(first["MaxClockSpeed"])
        if first.get("CurrentClockSpeed"):
            cpu["frequency_current_mhz"] = float(first["CurrentClockSpeed"])
        arch_map = {0: "x86", 5: "ARM", 6: "ia64", 9: "x86_64", 12: "ARM64"}
        if first.get("Architecture") is not None:
            cpu["architecture"] = arch_map.get(int(first["Architecture"]))
        for field in ("model", "vendor", "physical_cores", "logical_threads",
                      "frequency_max_mhz", "frequency_current_mhz"):
            if cpu[field] is not None:
                cpu["sources"][field] = source
        cpu["unavailable"]["instruction_sets"] = (
            "Windows stdlib/PowerShell does not expose CPU flags; "
            "not guessed from the model name")

    def _cpu_load(self, cpu: dict) -> None:
        loadavg_text = (None if self.is_windows
                        else _read_text(self.proc_root / "loadavg"))
        if loadavg_text:
            try:
                parts = loadavg_text.split()[:3]
                cpu["load_average"] = [float(p) for p in parts]
                cpu["sources"]["load_average"] = "/proc/loadavg (1/5/15 min)"
            except ValueError:
                pass
        elif not self.is_windows and self._host_match \
                and hasattr(os, "getloadavg"):
            try:
                cpu["load_average"] = [round(v, 2) for v in os.getloadavg()]
                cpu["sources"]["load_average"] = "os.getloadavg (1/5/15 min)"
            except OSError:
                pass
        if cpu["load_average"] is None:
            cpu["unavailable"]["load_average"] = (
                "Windows has no load average" if self.is_windows
                else "/proc/loadavg not readable")
        # Utilization needs two samples; bounded, and only if requested.
        if self.cpu_sample_seconds <= 0:
            cpu["unavailable"]["utilization_percent"] = (
                "not sampled (cpu_sample_seconds=0)")
            return
        percent = None
        if self._real_windows:
            percent = self._windows_cpu_utilization()
        elif not self.is_windows:
            percent = self._proc_cpu_utilization()
        if percent is None:
            cpu["unavailable"]["utilization_percent"] = (
                "could not sample CPU times on this platform")
        else:
            cpu["utilization_percent"] = round(percent, 1)
            cpu["sources"]["utilization_percent"] = (
                f"sampled over {self.cpu_sample_seconds:.2f}s")

    def _proc_stat_cpu(self) -> tuple[int, int] | None:
        text = _read_text(self.proc_root / "stat")
        if not text:
            return None
        for line in text.splitlines():
            if line.startswith("cpu "):
                values = [int(v) for v in line.split()[1:]]
                idle = values[3] + (values[4] if len(values) > 4 else 0)
                return sum(values), idle
        return None

    def _proc_cpu_utilization(self) -> float | None:
        first = self._proc_stat_cpu()
        if first is None:
            return None
        time.sleep(self.cpu_sample_seconds)
        second = self._proc_stat_cpu()
        if second is None or second[0] <= first[0]:
            return None
        total = second[0] - first[0]
        idle = second[1] - first[1]
        return max(0.0, min(100.0, 100.0 * (1.0 - idle / total)))

    def _windows_cpu_utilization(self) -> float | None:  # pragma: no cover
        try:
            import ctypes

            class _FileTime(ctypes.Structure):
                _fields_ = [("low", ctypes.c_ulong), ("high", ctypes.c_ulong)]

            def sample():
                idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
                ok = ctypes.windll.kernel32.GetSystemTimes(  # type: ignore
                    ctypes.byref(idle), ctypes.byref(kernel),
                    ctypes.byref(user))
                if not ok:
                    return None
                conv = lambda t: (t.high << 32) | t.low
                return conv(idle), conv(kernel) + conv(user)

            first = sample()
            if first is None:
                return None
            time.sleep(self.cpu_sample_seconds)
            second = sample()
            if second is None or second[1] <= first[1]:
                return None
            total = second[1] - first[1]
            idle = second[0] - first[0]
            return max(0.0, min(100.0, 100.0 * (1.0 - idle / total)))
        except Exception:
            return None

    def _cpu_temperature(self, cpu: dict) -> None:
        """Only sensors the OS exposes read-only; never a guessed value."""
        candidates: list[tuple[int, str, float]] = []
        thermal = self.sys_root / "class/thermal"
        try:
            zones = sorted(thermal.glob("thermal_zone*"))
        except OSError:
            zones = []
        for zone in zones:
            raw = _read_int(zone / "temp")
            if raw is None:
                continue
            celsius = raw / 1000.0 if abs(raw) > 1000 else float(raw)
            sensor = (_read_text(zone / "type") or zone.name).strip()
            priority = 0 if any(k in sensor.lower()
                                for k in ("cpu", "x86_pkg", "soc", "core")) else 1
            candidates.append((priority, sensor, celsius))
        if not candidates:
            hwmon = self.sys_root / "class/hwmon"
            try:
                devices = sorted(hwmon.glob("hwmon*"))
            except OSError:
                devices = []
            for device in devices:
                raw = _read_int(device / "temp1_input")
                if raw is None:
                    continue
                name = (_read_text(device / "name") or device.name).strip()
                if any(k in name.lower()
                       for k in ("coretemp", "k10temp", "zenpower", "cpu")):
                    candidates.append((0, name, raw / 1000.0))
        candidates = [c for c in candidates if -40.0 <= c[2] <= 150.0]
        if candidates:
            candidates.sort()
            _, sensor, celsius = candidates[0]
            cpu["temperature_celsius"] = round(celsius, 1)
            cpu["temperature_sensor"] = sensor
            cpu["sources"]["temperature_celsius"] = (
                f"read-only thermal sensor {sensor!r}")
            return
        if self.is_windows and self.allow_subprocess:
            data = self._powershell_json(
                "Get-CimInstance -Namespace root/wmi "
                "MSAcpi_ThermalZoneTemperature | Select-Object "
                "CurrentTemperature | ConvertTo-Json -Compress")
            rows = data if isinstance(data, list) else ([data] if data else [])
            for row in rows:  # tenths of a Kelvin
                raw = row.get("CurrentTemperature")
                if raw:
                    celsius = float(raw) / 10.0 - 273.15
                    if -40.0 <= celsius <= 150.0:
                        cpu["temperature_celsius"] = round(celsius, 1)
                        cpu["temperature_sensor"] = "MSAcpi_ThermalZone"
                        cpu["sources"]["temperature_celsius"] = (
                            "PowerShell MSAcpi_ThermalZoneTemperature")
                        return
        cpu["unavailable"]["temperature_celsius"] = (
            "no readable CPU thermal sensor exposed by this OS/device "
            "(common in VMs and without admin rights on Windows)")
        cpu["unavailable"]["temperature_sensor"] = (
            cpu["unavailable"]["temperature_celsius"])

    # -- Memory --------------------------------------------------------------

    def memory(self) -> dict:
        mem = _section({
            "total_bytes": None, "available_bytes": None, "used_bytes": None,
            "used_percent": None, "swap_total_bytes": None,
            "swap_free_bytes": None, "eve_process_rss_bytes": None,
            "pressure_level": None, "pressure_psi_some_avg10": None,
        })
        try:
            if self.is_windows:
                self._memory_windows(mem)
            else:
                self._memory_proc(mem)
        except Exception as exc:
            mem["unavailable"]["probe"] = f"memory probe failed: {exc!r}"
        if mem["total_bytes"] is None and self._host_match:
            try:
                pages = os.sysconf("SC_PHYS_PAGES")
                page_size = os.sysconf("SC_PAGE_SIZE")
                if pages > 0 and page_size > 0:
                    mem["total_bytes"] = int(pages) * int(page_size)
                    mem["sources"]["total_bytes"] = "os.sysconf"
            except (ValueError, OSError, AttributeError):
                pass
        if mem["total_bytes"] and mem["available_bytes"] is not None:
            mem["used_bytes"] = max(0, mem["total_bytes"]
                                    - mem["available_bytes"])
            mem["used_percent"] = round(
                100.0 * mem["used_bytes"] / mem["total_bytes"], 1)
            mem["sources"]["used_bytes"] = "derived: total - available"
        # Linux PSI: real stall percentage, when the kernel exposes it.
        psi_text = _read_text(self.proc_root / "pressure/memory")
        if psi_text:
            match = re.search(r"some avg10=([\d.]+)", psi_text)
            if match:
                mem["pressure_psi_some_avg10"] = float(match.group(1))
                mem["sources"]["pressure_psi_some_avg10"] = (
                    "/proc/pressure/memory")
        ratio = (mem["available_bytes"] / mem["total_bytes"]
                 if mem["total_bytes"] and mem["available_bytes"] is not None
                 else None)
        mem["pressure_level"] = memory_pressure(
            ratio, mem["pressure_psi_some_avg10"])
        if mem["pressure_level"]:
            mem["sources"]["pressure_level"] = (
                "EVE heuristic from measured available ratio"
                + (" and PSI" if mem["pressure_psi_some_avg10"] is not None
                   else ""))
        if mem["eve_process_rss_bytes"] is None and not self.is_windows:
            status = _read_text(self.proc_root / "self/status")
            if status:
                match = re.search(r"^VmRSS:\s+(\d+)\s*kB", status, re.M)
                if match:
                    mem["eve_process_rss_bytes"] = int(match.group(1)) * 1024
                    mem["sources"]["eve_process_rss_bytes"] = (
                        "/proc/self/status VmRSS")
        for field in ("total_bytes", "available_bytes", "used_bytes",
                      "eve_process_rss_bytes", "pressure_level"):
            if mem[field] is None and field not in mem["unavailable"]:
                mem["unavailable"][field] = "not reported by this platform"
        if mem["pressure_psi_some_avg10"] is None:
            mem["unavailable"]["pressure_psi_some_avg10"] = (
                "kernel does not expose /proc/pressure/memory here")
        return mem

    def _memory_proc(self, mem: dict) -> None:
        text = _read_text(self.proc_root / "meminfo")
        if text is None:
            mem["unavailable"]["total_bytes"] = "/proc/meminfo not readable"
            return
        info = parse_meminfo(text)
        mem["total_bytes"] = info.get("MemTotal")
        mem["available_bytes"] = info.get("MemAvailable", info.get("MemFree"))
        mem["swap_total_bytes"] = info.get("SwapTotal")
        mem["swap_free_bytes"] = info.get("SwapFree")
        for field in ("total_bytes", "available_bytes", "swap_total_bytes",
                      "swap_free_bytes"):
            if mem[field] is not None:
                mem["sources"][field] = "/proc/meminfo"

    def _memory_windows(self, mem: dict) -> None:
        if self._real_windows:  # pragma: no cover - exercised on Windows CI
            try:
                import ctypes

                class _Status(ctypes.Structure):
                    _fields_ = [("dwLength", ctypes.c_ulong),
                                ("dwMemoryLoad", ctypes.c_ulong),
                                ("ullTotalPhys", ctypes.c_ulonglong),
                                ("ullAvailPhys", ctypes.c_ulonglong),
                                ("ullTotalPageFile", ctypes.c_ulonglong),
                                ("ullAvailPageFile", ctypes.c_ulonglong),
                                ("ullTotalVirtual", ctypes.c_ulonglong),
                                ("ullAvailVirtual", ctypes.c_ulonglong),
                                ("ullAvailExtendedVirtual",
                                 ctypes.c_ulonglong)]

                status = _Status()
                status.dwLength = ctypes.sizeof(_Status)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(  # type: ignore
                        ctypes.byref(status)):
                    mem["total_bytes"] = int(status.ullTotalPhys)
                    mem["available_bytes"] = int(status.ullAvailPhys)
                    mem["sources"]["total_bytes"] = "GlobalMemoryStatusEx"
                    mem["sources"]["available_bytes"] = "GlobalMemoryStatusEx"

                class _Counters(ctypes.Structure):
                    _fields_ = [("cb", ctypes.c_ulong),
                                ("PageFaultCount", ctypes.c_ulong),
                                ("PeakWorkingSetSize", ctypes.c_size_t),
                                ("WorkingSetSize", ctypes.c_size_t),
                                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPeakNonPagedPoolUsage",
                                 ctypes.c_size_t),
                                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                                ("PagefileUsage", ctypes.c_size_t),
                                ("PeakPagefileUsage", ctypes.c_size_t)]

                counters = _Counters()
                counters.cb = ctypes.sizeof(_Counters)
                handle = ctypes.windll.kernel32.GetCurrentProcess()  # type: ignore
                if ctypes.windll.psapi.GetProcessMemoryInfo(  # type: ignore
                        handle, ctypes.byref(counters),
                        ctypes.sizeof(counters)):
                    mem["eve_process_rss_bytes"] = int(counters.WorkingSetSize)
                    mem["sources"]["eve_process_rss_bytes"] = (
                        "GetProcessMemoryInfo WorkingSetSize")
                if mem["total_bytes"]:
                    return
            except Exception:
                pass
        data = self._powershell_json(
            "Get-CimInstance Win32_OperatingSystem | Select-Object "
            "TotalVisibleMemorySize,FreePhysicalMemory | "
            "ConvertTo-Json -Compress")
        if isinstance(data, dict) and data.get("TotalVisibleMemorySize"):
            mem["total_bytes"] = int(data["TotalVisibleMemorySize"]) * 1024
            if data.get("FreePhysicalMemory") is not None:
                mem["available_bytes"] = int(data["FreePhysicalMemory"]) * 1024
            mem["sources"]["total_bytes"] = "PowerShell Win32_OperatingSystem"
            mem["sources"]["available_bytes"] = (
                "PowerShell Win32_OperatingSystem")
        if mem["eve_process_rss_bytes"] is None and not self._real_windows:
            mem["unavailable"]["eve_process_rss_bytes"] = (
                "WinAPI process counters only available on a real Windows host")

    # -- GPU -----------------------------------------------------------------

    def gpu(self) -> dict:
        gpu = _section({
            "devices": [], "detection_status": "unavailable",
            "cuda": {"available": None, "evidence": None, "reason": None},
            "vulkan": {"available": None, "evidence": None, "reason": None},
            "directml": {"available": None, "evidence": None, "reason": None},
        })
        try:
            if self.is_windows:
                self._gpu_windows(gpu)
            elif self.is_android:
                self._gpu_android(gpu)
            else:
                self._gpu_linux(gpu)
        except Exception as exc:
            gpu["unavailable"]["probe"] = f"GPU probe failed: {exc!r}"
        for device in gpu["devices"]:
            kind, evidence = classify_gpu_kind(device.get("vendor"),
                                               device.get("model"))
            if device.get("kind") is None:
                device["kind"] = kind
                device["kind_evidence"] = evidence
            if device.get("vram_bytes") is None:
                device.setdefault("unavailable", {}).setdefault(
                    "vram_bytes",
                    "VRAM size not exposed by the OS/driver interface used")
            if device.get("model") is None:
                device.setdefault("unavailable", {}).setdefault(
                    "model",
                    "only PCI vendor/device IDs exposed; model name unknown")
        if gpu["devices"]:
            gpu["detection_status"] = "detected"
        elif gpu["detection_status"] == "unavailable":
            gpu["unavailable"]["devices"] = (
                "GPU enumeration unavailable here; an empty list does not "
                "mean this machine has no GPU")
        self._gpu_apis(gpu)
        return gpu

    def _gpu_linux(self, gpu: dict) -> None:
        drm = self.sys_root / "class/drm"
        cards = []
        try:
            cards = sorted(p for p in drm.glob("card[0-9]*")
                           if re.fullmatch(r"card\d+", p.name))
        except OSError:
            cards = []
        for card in cards:
            device_dir = card / "device"
            vendor_id = (_read_text(device_dir / "vendor") or "").strip().lower()
            device_id = (_read_text(device_dir / "device") or "").strip().lower()
            uevent = _read_text(device_dir / "uevent") or ""
            driver = None
            for line in uevent.splitlines():
                if line.startswith("DRIVER="):
                    driver = line.split("=", 1)[1].strip() or None
            vram = _read_int(device_dir / "mem_info_vram_total")
            gpu["devices"].append({
                "vendor": _PCI_VENDORS.get(vendor_id),
                "vendor_id": vendor_id or None,
                "device_id": device_id or None,
                "model": None, "kind": None, "kind_evidence": None,
                "vram_bytes": vram if vram and vram > 0 else None,
                "driver": driver, "driver_version": None,
                "sources": {k: f"sysfs {card.name}/device"
                            for k in ("vendor", "driver", "vram_bytes")
                            if True},
            })
        if cards:
            gpu["sources"]["devices"] = "sysfs /sys/class/drm"
        # nvidia-smi: authoritative model/VRAM/driver for NVIDIA cards.
        smi_out = self._run([
            "nvidia-smi", "--query-gpu=name,memory.total,driver_version",
            "--format=csv,noheader,nounits"])
        smi_devices = parse_nvidia_smi_csv(smi_out) if smi_out else []
        for smi in smi_devices:
            match = next((d for d in gpu["devices"]
                           if d.get("vendor") == "NVIDIA"
                           and d.get("model") is None), None)
            if match is None:
                match = {"vendor": "NVIDIA", "vendor_id": "0x10de",
                         "device_id": None, "model": None, "kind": None,
                         "kind_evidence": None, "vram_bytes": None,
                         "driver": "nvidia", "driver_version": None,
                         "sources": {}}
                gpu["devices"].append(match)
            match["model"] = smi["model"]
            match["vram_bytes"] = smi["vram_bytes"]
            match["driver_version"] = smi["driver_version"]
            match["sources"].update({"model": "nvidia-smi",
                                     "vram_bytes": "nvidia-smi"})
        gpu["_nvidia_smi_ok"] = bool(smi_devices)
        # lspci fills model names sysfs cannot provide.
        if any(d.get("model") is None for d in gpu["devices"]):
            lspci_out = self._run(["lspci"])
            named = parse_lspci(lspci_out) if lspci_out else []
            unnamed = [d for d in gpu["devices"] if d.get("model") is None]
            for device, entry in zip(unnamed, named):
                device["model"] = entry["model"]
                if device.get("vendor") is None:
                    device["vendor"] = _vendor_from_model(entry["model"])
                device["sources"]["model"] = "lspci"
            if not gpu["devices"] and named:
                for entry in named:
                    gpu["devices"].append({
                        "vendor": _vendor_from_model(entry["model"]),
                        "vendor_id": None, "device_id": None,
                        "model": entry["model"], "kind": None,
                        "kind_evidence": None, "vram_bytes": None,
                        "driver": None, "driver_version": None,
                        "sources": {"model": "lspci"}})
                gpu["sources"]["devices"] = "lspci"
        if not gpu["devices"] and drm.exists():
            gpu["detection_status"] = "none_detected"
            gpu["sources"]["devices"] = (
                "sysfs /sys/class/drm present but lists no GPU card")

    def _gpu_windows(self, gpu: dict) -> None:
        data = self._powershell_json(
            "Get-CimInstance Win32_VideoController | Select-Object Name,"
            "AdapterRAM,DriverVersion,PNPDeviceID | ConvertTo-Json -Compress")
        if data is None:
            out = self._run(["wmic", "path", "win32_VideoController", "get",
                             "Name,AdapterRAM,DriverVersion,PNPDeviceID",
                             "/format:list"])
            parsed = _parse_wmic_list(out) if out else None
            data = parsed
            source = "wmic win32_VideoController"
        else:
            source = "PowerShell Win32_VideoController"
        rows = data if isinstance(data, list) else ([data] if data else [])
        if data is not None and not rows:
            gpu["detection_status"] = "none_detected"
            gpu["sources"]["devices"] = source
            return
        for row in rows:
            model = (row.get("Name") or "").strip() or None
            vendor = _vendor_from_model(model)
            pnp = str(row.get("PNPDeviceID") or "")
            ven = re.search(r"VEN_([0-9A-Fa-f]{4})", pnp)
            if ven:
                vendor = _PCI_VENDORS.get("0x" + ven.group(1).lower(), vendor)
            ram = row.get("AdapterRAM")
            vram = int(ram) if ram else None
            device = {
                "vendor": vendor, "vendor_id": ("0x" + ven.group(1).lower()
                                                if ven else None),
                "device_id": None, "model": model, "kind": None,
                "kind_evidence": None, "vram_bytes": vram,
                "driver": None,
                "driver_version": row.get("DriverVersion") or None,
                "sources": {"model": source, "vendor": source},
            }
            if vram:
                device["sources"]["vram_bytes"] = source
                device["notes"] = ("AdapterRAM is a 32-bit field and "
                                   "under-reports cards above 4 GB")
            gpu["devices"].append(device)
        if rows:
            gpu["sources"]["devices"] = source

    def _gpu_android(self, gpu: dict) -> None:
        props = self._getprop()
        egl = (props.get("ro.hardware.egl") or "").strip()
        vulkan_hw = (props.get("ro.hardware.vulkan") or "").strip()
        hint = (egl or vulkan_hw).lower()
        vendor = None
        if "adreno" in hint:
            vendor = "Qualcomm"
        elif "mali" in hint:
            vendor = "ARM"
        elif "powervr" in hint or "img" in hint:
            vendor = "Imagination"
        elif "xclipse" in hint:
            vendor = "Samsung"
        if hint:
            gpu["devices"].append({
                "vendor": vendor, "vendor_id": None, "device_id": None,
                "model": egl or vulkan_hw, "kind": "integrated",
                "kind_evidence": "Android SoC GPU driver property",
                "vram_bytes": None, "driver": egl or None,
                "driver_version": None,
                "sources": {"model": "getprop ro.hardware.egl/vulkan"},
                "unavailable": {"vram_bytes":
                                "Android does not expose dedicated VRAM; "
                                "the GPU shares system RAM"},
            })
            gpu["sources"]["devices"] = "getprop"
        # else: stays "unavailable" — Android always has a GPU, we just
        # cannot name it from stdlib-visible properties.

    def _gpu_apis(self, gpu: dict) -> None:
        vendors = {d.get("vendor") for d in gpu["devices"]}
        # CUDA: verified only by nvidia-smi answering for a real device.
        if gpu.pop("_nvidia_smi_ok", False):
            gpu["cuda"] = {"available": True,
                           "evidence": "nvidia-smi enumerated a device",
                           "reason": None}
        elif "NVIDIA" in vendors:
            gpu["cuda"] = {"available": None, "evidence": "NVIDIA GPU present",
                           "reason": "nvidia-smi did not answer; CUDA "
                                     "usability unverified"}
        elif self.environ.get("CUDA_PATH") or (self._host_match and (
                ctypes.util.find_library("cuda")
                or ctypes.util.find_library("nvcuda"))):
            gpu["cuda"] = {"available": None,
                           "evidence": "CUDA library/path present",
                           "reason": "library presence does not prove a "
                                     "usable CUDA device"}
        elif gpu["detection_status"] in ("detected", "none_detected"):
            gpu["cuda"] = {"available": False, "evidence": None,
                           "reason": "no NVIDIA GPU detected"}
        else:
            gpu["cuda"] = {"available": None, "evidence": None,
                           "reason": "GPU enumeration unavailable"}
        # Vulkan: an ICD manifest / Android vulkan hardware prop is real
        # evidence; the loader library alone is not.
        icd_dirs = [Path("/usr/share/vulkan/icd.d"),
                    Path("/etc/vulkan/icd.d")]
        icd_found = any(d.is_dir() and any(d.glob("*.json"))
                        for d in icd_dirs) if self._host_match else False
        android_vulkan = self.is_android and bool(
            self._getprop().get("ro.hardware.vulkan"))
        if icd_found or android_vulkan:
            gpu["vulkan"] = {"available": True,
                             "evidence": ("Vulkan ICD manifest present"
                                          if icd_found else
                                          "getprop ro.hardware.vulkan"),
                             "reason": None}
        elif self._host_match and (ctypes.util.find_library("vulkan")
                                   or ctypes.util.find_library("vulkan-1")):
            gpu["vulkan"] = {"available": None,
                             "evidence": "Vulkan loader library present",
                             "reason": "no ICD/device verified"}
        else:
            gpu["vulkan"] = {"available": None, "evidence": None,
                             "reason": "no Vulkan loader or ICD found; "
                                       "a driver could still provide it"}
        # DirectML is a Windows-only API.
        if not self.is_windows:
            gpu["directml"] = {"available": False, "evidence": None,
                               "reason": "DirectML is Windows-only"}
        elif self._real_windows:
            root = self.environ.get("SystemRoot", r"C:\Windows")
            dll = Path(root) / "System32" / "DirectML.dll"
            if dll.exists():
                gpu["directml"] = {"available": True,
                                   "evidence": "DirectML.dll in System32",
                                   "reason": None}
            else:
                gpu["directml"] = {"available": False, "evidence": None,
                                   "reason": "DirectML.dll not in System32"}
        else:
            gpu["directml"] = {"available": None, "evidence": None,
                               "reason": "cannot inspect System32 from here"}

    # -- Storage ---------------------------------------------------------------

    def storage(self) -> dict:
        store = _section({
            "path": str(self.disk_path), "total_bytes": None,
            "used_bytes": None, "available_bytes": None,
            "filesystem": None, "device": None, "media_type": None,
            "removable": None, "write_speed_bytes_per_sec": None,
            "read_speed_bytes_per_sec": None,
        })
        try:
            usage = shutil.disk_usage(str(self.disk_path))
            store["total_bytes"] = usage.total
            store["used_bytes"] = usage.used
            store["available_bytes"] = usage.free
            for field in ("total_bytes", "used_bytes", "available_bytes"):
                store["sources"][field] = "shutil.disk_usage"
        except OSError as exc:
            store["unavailable"]["total_bytes"] = f"disk_usage failed: {exc}"
        try:
            if self.is_windows:
                self._storage_windows(store)
            else:
                self._storage_proc(store)
        except Exception as exc:
            store["unavailable"]["probe"] = f"storage probe failed: {exc!r}"
        if self.measure_storage_speed:
            self._measure_storage_speed(store)
        else:
            reason = ("not measured: speed test is opt-in "
                      "(measure_storage_speed=True) because it writes a "
                      "temporary file")
            store["unavailable"]["write_speed_bytes_per_sec"] = reason
            store["unavailable"]["read_speed_bytes_per_sec"] = reason
        for field in ("filesystem", "media_type"):
            if store[field] is None and field not in store["unavailable"]:
                store["unavailable"][field] = "not reported by this platform"
        return store

    def _storage_proc(self, store: dict) -> None:
        text = _read_text(self.proc_root / "mounts")
        if text is None:
            store["unavailable"]["filesystem"] = "/proc/mounts not readable"
            return
        try:
            target = str(self.disk_path.resolve())
        except OSError:
            target = str(self.disk_path)
        best = None
        for mount in parse_mounts(text):
            point = mount["mountpoint"]
            if target == point or target.startswith(point.rstrip("/") + "/"):
                if best is None or len(point) > len(best["mountpoint"]):
                    best = mount
        if best is None:
            store["unavailable"]["filesystem"] = (
                "no /proc/mounts entry covers this path")
            return
        store["filesystem"] = best["filesystem"]
        store["device"] = best["device"]
        store["sources"]["filesystem"] = "/proc/mounts"
        store["sources"]["device"] = "/proc/mounts"
        block = _block_device_name(best["device"])
        if block:
            rotational = _read_int(
                self.sys_root / f"block/{block}/queue/rotational")
            removable = _read_int(self.sys_root / f"block/{block}/removable")
            if removable is not None:
                store["removable"] = bool(removable)
                store["sources"]["removable"] = f"sysfs block/{block}"
            if block.startswith("nvme"):
                store["media_type"] = "nvme"
            elif rotational == 0:
                store["media_type"] = "ssd"
            elif rotational == 1:
                store["media_type"] = "hdd"
            if store["media_type"]:
                store["sources"]["media_type"] = (
                    f"sysfs block/{block}/queue/rotational")
        if store["media_type"] is None:
            store["unavailable"]["media_type"] = (
                "backing block device type not exposed (overlay, network "
                "or virtual filesystem)")

    def _storage_windows(self, store: dict) -> None:
        if self._real_windows:  # pragma: no cover - exercised on Windows CI
            try:
                import ctypes

                drive = str(self.disk_path)[:3]
                fs_name = ctypes.create_unicode_buffer(64)
                ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore
                    ctypes.c_wchar_p(drive), None, 0, None, None, None,
                    fs_name, 64)
                if ok and fs_name.value:
                    store["filesystem"] = fs_name.value
                    store["sources"]["filesystem"] = "GetVolumeInformationW"
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(  # type: ignore
                    ctypes.c_wchar_p(drive))
                if drive_type == 2:  # DRIVE_REMOVABLE
                    store["removable"] = True
                    store["sources"]["removable"] = "GetDriveTypeW"
                elif drive_type == 3:  # DRIVE_FIXED
                    store["removable"] = False
                    store["sources"]["removable"] = "GetDriveTypeW"
            except Exception:
                pass
        data = self._powershell_json(
            "Get-PhysicalDisk | Select-Object MediaType,BusType | "
            "ConvertTo-Json -Compress")
        rows = data if isinstance(data, list) else ([data] if data else [])
        if len(rows) == 1 and rows[0].get("MediaType"):
            media = str(rows[0]["MediaType"]).lower()
            bus = str(rows[0].get("BusType") or "").lower()
            store["media_type"] = ("nvme" if bus == "nvme" else
                                   "ssd" if media == "ssd" else
                                   "hdd" if media == "hdd" else None)
            if store["media_type"]:
                store["sources"]["media_type"] = "PowerShell Get-PhysicalDisk"
        elif len(rows) > 1:
            store["unavailable"]["media_type"] = (
                "multiple physical disks; cannot attribute one to this "
                "path without volume mapping")

    def _measure_storage_speed(self, store: dict) -> None:
        """Bounded sequential write/read of a temp file, always deleted.

        The read may hit the OS cache, so read speed is an upper bound —
        labelled as such in ``sources`` rather than sold as raw disk speed.
        """
        size = self.storage_speed_bytes
        chunk = b"\0" * (256 * 1024)
        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                prefix=".eve-speed-", dir=str(self.disk_path))
            start = time.perf_counter()
            with os.fdopen(fd, "wb") as handle:
                written = 0
                while written < size:
                    handle.write(chunk[:min(len(chunk), size - written)])
                    written += min(len(chunk), size - written)
                handle.flush()
                os.fsync(handle.fileno())
            elapsed = max(time.perf_counter() - start, 1e-9)
            store["write_speed_bytes_per_sec"] = int(size / elapsed)
            store["sources"]["write_speed_bytes_per_sec"] = (
                f"measured: {size} bytes written + fsync, temp file deleted")
            start = time.perf_counter()
            with open(tmp_path, "rb") as handle:
                while handle.read(256 * 1024):
                    pass
            elapsed = max(time.perf_counter() - start, 1e-9)
            store["read_speed_bytes_per_sec"] = int(size / elapsed)
            store["sources"]["read_speed_bytes_per_sec"] = (
                f"measured: {size} bytes read (may be OS-cache speed, "
                "an upper bound)")
        except OSError as exc:
            reason = f"speed test failed: {exc}"
            store["unavailable"]["write_speed_bytes_per_sec"] = reason
            store["unavailable"]["read_speed_bytes_per_sec"] = reason
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    # -- Network ---------------------------------------------------------------

    def network(self) -> dict:
        net = _section({
            "hostname": None, "interfaces": [], "ip_addresses": None,
            "internet_reachable": None,
        })
        try:
            net["hostname"] = (socket.gethostname() or None
                               if self._host_match else None)
            if net["hostname"]:
                net["sources"]["hostname"] = "socket.gethostname"
        except OSError:
            pass
        try:
            if self.is_windows:
                self._network_windows(net)
            else:
                self._network_sysfs(net)
        except Exception as exc:
            net["unavailable"]["probe"] = f"network probe failed: {exc!r}"
        if not net["interfaces"] and self._host_match:
            try:
                net["interfaces"] = [
                    {"name": name, "up": None, "kind": None,
                     "speed_mbps": None,
                     "unavailable": {"up": "only the name is exposed via "
                                           "socket.if_nameindex"}}
                    for _index, name in socket.if_nameindex()]
                if net["interfaces"]:
                    net["sources"]["interfaces"] = "socket.if_nameindex"
            except (OSError, AttributeError):
                pass
        if not net["interfaces"]:
            net["unavailable"]["interfaces"] = (
                "no interface enumeration available here")
        if net["hostname"] and self._host_match:
            try:
                infos = socket.getaddrinfo(net["hostname"], None,
                                           proto=socket.IPPROTO_TCP)
                addresses = sorted({info[4][0] for info in infos})
                net["ip_addresses"] = addresses or None
                if addresses:
                    net["sources"]["ip_addresses"] = (
                        "socket.getaddrinfo(hostname); may include "
                        "loopback/container addresses")
            except OSError:
                pass
        if net["ip_addresses"] is None:
            net["unavailable"]["ip_addresses"] = (
                "hostname does not resolve to an address here")
        net["unavailable"]["internet_reachable"] = (
            "not probed: discovery makes no network connections")
        return net

    def _network_sysfs(self, net: dict) -> None:
        base = self.sys_root / "class/net"
        try:
            entries = sorted(base.iterdir()) if base.is_dir() else []
        except OSError:
            entries = []
        for entry in entries:
            state = (_read_text(entry / "operstate") or "").strip().lower()
            speed = _read_int(entry / "speed")
            kind = "wifi" if (entry / "wireless").exists() else None
            if kind is None and entry.name == "lo":
                kind = "loopback"
            interface = {
                "name": entry.name,
                "up": (True if state == "up" else
                       False if state == "down" else None),
                "kind": kind,
                "speed_mbps": speed if speed and speed > 0 else None,
            }
            if interface["speed_mbps"] is None:
                interface["unavailable"] = {
                    "speed_mbps": "driver does not report link speed"}
            net["interfaces"].append(interface)
        if entries:
            net["sources"]["interfaces"] = "sysfs /sys/class/net"

    def _network_windows(self, net: dict) -> None:
        data = self._powershell_json(
            "Get-NetAdapter | Select-Object Name,Status,LinkSpeed,"
            "MediaType | ConvertTo-Json -Compress")
        rows = data if isinstance(data, list) else ([data] if data else [])
        for row in rows:
            speed = _parse_link_speed_mbps(str(row.get("LinkSpeed") or ""))
            media = str(row.get("MediaType") or "").lower()
            kind = ("wifi" if "802.11" in media or "wireless" in media
                    else "ethernet" if "802.3" in media else None)
            interface = {
                "name": row.get("Name"),
                "up": (str(row.get("Status")).lower() == "up"
                       if row.get("Status") else None),
                "kind": kind, "speed_mbps": speed,
            }
            if speed is None:
                interface["unavailable"] = {
                    "speed_mbps": "adapter does not report link speed"}
            net["interfaces"].append(interface)
        if rows:
            net["sources"]["interfaces"] = "PowerShell Get-NetAdapter"

    # -- OS ----------------------------------------------------------------------

    def operating_system(self) -> dict:
        os_info = _section({
            "system": self.system, "release": None, "version": None,
            "platform": None, "architecture": None, "python_version": None,
            "is_android": self.is_android, "android": None,
            "windows_edition": None,
        })
        if self._host_match:
            os_info["release"] = platform.release() or None
            os_info["version"] = platform.version() or None
            os_info["platform"] = platform.platform() or None
            os_info["architecture"] = platform.machine() or None
            os_info["python_version"] = platform.python_version()
            os_info["sources"]["system"] = "platform module"
        if self.is_android:
            props = self._getprop()
            if props:
                os_info["android"] = {
                    "manufacturer": props.get("ro.product.manufacturer"),
                    "model": props.get("ro.product.model"),
                    "release": props.get("ro.build.version.release"),
                    "sdk": props.get("ro.build.version.sdk"),
                    "soc_model": props.get("ro.soc.model"),
                    "hardware": props.get("ro.hardware"),
                }
                os_info["release"] = os_info["android"]["release"] \
                    or os_info["release"]
                os_info["sources"]["android"] = "getprop"
            else:
                os_info["unavailable"]["android"] = (
                    "getprop unavailable or returned nothing")
        if self._real_windows and hasattr(platform, "win32_edition"):
            try:
                os_info["windows_edition"] = platform.win32_edition() or None
            except Exception:
                pass
        for field in ("release", "version", "architecture"):
            if os_info[field] is None and field not in os_info["unavailable"]:
                os_info["unavailable"][field] = (
                    "not reported by this platform")
        return os_info

    # -- Whole report ------------------------------------------------------------

    def discover(self) -> dict:
        """Full hardware report. JSON-serializable, never raises."""
        report = self._discover()
        # Final honesty sweep: no top-level None without a stated reason.
        for name in ("cpu", "memory", "gpu", "storage", "network", "os"):
            section = report[name]
            for field, value in section.items():
                if value is None and field not in section["unavailable"]:
                    section["unavailable"][field] = (
                        "not applicable or not reported on this platform")
        return report

    def _discover(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "platform_kind": self.system,
            "cpu": self.cpu(),
            "memory": self.memory(),
            "gpu": self.gpu(),
            "storage": self.storage(),
            "network": self.network(),
            "os": self.operating_system(),
            "honesty": ("None means 'could not measure here'; every None "
                        "field has a reason in its section's 'unavailable' "
                        "dict. Derived values name their inputs in "
                        "'sources'."),
        }


def _block_device_name(device: str) -> str | None:
    """'/dev/nvme0n1p2' -> 'nvme0n1'; '/dev/sda1' -> 'sda'."""
    if not device.startswith("/dev/"):
        return None
    name = device[5:]
    if re.match(r"^(nvme\d+n\d+|mmcblk\d+)p\d+$", name):
        return re.sub(r"p\d+$", "", name)
    if re.match(r"^(sd|hd|vd|xvd)[a-z]+\d+$", name):
        return re.sub(r"\d+$", "", name)
    return name or None


def _parse_link_speed_mbps(text: str) -> int | None:
    match = re.match(r"^([\d.]+)\s*(Gbps|Mbps|Kbps)", text.strip(), re.I)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).lower()
    factor = {"gbps": 1000, "mbps": 1, "kbps": 0.001}[unit]
    result = int(value * factor)
    return result or None


def _parse_wmic_list(text: str | None) -> dict | None:
    """Parse `wmic ... /format:list` key=value output (first record)."""
    if not text:
        return None
    record: dict = {}
    for line in text.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if key and key not in record:
                record[key] = int(value) if value.isdigit() else value
    return record or None


def discover_hardware(**kwargs) -> dict:
    """Discover this machine's hardware. See HardwareDiscovery options."""
    return HardwareDiscovery(**kwargs).discover()


# Friendly alias for callers that prefer get_* naming.
get_hardware_info = discover_hardware

__all__ = [
    "HardwareDiscovery", "discover_hardware", "get_hardware_info",
    "parse_cpuinfo", "parse_meminfo", "parse_mounts", "parse_getprop",
    "parse_nvidia_smi_csv", "parse_lspci", "classify_gpu_kind",
    "memory_pressure", "SCHEMA_VERSION",
]
