"""User-facing resource summary; internals hidden, honesty kept."""
from __future__ import annotations

def resource_summary() -> dict:
    try:
        from eve.hardware_discovery import discover_hardware
        r = discover_hardware(cpu_sample_seconds=0)
    except Exception:
        # Internals (exception class/path) stay internal.
        return {"available": False,
                "reason": "مش قادر أقرا حالة الجهاز دلوقتي، "
                          "بس ده ما يوقفش شغلي معاك."}
    cpu, mem, gpu = r.get("cpu", {}), r.get("memory", {}), r.get("gpu", {})
    total = mem.get("total_bytes"); avail = mem.get("available_bytes")
    devices = gpu.get("devices") or []
    return {
        "available": True,
        "cpu": cpu.get("model"), "cores": cpu.get("physical_cores"),
        "threads": cpu.get("logical_threads"),
        "ram_total_gb": round(total/2**30,1) if total else None,
        "ram_available_gb": round(avail/2**30,1) if avail else None,
        "gpu": (devices[0].get("model") if devices else None),
        "gpu_status": gpu.get("detection_status"),
        "pressure": mem.get("pressure_level"),
    }

def render_resource_summary() -> str:
    s = resource_summary()
    if not s["available"]:
        return s["reason"]
    gpu = s["gpu"] or "مش مكتشف كارت شاشة منفصل"
    ram = (f"رام {s['ram_total_gb']} جيجا (متاح {s['ram_available_gb']})"
           if s["ram_total_gb"] else "حجم الرام مش معروف عندي")
    from eve.security import resource_guard
    guard = resource_guard(
        (s["ram_available_gb"] or 0) * 2**30 if s["ram_available_gb"]
        else None,
        (s["ram_total_gb"] or 0) * 2**30 if s["ram_total_gb"] else None)
    return (f"حالة جهازك: معالج {s['cpu'] or 'غير معروف'} "
            f"({s['cores'] or '?'} نواة)، {ram}، كارت الشاشة: {gpu}. "
            f"{guard['message_ar']} "
            "أنا بوزع مهامي على الموارد دي وبحافظ على هامش أمان، "
            "ولو رقيت الجهاز هكتشف التغيير وأعيد تقييم قدراتي.")
