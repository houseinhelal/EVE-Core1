"""Hardware discovery tests.

Two kinds, kept clearly separate:

- REAL: assertions against this machine's actual hardware (whatever it
  is).  They check invariants and cross-check independent stdlib
  readings, never hard-coded model names.
- SIMULATED: clearly-labelled fake inputs (cpuinfo text, a fake
  PowerShell/getprop runner, a fake /proc+/sys tree) proving the
  Windows/Android/Linux parsers and the honesty rules.  Simulated data
  never touches the real discovery path.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys

import pytest

from eve.hardware_discovery import (
    HardwareDiscovery, classify_gpu_kind, discover_hardware,
    memory_pressure, parse_cpuinfo, parse_getprop, parse_lspci,
    parse_meminfo, parse_mounts, parse_nvidia_smi_csv,
)

# ---------------------------------------------------------------------------
# REAL hardware on this machine
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def real_report():
    return discover_hardware(cpu_sample_seconds=0.05)


def test_real_report_is_json_serializable(real_report):
    json.dumps(real_report)
    assert real_report["schema_version"] == 1
    assert real_report["platform_kind"]


def test_real_no_none_field_without_a_reason(real_report):
    for name in ("cpu", "memory", "gpu", "storage", "network", "os"):
        section = real_report[name]
        for field, value in section.items():
            if value is None:
                assert section["unavailable"].get(field), (
                    f"{name}.{field} is None without a reason")


def test_real_cpu(real_report):
    cpu = real_report["cpu"]
    assert cpu["architecture"] == platform.machine() or cpu["architecture"]
    if os.cpu_count():
        assert cpu["logical_threads"] and cpu["logical_threads"] >= 1
    if cpu["physical_cores"] and cpu["logical_threads"]:
        assert cpu["physical_cores"] <= cpu["logical_threads"] * 2
    if sys.platform.startswith("linux"):
        # This host class exposes cpuinfo; model/vendor must be real text.
        assert cpu["model"] and len(cpu["model"]) > 3
        assert cpu["vendor"]
        assert cpu["load_average"] and len(cpu["load_average"]) == 3
        assert all(v >= 0 for v in cpu["load_average"])
        assert cpu["instruction_sets"]  # x86/ARM flags are exposed here
    if cpu["utilization_percent"] is not None:
        assert 0.0 <= cpu["utilization_percent"] <= 100.0
    if cpu["temperature_celsius"] is not None:
        assert -40.0 <= cpu["temperature_celsius"] <= 150.0
        assert cpu["temperature_sensor"]
    else:
        assert "temperature_celsius" in cpu["unavailable"]


def test_real_memory(real_report):
    mem = real_report["memory"]
    assert mem["total_bytes"] and mem["total_bytes"] > 100 * 1024 * 1024
    if mem["available_bytes"] is not None:
        assert 0 <= mem["available_bytes"] <= mem["total_bytes"]
        assert mem["used_bytes"] == mem["total_bytes"] - mem["available_bytes"]
        assert 0.0 <= mem["used_percent"] <= 100.0
    assert mem["eve_process_rss_bytes"] and mem["eve_process_rss_bytes"] > 0
    assert mem["pressure_level"] in ("low", "moderate", "high", "critical")
    if sys.platform.startswith("linux"):
        with open("/proc/meminfo", encoding="utf-8") as handle:
            total_kb = int(next(
                line.split()[1] for line in handle
                if line.startswith("MemTotal:")))
        assert mem["total_bytes"] == total_kb * 1024


def test_real_gpu_honesty(real_report):
    gpu = real_report["gpu"]
    assert gpu["detection_status"] in ("detected", "none_detected",
                                       "unavailable")
    if not gpu["devices"]:
        # Empty must be explained, never silently "no GPU".
        assert gpu["detection_status"] != "detected"
        if gpu["detection_status"] == "unavailable":
            assert "devices" in gpu["unavailable"]
    for device in gpu["devices"]:
        assert device["kind"] in ("integrated", "discrete", None)
        if device["kind"] is None:
            assert device["kind_evidence"]  # reason, not a guess
        if device["vram_bytes"] is None:
            assert device["unavailable"]["vram_bytes"]
    for api in ("cuda", "vulkan", "directml"):
        assert gpu[api]["available"] in (True, False, None)
        if gpu[api]["available"] is not True:
            assert gpu[api]["reason"]
    if not sys.platform.startswith("win"):
        assert gpu["directml"]["available"] is False  # Windows-only API


def test_real_storage(real_report, tmp_path):
    store = real_report["storage"]
    usage = shutil.disk_usage(".")
    assert store["total_bytes"] == usage.total
    assert 0 <= store["available_bytes"] <= store["total_bytes"]
    # Speed is opt-in: unmeasured by default, with the reason stated.
    assert store["write_speed_bytes_per_sec"] is None
    assert "opt-in" in store["unavailable"]["write_speed_bytes_per_sec"]


def test_real_storage_speed_opt_in_bounded(tmp_path):
    report = HardwareDiscovery(
        disk_path=tmp_path, measure_storage_speed=True,
        storage_speed_bytes=1024 * 1024, cpu_sample_seconds=0).storage()
    assert report["write_speed_bytes_per_sec"] > 0
    assert report["read_speed_bytes_per_sec"] > 0
    assert list(tmp_path.iterdir()) == []  # temp file always deleted


def test_real_network_and_os(real_report):
    net, os_info = real_report["network"], real_report["os"]
    assert net["hostname"]
    assert net["internet_reachable"] is None  # never probed
    assert "not probed" in net["unavailable"]["internet_reachable"]
    if sys.platform.startswith("linux"):
        assert net["interfaces"], "sysfs net interfaces expected on Linux"
        assert os_info["system"] in ("Linux", "Android")
        assert os_info["release"] == platform.release()


# ---------------------------------------------------------------------------
# SIMULATED inputs (labelled; parser/adapter behaviour only)
# ---------------------------------------------------------------------------

SIMULATED_X86_CPUINFO = """\
processor\t: 0
vendor_id\t: GenuineIntel
model name\t: Simulated Intel Core i7-12700H
cpu MHz\t\t: 2300.000
physical id\t: 0
core id\t\t: 0
cpu cores\t: 2
flags\t\t: fpu sse sse2 ssse3 sse4_1 sse4_2 avx avx2 aes

processor\t: 1
vendor_id\t: GenuineIntel
model name\t: Simulated Intel Core i7-12700H
cpu MHz\t\t: 2300.000
physical id\t: 0
core id\t\t: 1
cpu cores\t: 2
flags\t\t: fpu sse sse2 ssse3 sse4_1 sse4_2 avx avx2 aes
"""

SIMULATED_ARM_CPUINFO = """\
processor\t: 0
CPU implementer\t: 0x51
CPU architecture: 8
Features\t: fp asimd aes sha1 sha2 crc32 atomics

processor\t: 1
CPU implementer\t: 0x51
CPU architecture: 8
Features\t: fp asimd aes sha1 sha2 crc32 atomics

Hardware\t: Simulated Snapdragon Board
"""


def _simulated_linux(tmp_path, cpuinfo=SIMULATED_X86_CPUINFO, system="Linux",
                     runner=None, environ=None):
    proc = tmp_path / "proc"
    sysfs = tmp_path / "sys"
    (proc / "self").mkdir(parents=True)
    (proc / "pressure").mkdir()
    (proc / "cpuinfo").write_text(cpuinfo)
    (proc / "meminfo").write_text(
        "MemTotal:       16384000 kB\nMemAvailable:    8192000 kB\n"
        "SwapTotal:       2097152 kB\nSwapFree:        2097152 kB\n")
    (proc / "loadavg").write_text("0.50 0.40 0.30 1/100 42\n")
    (proc / "stat").write_text("cpu  100 0 100 800 0 0 0 0 0 0\n")
    (proc / "self/status").write_text("Name:\teve\nVmRSS:\t  51200 kB\n")
    (proc / "pressure/memory").write_text(
        "some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    (proc / "mounts").write_text(
        f"/dev/nvme0n1p2 {tmp_path} ext4 rw 0 0\n")
    block = sysfs / "block/nvme0n1/queue"
    block.mkdir(parents=True)
    (block / "rotational").write_text("0\n")
    (sysfs / "block/nvme0n1/removable").write_text("0\n")
    thermal = sysfs / "class/thermal/thermal_zone0"
    thermal.mkdir(parents=True)
    (thermal / "type").write_text("x86_pkg_temp\n")
    (thermal / "temp").write_text("55000\n")
    net = sysfs / "class/net/wlan0"
    (net / "wireless").mkdir(parents=True)
    (net / "operstate").write_text("up\n")
    (net / "speed").write_text("-1\n")
    drm = sysfs / "class/drm/card0/device"
    drm.mkdir(parents=True)
    (drm / "vendor").write_text("0x8086\n")
    (drm / "device").write_text("0x46a6\n")
    (drm / "uevent").write_text("DRIVER=i915\n")
    return HardwareDiscovery(
        system=system, proc_root=proc, sys_root=sysfs, disk_path=tmp_path,
        runner=runner or (lambda argv, timeout: None),
        environ=environ or {}, cpu_sample_seconds=0)


def test_simulated_linux_full(tmp_path):
    report = _simulated_linux(tmp_path).discover()
    cpu = report["cpu"]
    assert cpu["vendor"] == "Intel"  # GenuineIntel normalised
    assert "Simulated" in cpu["model"]
    assert cpu["physical_cores"] == 2 and cpu["logical_threads"] == 2
    assert cpu["frequency_current_mhz"] == 2300.0
    assert "AVX2" in cpu["instruction_sets"]
    assert "AES-NI" in cpu["instruction_sets"]
    assert cpu["instruction_sets"].count("AES") == 0  # no x86/ARM dup
    assert cpu["load_average"] == [0.5, 0.4, 0.3]
    assert cpu["utilization_percent"] is None  # sampling off, stated
    assert cpu["temperature_celsius"] == 55.0
    assert cpu["temperature_sensor"] == "x86_pkg_temp"
    mem = report["memory"]
    assert mem["total_bytes"] == 16384000 * 1024
    assert mem["used_percent"] == 50.0
    assert mem["eve_process_rss_bytes"] == 51200 * 1024
    assert mem["pressure_level"] == "low"
    store = report["storage"]
    assert store["filesystem"] == "ext4"
    assert store["media_type"] == "nvme" and store["removable"] is False
    net = report["network"]
    assert net["interfaces"][0]["kind"] == "wifi"
    assert net["interfaces"][0]["up"] is True
    assert net["interfaces"][0]["speed_mbps"] is None  # -1 is not a speed
    gpu = report["gpu"]
    assert gpu["devices"][0]["vendor"] == "Intel"
    assert gpu["devices"][0]["model"] is None  # IDs only: no invented name
    assert gpu["devices"][0]["unavailable"]["model"]
    assert gpu["cuda"]["available"] is False  # Intel only, enumerated


def test_simulated_arm_cpuinfo(tmp_path):
    cpu = _simulated_linux(tmp_path, cpuinfo=SIMULATED_ARM_CPUINFO).cpu()
    assert cpu["vendor"] == "Qualcomm"  # implementer 0x51
    assert cpu["model"] == "Simulated Snapdragon Board"
    assert "NEON" in cpu["instruction_sets"]
    assert cpu["physical_cores"] is None  # topology not exposed
    assert "physical_cores" in cpu["unavailable"]


def test_simulated_android_getprop(tmp_path):
    dump = ("[ro.product.manufacturer]: [SimulatedMaker]\n"
            "[ro.product.model]: [Simulated Phone]\n"
            "[ro.build.version.release]: [14]\n"
            "[ro.build.version.sdk]: [34]\n"
            "[ro.soc.model]: [SM-SIMULATED]\n"
            "[ro.product.cpu.abi]: [arm64-v8a]\n"
            "[ro.hardware.egl]: [adreno]\n"
            "[ro.hardware.vulkan]: [adreno]\n")
    discovery = _simulated_linux(
        tmp_path, cpuinfo=SIMULATED_ARM_CPUINFO, system="Android",
        runner=lambda argv, timeout: dump if argv[0] == "getprop" else None)
    report = discovery.discover()
    assert report["os"]["is_android"] is True
    assert report["os"]["android"]["model"] == "Simulated Phone"
    assert report["os"]["release"] == "14"
    assert report["cpu"]["architecture"] == "arm64-v8a"
    gpu = report["gpu"]
    assert gpu["devices"][0]["vendor"] == "Qualcomm"
    assert gpu["devices"][0]["kind"] == "integrated"
    assert gpu["devices"][0]["vram_bytes"] is None
    assert "shares system RAM" in gpu["devices"][0]["unavailable"]["vram_bytes"]
    assert gpu["vulkan"]["available"] is True
    assert gpu["directml"]["available"] is False


def test_simulated_windows_powershell(tmp_path):
    def fake_runner(argv, timeout):
        assert timeout <= 15  # every subprocess call is time-bounded
        script = argv[-1]
        if "Win32_Processor" in script:
            return json.dumps({
                "Name": "Simulated AMD Ryzen 7", "Manufacturer": "AMD",
                "NumberOfCores": 8, "NumberOfLogicalProcessors": 16,
                "MaxClockSpeed": 3800, "CurrentClockSpeed": 3200,
                "Architecture": 9})
        if "Win32_VideoController" in script:
            return json.dumps([
                {"Name": "NVIDIA GeForce RTX 4060 (simulated)",
                 "AdapterRAM": 4293918720, "DriverVersion": "1.2.3",
                 "PNPDeviceID": r"PCI\VEN_10DE&DEV_2882"},
                {"Name": "Intel(R) UHD Graphics (simulated)",
                 "AdapterRAM": 1073741824, "DriverVersion": "4.5.6",
                 "PNPDeviceID": r"PCI\VEN_8086&DEV_46A6"}])
        if "Win32_OperatingSystem" in script:
            return json.dumps({"TotalVisibleMemorySize": 16777216,
                               "FreePhysicalMemory": 8388608})
        if "Get-PhysicalDisk" in script:
            return json.dumps({"MediaType": "SSD", "BusType": "NVMe"})
        if "Get-NetAdapter" in script:
            return json.dumps({"Name": "Wi-Fi (simulated)", "Status": "Up",
                               "LinkSpeed": "1.2 Gbps",
                               "MediaType": "Native 802.11"})
        if "MSAcpi" in script:
            return json.dumps({"CurrentTemperature": 3232})  # 50.05 C
        return None

    report = HardwareDiscovery(
        system="Windows", disk_path=tmp_path, runner=fake_runner,
        environ={}, cpu_sample_seconds=0).discover()
    cpu = report["cpu"]
    assert cpu["physical_cores"] == 8 and cpu["logical_threads"] == 16
    assert cpu["architecture"] == "x86_64"
    assert cpu["frequency_max_mhz"] == 3800.0
    assert cpu["instruction_sets"] is None  # never guessed from the name
    assert cpu["load_average"] is None
    assert cpu["temperature_celsius"] == pytest.approx(50.1, abs=0.1)
    mem = report["memory"]
    assert mem["total_bytes"] == 16777216 * 1024
    assert mem["used_percent"] == 50.0
    gpu = report["gpu"]
    kinds = {d["vendor"]: d["kind"] for d in gpu["devices"]}
    assert kinds == {"NVIDIA": "discrete", "Intel": "integrated"}
    assert "under-reports" in gpu["devices"][0]["notes"]
    assert gpu["cuda"]["available"] is None  # present but unverified
    assert gpu["directml"]["available"] is None  # cannot inspect System32
    assert report["storage"]["media_type"] == "nvme"
    iface = report["network"]["interfaces"][0]
    assert iface["kind"] == "wifi" and iface["speed_mbps"] == 1200


def test_simulated_windows_subprocess_unavailable(tmp_path):
    """PowerShell/WMIC dead => None + reason, never invented numbers."""
    report = HardwareDiscovery(
        system="Windows", disk_path=tmp_path,
        runner=lambda argv, timeout: None, environ={},
        cpu_sample_seconds=0).discover()
    assert report["cpu"]["model"] is None
    assert report["cpu"]["unavailable"]["physical_cores"]
    assert report["gpu"]["devices"] == []
    assert report["gpu"]["detection_status"] == "unavailable"
    assert "does not" in report["gpu"]["unavailable"]["devices"]


def test_simulated_parsers():
    assert parse_meminfo("MemTotal: 1024 kB\nHugePages_Total: 0\n") == {
        "MemTotal": 1024 * 1024, "HugePages_Total": 0}
    mounts = parse_mounts("/dev/sda1 / ext4 rw 0 0\ntmpfs /run\\040x tmpfs rw 0 0\n")
    assert mounts[0]["device"] == "/dev/sda1"
    assert mounts[1]["mountpoint"] == "/run x"
    assert parse_getprop("[ro.x]: [y]\nnot a prop\n") == {"ro.x": "y"}
    smi = parse_nvidia_smi_csv("Simulated RTX, 8192, 550.1\n")
    assert smi[0]["vram_bytes"] == 8192 * 1024 * 1024
    lspci = parse_lspci(
        "01:00.0 VGA compatible controller: NVIDIA Simulated (rev a1)\n"
        "00:1f.3 Audio device: Intel Simulated\n")
    assert lspci == [{"model": "NVIDIA Simulated"}]
    blocks = parse_cpuinfo(SIMULATED_X86_CPUINFO)
    assert len(blocks) == 2 and blocks[0]["vendor_id"] == "GenuineIntel"


def test_simulated_classify_and_pressure():
    assert classify_gpu_kind("NVIDIA", "GeForce RTX 4060")[0] == "discrete"
    assert classify_gpu_kind("Intel", "Iris Xe Graphics")[0] == "integrated"
    assert classify_gpu_kind("AMD", "Radeon RX 7600")[0] == "discrete"
    assert classify_gpu_kind("AMD", "Radeon Graphics")[0] == "integrated"
    kind, reason = classify_gpu_kind("NVIDIA", "Some Mystery Chip")
    assert kind is None and reason  # ambiguous stays unknown
    assert classify_gpu_kind(None, None)[0] is None
    assert memory_pressure(0.9) == "low"
    assert memory_pressure(0.2) == "moderate"
    assert memory_pressure(0.1) == "high"
    assert memory_pressure(0.01) == "critical"
    assert memory_pressure(0.9, psi_some_avg10=25.0) == "critical"
    assert memory_pressure(None) is None
