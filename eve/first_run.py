"""First-run wizard logic for non-programmers.

Honest: EVE installer alone is NOT the whole intelligence. The local
LLM (~2.9GB download) is an external component installed by the wizard
with explicit approval, showing size and required disk space. No
GitHub/Python/manual commands for the owner.
"""
from __future__ import annotations
import json, shutil
from pathlib import Path

MODEL_DOWNLOAD_GB = 2.9
REQUIRED_FREE_GB = 5.0

def wizard_state(data_dir):
    p = Path(data_dir) / "first-run.json"
    if p.exists():
        try: return json.loads(p.read_text(encoding="utf-8"))
        except Exception: pass
    return {"done": False, "steps": {"model": "pending", "memory": "pending",
            "pairing": "pending", "autostart": "pending"}}

def wizard_plan(data_dir):
    free_gb = shutil.disk_usage(str(data_dir)).free / 1e9
    return {"model_download_gb": MODEL_DOWNLOAD_GB,
            "required_free_gb": REQUIRED_FREE_GB,
            "free_gb": round(free_gb, 1),
            "enough_space": free_gb >= REQUIRED_FREE_GB,
            "standalone_without_model": False,
            "note_ar": "المثبت لوحده مش الذكاء الكامل: النموذج المحلي حوالي ٢.٩ جيجا تنزيل، وهيتثبت من المعالج بموافقتك."}

def complete_step(data_dir, step):
    st = wizard_state(data_dir); st["steps"][step] = "done"
    st["done"] = all(v == "done" for v in st["steps"].values())
    p = Path(data_dir) / "first-run.json"; p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    return st

def autostart_entry(exe_path):
    """Windows Run-key value; installer writes it, owner can disable in EVE."""
    return {"key": r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
            "name": "EVE", "value": f'"{exe_path}" --central'}

def update_plan(current, latest):
    return {"current": current, "latest": latest,
            "update_available": latest > current,
            "keeps_data": True,
            "note_ar": "التحديث بيستبدل البرنامج بس، ذاكرتك وإعداداتك والنموذج بيفضلوا."}
