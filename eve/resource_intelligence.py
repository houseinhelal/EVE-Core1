"""EVE Resource Intelligence — adaptive monitoring and resource allocation.

One unified API sits between EVE's brain/tools and the machine:

    ri = ResourceIntelligence()
    decision = ri.request_resources("index_files", priority="low",
                                    est={"memory_mb": 512, "cpu_cores": 1})
    if decision.granted:
        ... do the work ...
        ri.release_resources(decision.grant_id,
                             actual={"memory_mb": 640, "cpu_cores": 1.2,
                                     "duration_s": 42})
    elif decision.deferred:
        # queued; ri.resume_deferred() / release_resources() re-checks it
        ...

What it does
------------
- **Adaptive monitoring** — the poll interval stretches when the machine is
  idle and stable, and shrinks under load / memory pressure / volatility.
  Sustained deviations are classified as *permanent* changes (baseline is
  moved); brief spikes that return to baseline are *temporary*.
- **Allocation** — priorities, total + per-priority concurrency caps, and a
  safety margin of RAM/CPU that ordinary work may never eat into (critical
  work may dip into it, never past what is actually available).
- **Defer / resume** — low-priority work that does not fit now is queued
  (highest priority first, FIFO inside a priority) and resumed when
  resources free up, instead of being dropped or crashing the machine.
- **Predictive planning** — ``estimate_task_cost`` predicts CPU/RAM/time for
  a task type from learned history (falling back to conservative built-in
  profiles), and ``plan`` orders a batch under the caps.
- **History learning** — predicted-vs-actual outcomes are persisted and
  fold into a bounded correction factor per task type.  If a policy change
  makes prediction error clearly worse, it is rolled back automatically
  (and the rollback is logged, never silent).
- **Upgrade detection** — hardware profiles are compared field by field;
  changes are written to a changelog persisted in SQLite and, when a path
  is configured, mirrored to JSON.
- **Graceful degradation** — under memory pressure EVE sheds load in steps
  (defer low priority, cut concurrency, shrink caches/batches, suggest a
  smaller model) instead of falling over.

Hardware data comes from ``eve.hardware_discovery`` when that module is
present (imported lazily and defensively — several plausible function
shapes are adapted); otherwise a minimal stdlib fallback (``os.cpu_count``,
``os.sysconf`` / ``/proc/meminfo`` / Windows ``GlobalMemoryStatusEx``,
``shutil.disk_usage``) is used.  Unknown values stay ``None`` and are
treated conservatively, never invented.

A ``snapshot_provider`` callable can be injected (tests, simulation); such
snapshots are labelled ``simulated`` so simulated numbers are never
mistaken for real measurements.

Standard library only.  No network, no external actions, thread-safe.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import platform
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from enum import IntEnum
from pathlib import Path
from statistics import median

__all__ = [
    "Priority", "ResourceEstimate", "ResourceSnapshot", "HardwareProfile",
    "Decision", "Policy", "ChangeReport", "UpgradeReport",
    "ResourceIntelligence", "fallback_snapshot", "fallback_profile",
    "compare_profiles", "coerce_priority", "coerce_estimate",
]


# ---------------------------------------------------------------------------
# Priorities, estimates, snapshots, profiles
# ---------------------------------------------------------------------------

class Priority(IntEnum):
    LOW = 10
    NORMAL = 50
    HIGH = 80
    CRITICAL = 100

    @classmethod
    def coerce(cls, value) -> "Priority":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            key = value.strip().lower()
            aliases = {"background": "low", "idle": "low", "medium": "normal",
                       "default": "normal", "urgent": "critical"}
            key = aliases.get(key, key)
            for member in cls:
                if member.name.lower() == key:
                    return member
            try:
                value = float(key)
            except ValueError:
                return cls.NORMAL
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            # Nearest band at or below the numeric level.
            chosen = cls.LOW
            for member in cls:
                if value >= member.value:
                    chosen = member
            return chosen
        return cls.NORMAL


def coerce_priority(value) -> Priority:
    return Priority.coerce(value)


def _finite(value, default=0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    return number if math.isfinite(number) else float(default)


@dataclass(frozen=True)
class ResourceEstimate:
    """What a task is expected to cost.  All fields are non-negative."""

    cpu_cores: float = 0.5
    memory_mb: float = 128.0
    duration_s: float = 5.0
    disk_mb: float = 0.0
    task_type: str = "generic"

    def __post_init__(self):
        for name in ("cpu_cores", "memory_mb", "duration_s", "disk_mb"):
            object.__setattr__(self, name, max(0.0, _finite(getattr(self, name))))
        object.__setattr__(self, "task_type",
                           str(self.task_type or "generic").strip().lower()
                           or "generic")

    def scaled(self, factor: float) -> "ResourceEstimate":
        factor = max(0.0, _finite(factor, 1.0))
        return replace(self, cpu_cores=self.cpu_cores * factor,
                       memory_mb=self.memory_mb * factor,
                       duration_s=self.duration_s * factor,
                       disk_mb=self.disk_mb * factor)

    def to_dict(self) -> dict:
        return {"cpu_cores": self.cpu_cores, "memory_mb": self.memory_mb,
                "duration_s": self.duration_s, "disk_mb": self.disk_mb,
                "task_type": self.task_type}


def coerce_estimate(est, task_type: str = "generic") -> ResourceEstimate:
    """Accept a ResourceEstimate, dict, object with attrs, or None."""
    if isinstance(est, ResourceEstimate):
        return est if est.task_type != "generic" or not task_type else \
            replace(est, task_type=task_type)
    if est is None:
        return ResourceEstimate(task_type=task_type)
    if isinstance(est, dict):
        get = est.get
    else:
        get = lambda key, default=None: getattr(est, key, default)  # noqa: E731
    return ResourceEstimate(
        cpu_cores=_finite(get("cpu_cores", get("cpu", 0.5)), 0.5),
        memory_mb=_finite(get("memory_mb", get("ram_mb", get("memory", 128.0))), 128.0),
        duration_s=_finite(get("duration_s", get("duration", 5.0)), 5.0),
        disk_mb=_finite(get("disk_mb", get("disk", 0.0))),
        task_type=str(get("task_type", get("kind", task_type)) or task_type),
    )


@dataclass(frozen=True)
class ResourceSnapshot:
    """One observation of the machine.  ``None`` = honestly unknown."""

    timestamp: float = 0.0
    cpu_total_cores: float | None = None
    cpu_used_fraction: float | None = None   # 0..1 of total capacity
    memory_total_mb: float | None = None
    memory_available_mb: float | None = None
    disk_free_mb: float | None = None
    source: str = "fallback"
    simulated: bool = False

    @property
    def memory_used_fraction(self) -> float | None:
        if not self.memory_total_mb or self.memory_available_mb is None:
            return None
        used = 1.0 - (self.memory_available_mb / self.memory_total_mb)
        return min(1.0, max(0.0, used))

    @property
    def cpu_available_cores(self) -> float | None:
        if self.cpu_total_cores is None:
            return None
        if self.cpu_used_fraction is None:
            return self.cpu_total_cores
        return max(0.0, self.cpu_total_cores *
                   (1.0 - min(1.0, max(0.0, self.cpu_used_fraction))))

    def to_dict(self) -> dict:
        return {"timestamp": self.timestamp,
                "cpu_total_cores": self.cpu_total_cores,
                "cpu_used_fraction": self.cpu_used_fraction,
                "cpu_available_cores": self.cpu_available_cores,
                "memory_total_mb": self.memory_total_mb,
                "memory_available_mb": self.memory_available_mb,
                "memory_used_fraction": self.memory_used_fraction,
                "disk_free_mb": self.disk_free_mb,
                "source": self.source, "simulated": self.simulated}


@dataclass(frozen=True)
class HardwareProfile:
    """The machine's identity for upgrade detection (capacity, not load)."""

    cpu_cores: float | None = None
    memory_total_mb: float | None = None
    disk_total_mb: float | None = None
    platform: str = ""
    cpu_model: str = ""
    gpu: str = ""
    source: str = "fallback"
    simulated: bool = False

    def to_dict(self) -> dict:
        return {"cpu_cores": self.cpu_cores,
                "memory_total_mb": self.memory_total_mb,
                "disk_total_mb": self.disk_total_mb,
                "platform": self.platform, "cpu_model": self.cpu_model,
                "gpu": self.gpu, "source": self.source,
                "simulated": self.simulated}

    @classmethod
    def from_dict(cls, data: dict) -> "HardwareProfile":
        data = data or {}
        return cls(cpu_cores=data.get("cpu_cores"),
                   memory_total_mb=data.get("memory_total_mb"),
                   disk_total_mb=data.get("disk_total_mb"),
                   platform=str(data.get("platform") or ""),
                   cpu_model=str(data.get("cpu_model") or ""),
                   gpu=str(data.get("gpu") or ""),
                   source=str(data.get("source") or "stored"),
                   simulated=bool(data.get("simulated")))

    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(
            {k: self.to_dict()[k] for k in
             ("cpu_cores", "memory_total_mb", "disk_total_mb", "platform",
              "cpu_model", "gpu")}, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


_NUMERIC_PROFILE_FIELDS = ("cpu_cores", "memory_total_mb", "disk_total_mb")
_TEXT_PROFILE_FIELDS = ("platform", "cpu_model", "gpu")


@dataclass(frozen=True)
class UpgradeReport:
    changed: bool
    is_upgrade: bool
    is_downgrade: bool
    changes: tuple = ()          # dicts: field/old/new/direction
    old: HardwareProfile | None = None
    new: HardwareProfile | None = None
    baseline_recorded: bool = False

    def to_dict(self) -> dict:
        return {"changed": self.changed, "is_upgrade": self.is_upgrade,
                "is_downgrade": self.is_downgrade,
                "changes": list(self.changes),
                "old": self.old.to_dict() if self.old else None,
                "new": self.new.to_dict() if self.new else None,
                "baseline_recorded": self.baseline_recorded}


def compare_profiles(old: HardwareProfile | None,
                     new: HardwareProfile) -> UpgradeReport:
    """Field-by-field profile comparison; small numeric jitter is ignored."""
    if old is None:
        return UpgradeReport(changed=False, is_upgrade=False,
                             is_downgrade=False, old=None, new=new,
                             baseline_recorded=True)
    changes = []
    ups = downs = 0
    for name in _NUMERIC_PROFILE_FIELDS:
        before, after = getattr(old, name), getattr(new, name)
        if before is None or after is None:
            continue
        # Ignore <2% (and <1 unit) reporting jitter, e.g. usable-RAM wobble.
        if abs(after - before) <= max(1.0, 0.02 * abs(before)):
            continue
        direction = "upgrade" if after > before else "downgrade"
        ups += direction == "upgrade"
        downs += direction == "downgrade"
        changes.append({"field": name, "old": before, "new": after,
                        "direction": direction})
    for name in _TEXT_PROFILE_FIELDS:
        before, after = getattr(old, name), getattr(new, name)
        if before and after and before != after:
            changes.append({"field": name, "old": before, "new": after,
                            "direction": "change"})
    return UpgradeReport(changed=bool(changes),
                         is_upgrade=bool(ups) and not downs,
                         is_downgrade=bool(downs) and not ups,
                         changes=tuple(changes), old=old, new=new)


# ---------------------------------------------------------------------------
# Policy + decisions
# ---------------------------------------------------------------------------

@dataclass
class Policy:
    safety_margin_fraction: float = 0.15     # of total RAM/CPU kept in reserve
    max_concurrency: int | None = None       # None -> derived from cores
    per_priority_caps: dict = field(default_factory=lambda: {
        Priority.LOW: 1, Priority.NORMAL: 3,
        Priority.HIGH: 3, Priority.CRITICAL: 2})
    # Memory-used fraction at which each degradation level starts.
    pressure_elevated: float = 0.70
    pressure_high: float = 0.85
    pressure_critical: float = 0.93
    # Adaptive monitoring interval bounds (seconds).
    min_interval_s: float = 0.5
    base_interval_s: float = 5.0
    max_interval_s: float = 60.0
    permanent_after_samples: int = 3         # sustained deviation => permanent
    change_threshold: float = 0.25           # relative deviation that counts
    learning_rate: float = 0.35
    correction_bounds: tuple = (0.25, 4.0)
    rollback_window: int = 5                 # outcomes judged together
    rollback_max_mean_error: float = 0.75     # mean |actual-pred|/pred
    version: int = 1

    def to_dict(self) -> dict:
        return {"safety_margin_fraction": self.safety_margin_fraction,
                "max_concurrency": self.max_concurrency,
                "per_priority_caps": {p.name.lower(): c for p, c in
                                      self.per_priority_caps.items()},
                "pressure_elevated": self.pressure_elevated,
                "pressure_high": self.pressure_high,
                "pressure_critical": self.pressure_critical,
                "version": self.version}


@dataclass(frozen=True)
class Decision:
    status: str                    # "grant" | "defer" | "deny"
    reason: str
    task_id: str
    task_type: str
    priority: Priority
    estimate: ResourceEstimate     # adjusted (learned) estimate used
    grant_id: str | None = None
    retry_after_s: float | None = None
    degradation_level: str = "normal"
    preempt_candidates: tuple = ()  # lower-priority grant ids, for critical
    simulated: bool = False

    @property
    def granted(self) -> bool:
        return self.status == "grant"

    @property
    def deferred(self) -> bool:
        return self.status == "defer"

    @property
    def denied(self) -> bool:
        return self.status == "deny"

    def to_dict(self) -> dict:
        return {"status": self.status, "reason": self.reason,
                "task_id": self.task_id, "task_type": self.task_type,
                "priority": self.priority.name.lower(),
                "estimate": self.estimate.to_dict(),
                "grant_id": self.grant_id,
                "retry_after_s": self.retry_after_s,
                "degradation_level": self.degradation_level,
                "preempt_candidates": list(self.preempt_candidates),
                "simulated": self.simulated}


@dataclass(frozen=True)
class ChangeReport:
    kind: str                      # "none" | "temporary" | "permanent"
    detail: str
    snapshot: ResourceSnapshot
    next_interval_s: float
    degradation_level: str = "normal"


# Conservative built-in cost profiles (8 GB RAM target machine).  Learned
# history overrides these per task type as real outcomes arrive.
_BUILTIN_PROFILES = {
    "generic": ResourceEstimate(0.5, 128, 5),
    "chat": ResourceEstimate(1.0, 512, 10),
    "llm_inference": ResourceEstimate(2.0, 2048, 30),
    "embedding": ResourceEstimate(1.0, 512, 15),
    "indexing": ResourceEstimate(1.0, 512, 60),
    "backup": ResourceEstimate(0.5, 256, 120, disk_mb=1024),
    "build": ResourceEstimate(2.0, 1024, 180, disk_mb=512),
    "media": ResourceEstimate(1.5, 768, 60),
    "scan": ResourceEstimate(1.0, 384, 90),
    "voice": ResourceEstimate(1.0, 512, 20),
    "browser": ResourceEstimate(1.0, 768, 30),
}


# ---------------------------------------------------------------------------
# Hardware access: optional eve.hardware_discovery, else stdlib fallback
# ---------------------------------------------------------------------------

def _ram_bytes() -> tuple[int | None, int | None]:
    """(total, available) RAM bytes via stdlib, or (None, None)."""
    total = available = None
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            total = int(pages) * int(page_size)
    except (ValueError, OSError, AttributeError):
        pass
    try:  # Linux
        for line in Path("/proc/meminfo").read_text(
                encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemTotal:") and total is None:
                total = int(line.split()[1]) * 1024
            elif line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
    except OSError:
        pass
    if sys.platform.startswith("win"):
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
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = _Status()
            status.dwLength = ctypes.sizeof(_Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(  # type: ignore[attr-defined]
                    ctypes.byref(status)):
                total = int(status.ullTotalPhys) or total
                available = int(status.ullAvailPhys)
        except Exception:
            pass
    return total, available


def fallback_snapshot(now: float | None = None) -> ResourceSnapshot:
    total, available = _ram_bytes()
    try:
        disk_free = shutil.disk_usage(Path.home()).free / (1024 * 1024)
    except OSError:
        disk_free = None
    cpu_used = None
    try:  # 1-minute load average as a rough used-fraction on POSIX
        cores = os.cpu_count() or 1
        cpu_used = min(1.0, os.getloadavg()[0] / cores)
    except (OSError, AttributeError):
        pass
    return ResourceSnapshot(
        timestamp=time.time() if now is None else now,
        cpu_total_cores=float(os.cpu_count() or 1),
        cpu_used_fraction=cpu_used,
        memory_total_mb=(total / (1024 * 1024)) if total else None,
        memory_available_mb=(available / (1024 * 1024))
        if available is not None else None,
        disk_free_mb=disk_free, source="fallback")


def fallback_profile() -> HardwareProfile:
    total, _ = _ram_bytes()
    try:
        disk_total = shutil.disk_usage(Path.home()).total / (1024 * 1024)
    except OSError:
        disk_total = None
    return HardwareProfile(
        cpu_cores=float(os.cpu_count() or 1),
        memory_total_mb=(total / (1024 * 1024)) if total else None,
        disk_total_mb=disk_total,
        platform=f"{platform.system()} {platform.machine()}".strip(),
        cpu_model=platform.processor() or "", source="fallback")


def _adapt_hardware_module(module, now: float):
    """Best-effort adaptation of eve.hardware_discovery, whatever its shape.

    Returns (snapshot_or_None, profile_or_None).  Any failure means "not
    usable" and the caller falls back — a broken/partial discovery module
    must never take resource allocation down with it.
    """
    snapshot = profile = None
    for name in ("current_snapshot", "get_snapshot", "snapshot",
                 "discover", "discover_hardware", "get_hardware_profile",
                 "hardware_profile", "profile", "probe"):
        fn = getattr(module, name, None)
        if not callable(fn):
            continue
        try:
            raw = fn()
        except Exception:
            continue
        if raw is None:
            continue
        data = raw.to_dict() if hasattr(raw, "to_dict") else raw
        if not isinstance(data, dict):
            data = {k: getattr(raw, k) for k in dir(raw)
                    if not k.startswith("_")
                    and not callable(getattr(raw, k, None))}
        # Flatten the nested section schema eve.hardware_discovery uses
        # (cpu/memory/storage/os/gpu dicts) into the flat spellings below.
        if isinstance(data, dict):
            flat = dict(data)
            cpu = data.get("cpu") if isinstance(data.get("cpu"), dict) else {}
            memory = (data.get("memory")
                      if isinstance(data.get("memory"), dict) else {})
            storage = (data.get("storage")
                       if isinstance(data.get("storage"), dict) else {})
            os_info = data.get("os") if isinstance(data.get("os"), dict) else {}
            gpu = data.get("gpu") if isinstance(data.get("gpu"), dict) else {}
            devices = gpu.get("devices") or []
            first_gpu = devices[0] if devices and isinstance(devices[0], dict) else {}
            flat.setdefault("cpu_cores", cpu.get("logical_threads")
                            or cpu.get("physical_cores")
                            or cpu.get("available_threads"))
            flat.setdefault("cpu_model", cpu.get("model"))
            flat.setdefault("cpu_used_fraction",
                            cpu.get("utilization_percent"))
            flat.setdefault("memory_total_mb", memory.get("total_bytes"))
            flat.setdefault("memory_available_mb",
                            memory.get("available_bytes"))
            flat.setdefault("disk_total_mb", storage.get("total_bytes"))
            flat.setdefault("disk_free_mb", storage.get("available_bytes"))
            flat.setdefault("platform", os_info.get("platform")
                            or data.get("platform_kind"))
            if isinstance(flat.get("gpu"), dict):
                flat["gpu"] = (first_gpu.get("name")
                               or first_gpu.get("model") or "")
            data = flat
        # Normalise the many plausible key spellings / units (bytes vs MB).
        def pick(*keys):
            for key in keys:
                if data.get(key) is not None:
                    return data[key]
            return None

        def mb(value, key_hint=""):
            if value is None:
                return None
            value = _finite(value)
            # Values that large are bytes, not MB.
            return value / (1024 * 1024) if value > 4_000_000 else value

        cores = pick("cpu_total_cores", "cpu_cores", "cores", "cpu_count",
                     "logical_cores")
        mem_total = mb(pick("memory_total_mb", "ram_total_mb",
                            "total_memory_mb", "memory_total",
                            "ram_total_bytes", "total_ram"))
        mem_avail = mb(pick("memory_available_mb", "ram_available_mb",
                            "available_memory_mb", "memory_available",
                            "ram_available_bytes", "available_ram",
                            "free_memory_mb"))
        cpu_used = pick("cpu_used_fraction", "cpu_fraction", "cpu_load")
        if cpu_used is not None:
            cpu_used = _finite(cpu_used)
            if cpu_used > 1.0:            # percent spelling
                cpu_used /= 100.0
        if cores is not None or mem_total is not None:
            profile = HardwareProfile(
                cpu_cores=_finite(cores) or None,
                memory_total_mb=mem_total,
                disk_total_mb=mb(pick("disk_total_mb", "disk_total",
                                      "storage_total_mb")),
                platform=str(pick("platform", "os", "system") or ""),
                cpu_model=str(pick("cpu_model", "cpu_name", "processor") or ""),
                gpu=str(pick("gpu", "gpu_model") or ""),
                source="hardware_discovery")
            snapshot = ResourceSnapshot(
                timestamp=now, cpu_total_cores=_finite(cores) or None,
                cpu_used_fraction=cpu_used, memory_total_mb=mem_total,
                memory_available_mb=mem_avail,
                disk_free_mb=mb(pick("disk_free_mb", "disk_free",
                                     "free_disk_mb")),
                source="hardware_discovery")
            break
    return snapshot, profile


# ---------------------------------------------------------------------------
# The unified Resource Intelligence
# ---------------------------------------------------------------------------

class ResourceIntelligence:
    def __init__(self, db_path=None, changelog_json_path=None,
                 snapshot_provider=None, profile_provider=None,
                 policy: Policy | None = None, clock=time.time):
        self.policy = policy or Policy()
        self._clock = clock
        self._snapshot_provider = snapshot_provider
        self._profile_provider = profile_provider
        self._changelog_json_path = (Path(changelog_json_path)
                                     if changelog_json_path else None)
        self._lock = threading.RLock()
        self._running: dict[str, dict] = {}       # grant_id -> allocation
        self._deferred: list[dict] = []           # queued requests
        self._hooks: dict[str, list] = {}
        self._samples: deque[ResourceSnapshot] = deque(maxlen=60)
        self._baseline: ResourceSnapshot | None = None
        self._deviation_streak = 0
        self._corrections: dict[str, float] = {}
        # A policy "trial": corrections snapshot + baseline error taken
        # before a learning adjustment, judged on the next window of
        # outcomes made under the new policy.  Bad trial => rollback.
        self._trial: dict | None = None
        self._recent_errors: deque[float] = deque(
            maxlen=max(20, self.policy.rollback_window * 4))
        self._hardware_source = "injected" if snapshot_provider else "fallback"
        self._hw_cache: tuple | None = None  # (module id, ts, snapshot, profile)
        self._db = sqlite3.connect(str(db_path) if db_path else ":memory:",
                                   check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._init_db()
        self._load_corrections()

    # -- persistence -------------------------------------------------------
    def _init_db(self):
        with self._lock, self._db:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS ri_history (
                    id INTEGER PRIMARY KEY, ts REAL, task_type TEXT,
                    predicted TEXT, actual TEXT, error REAL);
                CREATE TABLE IF NOT EXISTS ri_changelog (
                    id INTEGER PRIMARY KEY, ts REAL, kind TEXT, detail TEXT);
                CREATE TABLE IF NOT EXISTS ri_profiles (
                    id INTEGER PRIMARY KEY, ts REAL, fingerprint TEXT,
                    profile TEXT);
                CREATE TABLE IF NOT EXISTS ri_policy (
                    task_type TEXT PRIMARY KEY, correction REAL);
            """)

    def _load_corrections(self):
        try:
            for row in self._db.execute(
                    "SELECT task_type, correction FROM ri_policy"):
                self._corrections[row["task_type"]] = _finite(
                    row["correction"], 1.0)
        except sqlite3.Error:
            pass

    def _log(self, kind: str, detail: dict):
        entry = {"ts": self._clock(), "kind": kind, "detail": detail}
        try:
            with self._db:
                self._db.execute(
                    "INSERT INTO ri_changelog (ts, kind, detail) "
                    "VALUES (?, ?, ?)",
                    (entry["ts"], kind, json.dumps(detail, ensure_ascii=False)))
        except sqlite3.Error:
            pass
        if self._changelog_json_path is not None:
            try:
                existing = []
                if self._changelog_json_path.exists():
                    existing = json.loads(self._changelog_json_path.read_text(
                        encoding="utf-8")) or []
                existing.append(entry)
                tmp = self._changelog_json_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(existing, ensure_ascii=False,
                                          indent=2), encoding="utf-8")
                tmp.replace(self._changelog_json_path)
            except (OSError, ValueError):
                pass
        return entry

    def changelog(self, limit: int = 100) -> list[dict]:
        rows = self._db.execute(
            "SELECT ts, kind, detail FROM ri_changelog ORDER BY id DESC "
            "LIMIT ?", (int(limit),)).fetchall()
        return [{"ts": r["ts"], "kind": r["kind"],
                 "detail": json.loads(r["detail"])} for r in reversed(rows)]

    def export_changelog_json(self, path) -> Path:
        path = Path(path)
        path.write_text(json.dumps(self.changelog(limit=10000),
                                   ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return path

    def close(self):
        with self._lock:
            self._db.close()

    # -- hooks -------------------------------------------------------------
    def register_hook(self, event: str, callback):
        """Events: grant, defer, deny, release, resume, degradation,
        permanent_change, temporary_change, upgrade, rollback."""
        with self._lock:
            self._hooks.setdefault(event, []).append(callback)
        return callback

    def _emit(self, event: str, payload):
        for callback in list(self._hooks.get(event, ())):
            try:
                callback(payload)
            except Exception:
                pass  # a broken hook must never break allocation

    # -- hardware / snapshots ---------------------------------------------
    def current_snapshot(self) -> ResourceSnapshot:
        now = self._clock()
        if self._snapshot_provider is not None:
            raw = self._snapshot_provider()
            return self._coerce_snapshot(raw, now, simulated=True)
        snapshot, _ = self._from_hardware_discovery(now)
        if snapshot is not None:
            # Fill gaps (e.g. available RAM) from the fallback, honestly.
            fb = fallback_snapshot(now)
            return replace(
                snapshot,
                cpu_used_fraction=snapshot.cpu_used_fraction
                if snapshot.cpu_used_fraction is not None
                else fb.cpu_used_fraction,
                memory_available_mb=snapshot.memory_available_mb
                if snapshot.memory_available_mb is not None
                else fb.memory_available_mb,
                disk_free_mb=snapshot.disk_free_mb
                if snapshot.disk_free_mb is not None else fb.disk_free_mb)
        return fallback_snapshot(now)

    def current_profile(self) -> HardwareProfile:
        if self._profile_provider is not None:
            raw = self._profile_provider()
            if isinstance(raw, HardwareProfile):
                return raw
            profile = HardwareProfile.from_dict(raw if isinstance(raw, dict)
                                                else {})
            return replace(profile, simulated=True)
        if self._snapshot_provider is not None:
            snap = self.current_snapshot()
            return HardwareProfile(cpu_cores=snap.cpu_total_cores,
                                   memory_total_mb=snap.memory_total_mb,
                                   source="injected", simulated=True)
        _, profile = self._from_hardware_discovery(self._clock())
        return profile if profile is not None else fallback_profile()

    def _from_hardware_discovery(self, now):
        try:
            module = importlib.import_module("eve.hardware_discovery")
        except Exception:
            self._hardware_source = "fallback"
            return None, None
        cache = self._hw_cache
        if cache and cache[0] == id(module) and now - cache[1] < 1.0:
            return cache[2], cache[3]
        snapshot, profile = _adapt_hardware_module(module, now)
        self._hw_cache = (id(module), now, snapshot, profile)
        self._hardware_source = ("hardware_discovery" if snapshot
                                 else "fallback")
        return snapshot, profile

    @staticmethod
    def _coerce_snapshot(raw, now, simulated=False) -> ResourceSnapshot:
        if isinstance(raw, ResourceSnapshot):
            return replace(raw, timestamp=raw.timestamp or now,
                           simulated=raw.simulated or simulated)
        data = raw if isinstance(raw, dict) else {}
        return ResourceSnapshot(
            timestamp=_finite(data.get("timestamp"), now) or now,
            cpu_total_cores=data.get("cpu_total_cores", data.get("cpu_cores")),
            cpu_used_fraction=data.get("cpu_used_fraction"),
            memory_total_mb=data.get("memory_total_mb"),
            memory_available_mb=data.get("memory_available_mb"),
            disk_free_mb=data.get("disk_free_mb"),
            source=str(data.get("source") or "injected"),
            simulated=bool(data.get("simulated", simulated)))

    @property
    def hardware_source(self) -> str:
        return self._hardware_source

    # -- adaptive monitoring ----------------------------------------------
    def degradation_level(self, snapshot: ResourceSnapshot | None = None) -> str:
        snap = snapshot or self.current_snapshot()
        used = snap.memory_used_fraction
        if used is None:      # unknown RAM: judge by CPU, stay cautious
            cpu = snap.cpu_used_fraction or 0.0
            return "elevated" if cpu >= 0.9 else "normal"
        if used >= self.policy.pressure_critical:
            return "critical"
        if used >= self.policy.pressure_high:
            return "high"
        if used >= self.policy.pressure_elevated:
            return "elevated"
        return "normal"

    def degradation_plan(self, snapshot: ResourceSnapshot | None = None) -> dict:
        """Graceful-degradation steps for the current pressure level."""
        snap = snapshot or self.current_snapshot()
        level = self.degradation_level(snap)
        plans = {
            "normal": [],
            "elevated": ["defer_new_low_priority_if_large",
                         "shrink_caches"],
            "high": ["defer_low_priority", "halve_concurrency",
                     "shrink_caches", "reduce_batch_sizes",
                     "prefer_smaller_model"],
            "critical": ["defer_low_and_normal_priority",
                         "concurrency_one", "drop_caches",
                         "smallest_model_only", "pause_background_work"],
        }
        return {"level": level, "actions": plans[level],
                "memory_used_fraction": snap.memory_used_fraction,
                "effective_concurrency_cap": self._effective_cap(snap),
                "simulated": snap.simulated}

    def _effective_cap(self, snap: ResourceSnapshot) -> int:
        cap = self.policy.max_concurrency
        if cap is None:
            cap = max(1, int(snap.cpu_total_cores or 2))
        level = self.degradation_level(snap)
        if level == "critical":
            return 1
        if level == "high":
            return max(1, cap // 2)
        return max(1, cap)

    def next_monitor_interval(self, snapshot: ResourceSnapshot | None = None) -> float:
        """Idle+stable => poll rarely; load/pressure/volatility => often."""
        snap = snapshot or self.current_snapshot()
        p = self.policy
        cpu = snap.cpu_used_fraction
        mem = snap.memory_used_fraction
        load = max(cpu or 0.0, mem or 0.0)
        if load >= 0.9:
            interval = p.min_interval_s
        elif load >= 0.75:
            interval = p.base_interval_s / 2.5
        elif load >= 0.5:
            interval = p.base_interval_s
        elif load >= 0.25:
            interval = p.base_interval_s * 3
        else:
            interval = p.base_interval_s * 6
        # Volatility: recent samples swinging => watch more closely.
        recent = [s.memory_used_fraction for s in list(self._samples)[-5:]
                  if s.memory_used_fraction is not None]
        if len(recent) >= 3 and (max(recent) - min(recent)) > 0.2:
            interval /= 2
        # Long stability => back off further.
        if len(self._samples) >= 10 and load < 0.25:
            stable = [s.memory_used_fraction for s in list(self._samples)[-10:]
                      if s.memory_used_fraction is not None]
            if len(stable) >= 5 and (max(stable) - min(stable)) < 0.05:
                interval *= 1.5
        return min(p.max_interval_s, max(p.min_interval_s, interval))

    def monitor_once(self, snapshot: ResourceSnapshot | None = None) -> ChangeReport:
        """Take one sample; classify deviation as temporary vs permanent.

        A deviation beyond ``change_threshold`` from the baseline that
        persists for ``permanent_after_samples`` consecutive samples moves
        the baseline (permanent change, e.g. a new heavy service or an
        upgrade).  A deviation that returns before that is temporary.
        """
        with self._lock:
            snap = snapshot or self.current_snapshot()
            self._samples.append(snap)
            interval = self.next_monitor_interval(snap)
            level = self.degradation_level(snap)
            if self._baseline is None:
                self._baseline = snap
                return ChangeReport("none", "baseline established", snap,
                                    interval, level)
            deviation = self._deviation(self._baseline, snap)
            if deviation < self.policy.change_threshold:
                kind = "temporary" if self._deviation_streak else "none"
                detail = ("spike returned to baseline" if kind == "temporary"
                          else "within baseline")
                self._deviation_streak = 0
                if kind == "temporary":
                    self._emit("temporary_change", snap)
                return ChangeReport(kind, detail, snap, interval, level)
            self._deviation_streak += 1
            if self._deviation_streak >= self.policy.permanent_after_samples:
                old = self._baseline
                self._baseline = snap
                self._deviation_streak = 0
                detail = (f"sustained deviation {deviation:.0%} for "
                          f"{self.policy.permanent_after_samples} samples; "
                          "baseline moved")
                self._log("permanent_change",
                          {"detail": detail, "old": old.to_dict(),
                           "new": snap.to_dict()})
                self._emit("permanent_change", snap)
                return ChangeReport("permanent", detail, snap, interval, level)
            return ChangeReport(
                "temporary",
                f"deviation {deviation:.0%} "
                f"({self._deviation_streak}/"
                f"{self.policy.permanent_after_samples} samples)",
                snap, interval, level)

    @staticmethod
    def _deviation(baseline: ResourceSnapshot, snap: ResourceSnapshot) -> float:
        parts = []
        for attr in ("memory_used_fraction", "cpu_used_fraction"):
            before, after = getattr(baseline, attr), getattr(snap, attr)
            if before is not None and after is not None:
                parts.append(abs(after - before))
        # Capacity itself changing (RAM/cores) is always a real deviation.
        for attr in ("memory_total_mb", "cpu_total_cores"):
            before, after = getattr(baseline, attr), getattr(snap, attr)
            if before and after:
                parts.append(abs(after - before) / before)
        return max(parts) if parts else 0.0

    # -- predictive planning + history learning ---------------------------
    def correction_factor(self, task_type: str) -> float:
        return self._corrections.get(str(task_type).lower(), 1.0)

    def estimate_task_cost(self, task_type: str = "generic",
                           base=None, size_hint: float = 1.0) -> ResourceEstimate:
        """Predict a task's cost: learned history > caller base > profile."""
        task_type = str(task_type or "generic").lower()
        history = self._history_actuals(task_type)
        if base is not None:
            estimate = coerce_estimate(base, task_type).scaled(
                self.correction_factor(task_type))
        elif history:
            estimate = ResourceEstimate(
                cpu_cores=median(h["cpu_cores"] for h in history),
                memory_mb=median(h["memory_mb"] for h in history),
                duration_s=median(h["duration_s"] for h in history),
                disk_mb=median(h["disk_mb"] for h in history),
                task_type=task_type)
        else:
            profile = _BUILTIN_PROFILES.get(task_type,
                                            _BUILTIN_PROFILES["generic"])
            estimate = replace(profile, task_type=task_type).scaled(
                self.correction_factor(task_type))
        if size_hint and size_hint != 1.0:
            estimate = estimate.scaled(max(0.0, _finite(size_hint, 1.0)))
        return estimate

    def _history_actuals(self, task_type: str, limit: int = 50) -> list[dict]:
        rows = self._db.execute(
            "SELECT actual FROM ri_history WHERE task_type = ? "
            "ORDER BY id DESC LIMIT ?", (task_type, limit)).fetchall()
        out = []
        for row in rows:
            try:
                actual = json.loads(row["actual"])
                out.append({k: _finite(actual.get(k)) for k in
                            ("cpu_cores", "memory_mb", "duration_s", "disk_mb")})
            except (ValueError, AttributeError):
                continue
        return out

    def plan(self, tasks) -> dict:
        """Order a batch by priority and pack it under the caps.

        Each task: str, or dict with task/task_type/priority/est.  Returns
        waves that can run concurrently plus total predicted time/peak RAM.
        """
        snap = self.current_snapshot()
        cap = self._effective_cap(snap)
        items = []
        for index, task in enumerate(tasks or []):
            task_id, task_type, priority, est = self._parse_task(task, None, None)
            items.append({"task_id": task_id, "task_type": task_type,
                          "priority": priority, "index": index,
                          "estimate": self.estimate_task_cost(task_type, est)})
        items.sort(key=lambda i: (-i["priority"].value, i["index"]))
        waves, wave = [], []
        for item in items:
            if len(wave) >= cap:
                waves.append(wave)
                wave = []
            wave.append(item)
        if wave:
            waves.append(wave)
        return {
            "waves": [[{"task_id": i["task_id"],
                        "priority": i["priority"].name.lower(),
                        "estimate": i["estimate"].to_dict()} for i in w]
                      for w in waves],
            "predicted_total_duration_s": sum(
                max((i["estimate"].duration_s for i in w), default=0.0)
                for w in waves),
            "predicted_peak_memory_mb": max(
                (sum(i["estimate"].memory_mb for i in w) for w in waves),
                default=0.0),
            "concurrency_cap": cap,
            "degradation_level": self.degradation_level(snap),
            "simulated": snap.simulated,
        }

    def record_outcome(self, task_type: str, predicted, actual) -> dict:
        """Learn from one finished task; auto-rollback a harmful policy."""
        with self._lock:
            task_type = str(task_type or "generic").lower()
            pred = coerce_estimate(predicted, task_type)
            act = coerce_estimate(actual, task_type)
            errors = []
            ratios = []
            for name in ("memory_mb", "cpu_cores", "duration_s"):
                p, a = getattr(pred, name), getattr(act, name)
                if p > 0:
                    errors.append(abs(a - p) / p)
                    ratios.append(a / p)
            error = sum(errors) / len(errors) if errors else 0.0
            with self._db:
                self._db.execute(
                    "INSERT INTO ri_history (ts, task_type, predicted, "
                    "actual, error) VALUES (?, ?, ?, ?, ?)",
                    (self._clock(), task_type, json.dumps(pred.to_dict()),
                     json.dumps(act.to_dict()), error))
            self._recent_errors.append(error)
            rolled_back = self._evaluate_trial(error)
            adjustment = None
            if ratios and not rolled_back:
                # Move the correction toward the observed ratio (EMA),
                # bounded so one wild task cannot wreck future estimates.
                observed = median(ratios)
                current = self.correction_factor(task_type)
                target = current * observed
                lo, hi = self.policy.correction_bounds
                new = min(hi, max(lo, current + self.policy.learning_rate
                                   * (target - current)))
                if abs(new - current) > 1e-9:
                    if self._trial is None:
                        self._trial = {
                            "snapshot": dict(self._corrections),
                            "baseline_error": self._mean_recent_error()
                            if self._mean_recent_error() is not None
                            else error,
                            "errors": []}
                    self._corrections[task_type] = new
                    self.policy.version += 1
                    with self._db:
                        self._db.execute(
                            "INSERT INTO ri_policy (task_type, correction) "
                            "VALUES (?, ?) ON CONFLICT(task_type) DO UPDATE "
                            "SET correction = excluded.correction",
                            (task_type, new))
                    adjustment = {"task_type": task_type, "from": current,
                                  "to": new, "observed_ratio": observed}
            return {"task_type": task_type, "error": error,
                    "adjustment": adjustment, "rolled_back": rolled_back,
                    "correction_factor": self.correction_factor(task_type),
                    "policy_version": self.policy.version}

    def _mean_recent_error(self) -> float | None:
        window = list(self._recent_errors)[-self.policy.rollback_window:]
        return sum(window) / len(window) if window else None

    def _evaluate_trial(self, latest_error: float | None = None) -> bool:
        """Judge a learning trial on outcomes made under the new policy.

        Rollback requires sustained harm: a full window of outcomes whose
        mean *and* median error exceed the threshold and are clearly worse
        than the baseline error before the adjustment.  One outlier, or
        errors that stay bad because the caller kept passing the same
        unadjusted prediction while the correction was still converging
        within the window, does not trigger it on its own.
        """
        if self._trial is None:
            return False
        if latest_error is not None:
            self._trial["errors"].append(latest_error)
        errors = self._trial["errors"]
        if len(errors) < self.policy.rollback_window:
            return False
        window = errors[-self.policy.rollback_window:]
        mean_error = sum(window) / len(window)
        median_error = median(window)
        baseline = self._trial["baseline_error"]
        snapshot = self._trial["snapshot"]
        self._trial = None  # trial decided either way
        harmful = (mean_error > self.policy.rollback_max_mean_error
                   and median_error > self.policy.rollback_max_mean_error
                   and mean_error > baseline + 0.25
                   and snapshot != self._corrections)
        if not harmful:
            return False
        self._corrections = dict(snapshot)
        self.policy.version += 1
        with self._db:
            self._db.execute("DELETE FROM ri_policy")
            self._db.executemany(
                "INSERT INTO ri_policy (task_type, correction) VALUES (?, ?)",
                list(self._corrections.items()))
        self._log("policy_rollback",
                  {"mean_error": mean_error, "median_error": median_error,
                   "baseline_error": baseline,
                   "restored_corrections": dict(self._corrections),
                   "policy_version": self.policy.version})
        self._emit("rollback", {"mean_error": mean_error})
        return True

    def check_policy_health(self) -> dict:
        with self._lock:
            rolled = self._evaluate_trial()
            return {"rolled_back": rolled,
                    "mean_recent_error": self._mean_recent_error(),
                    "corrections": dict(self._corrections),
                    "policy_version": self.policy.version}

    # -- allocation: the unified API ---------------------------------------
    @staticmethod
    def _parse_task(task, priority, est):
        task_id = task_type = None
        if isinstance(task, dict):
            task_id = (task.get("task_id") or task.get("id")
                       or task.get("name") or task.get("task"))
            task_type = task.get("task_type") or task.get("kind") or task.get("type")
            if priority is None:
                priority = task.get("priority")
            if est is None:
                est = task.get("est") or task.get("estimate")
        elif isinstance(task, str):
            task_id = task_type = task
        elif task is not None:
            task_id = getattr(task, "task_id", None) or getattr(task, "name", None)
            task_type = getattr(task, "task_type", None) or getattr(task, "kind", None)
            if priority is None:
                priority = getattr(task, "priority", None)
            if est is None:
                est = getattr(task, "est", None) or getattr(task, "estimate", None)
        task_type = str(task_type or "generic").lower()
        task_id = str(task_id or task_type)
        return task_id, task_type, Priority.coerce(
            priority if priority is not None else Priority.NORMAL), est

    def request_resources(self, task, priority=None, est=None) -> Decision:
        """Grant / defer / deny resources for one task, always with a reason.

        Deny = it can never fit this machine (or disk).  Defer = it could
        fit later (pressure, caps, safety margin) and is queued for resume.
        """
        with self._lock:
            task_id, task_type, prio, raw_est = self._parse_task(
                task, priority, est)
            estimate = self.estimate_task_cost(task_type, raw_est)
            snap = self.current_snapshot()
            decision = self._decide(task_id, task_type, prio, estimate, snap)
            if decision.deferred:
                self._deferred.append(
                    {"task_id": task_id, "task_type": task_type,
                     "priority": prio, "estimate": estimate,
                     "queued_at": self._clock()})
            self._emit(decision.status, decision)
            if decision.degradation_level in ("high", "critical"):
                self._emit("degradation", self.degradation_plan(snap))
            return decision

    def _decide(self, task_id, task_type, prio, estimate, snap) -> Decision:
        level = self.degradation_level(snap)
        margin = self.policy.safety_margin_fraction

        def make(status, reason, **kw):
            return Decision(status=status, reason=reason, task_id=task_id,
                            task_type=task_type, priority=prio,
                            estimate=estimate, degradation_level=level,
                            simulated=snap.simulated, **kw)

        # Hard capacity: never fits, even on an idle machine -> deny.
        if (snap.memory_total_mb and
                estimate.memory_mb > snap.memory_total_mb * (1 - margin)
                and prio is not Priority.CRITICAL):
            return make("deny",
                        f"needs {estimate.memory_mb:.0f} MB RAM, more than "
                        f"this machine can safely give "
                        f"({snap.memory_total_mb * (1 - margin):.0f} MB of "
                        f"{snap.memory_total_mb:.0f} MB after safety margin)")
        if snap.memory_total_mb and estimate.memory_mb > snap.memory_total_mb:
            return make("deny",
                        f"needs {estimate.memory_mb:.0f} MB RAM, more than "
                        f"the machine's total {snap.memory_total_mb:.0f} MB")
        if (snap.cpu_total_cores and
                estimate.cpu_cores > snap.cpu_total_cores * 2):
            return make("deny",
                        f"needs {estimate.cpu_cores:.1f} CPU cores, far "
                        f"beyond this machine's {snap.cpu_total_cores:.0f}")
        if snap.disk_free_mb is not None and estimate.disk_mb > snap.disk_free_mb:
            return make("deny",
                        f"needs {estimate.disk_mb:.0f} MB disk, only "
                        f"{snap.disk_free_mb:.0f} MB free")

        # Graceful degradation gates.
        if level == "critical" and prio in (Priority.LOW, Priority.NORMAL):
            return make("defer",
                        "memory pressure is critical; low/normal work is "
                        "paused until pressure drops",
                        retry_after_s=self.next_monitor_interval(snap))
        if level == "high" and prio is Priority.LOW:
            return make("defer",
                        "memory pressure is high; low-priority work is "
                        "deferred to protect interactive work",
                        retry_after_s=self.next_monitor_interval(snap))

        # Concurrency caps (total, degradation-adjusted, and per-priority).
        cap = self._effective_cap(snap)
        if len(self._running) >= cap:
            return make("defer",
                        f"concurrency cap reached ({len(self._running)}/{cap} "
                        f"tasks running at degradation level '{level}')",
                        retry_after_s=self.next_monitor_interval(snap),
                        preempt_candidates=self._preempt_candidates(prio))
        prio_cap = self.policy.per_priority_caps.get(prio)
        if prio_cap is not None:
            same = sum(1 for a in self._running.values()
                       if a["priority"] is prio)
            if same >= prio_cap:
                return make("defer",
                            f"{prio.name.lower()}-priority concurrency cap "
                            f"reached ({same}/{prio_cap})",
                            retry_after_s=self.next_monitor_interval(snap),
                            preempt_candidates=self._preempt_candidates(prio))

        # Fit against what's actually free, minus running allocations and
        # the safety margin (high priority may use half of it, critical
        # all of it, low/normal none of it).
        allocated_mem = sum(a["estimate"].memory_mb
                            for a in self._running.values())
        allocated_cpu = sum(a["estimate"].cpu_cores
                            for a in self._running.values())
        if snap.memory_available_mb is not None:
            margin_share = {Priority.CRITICAL: 0.0, Priority.HIGH: 0.5}.get(
                prio, 1.0)
            reserve = margin_share * margin * (
                snap.memory_total_mb or snap.memory_available_mb)
            usable = snap.memory_available_mb - allocated_mem - reserve
            if estimate.memory_mb > usable:
                return make(
                    "defer",
                    f"needs {estimate.memory_mb:.0f} MB RAM but only "
                    f"{max(0.0, usable):.0f} MB is usable now "
                    f"({snap.memory_available_mb:.0f} MB available, "
                    f"{allocated_mem:.0f} MB allocated, "
                    f"{reserve:.0f} MB safety margin)",
                    retry_after_s=self.next_monitor_interval(snap),
                    preempt_candidates=self._preempt_candidates(prio))
        if snap.cpu_available_cores is not None:
            reserve_cpu = {Priority.CRITICAL: 0.0,
                           Priority.HIGH: 0.5}.get(prio, 1.0) * margin * (
                snap.cpu_total_cores or 0.0)
            usable_cpu = snap.cpu_available_cores - allocated_cpu - reserve_cpu
            if estimate.cpu_cores > usable_cpu and prio is Priority.LOW:
                return make("defer",
                            f"needs {estimate.cpu_cores:.1f} CPU cores but "
                            f"only {max(0.0, usable_cpu):.1f} are usable now",
                            retry_after_s=self.next_monitor_interval(snap))

        grant_id = uuid.uuid4().hex[:12]
        self._running[grant_id] = {
            "grant_id": grant_id, "task_id": task_id,
            "task_type": task_type, "priority": prio, "estimate": estimate,
            "granted_at": self._clock()}
        return make("grant",
                    f"fits within caps and safety margin at degradation "
                    f"level '{level}'", grant_id=grant_id)

    def _preempt_candidates(self, prio: Priority) -> tuple:
        if prio not in (Priority.HIGH, Priority.CRITICAL):
            return ()
        return tuple(gid for gid, a in self._running.items()
                     if a["priority"].value < prio.value)

    def release_resources(self, grant_id: str, actual=None) -> dict:
        """Free a grant, optionally learn from its actual cost, resume queue."""
        with self._lock:
            allocation = self._running.pop(grant_id, None)
            if allocation is None:
                return {"released": False, "reason": "unknown grant_id",
                        "resumed": []}
            learning = None
            if actual is not None:
                learning = self.record_outcome(
                    allocation["task_type"], allocation["estimate"], actual)
            self._emit("release", allocation)
            resumed = self.resume_deferred()
            return {"released": True, "task_id": allocation["task_id"],
                    "learning": learning,
                    "resumed": [d.to_dict() for d in resumed]}

    def resume_deferred(self) -> list[Decision]:
        """Re-check the deferred queue, highest priority first."""
        with self._lock:
            if not self._deferred:
                return []
            snap = self.current_snapshot()
            queue = sorted(self._deferred,
                           key=lambda q: (-q["priority"].value,
                                          q["queued_at"]))
            self._deferred = []
            resumed = []
            for item in queue:
                decision = self._decide(item["task_id"], item["task_type"],
                                        item["priority"], item["estimate"],
                                        snap)
                if decision.granted:
                    resumed.append(decision)
                    self._emit("resume", decision)
                    self._emit("grant", decision)
                elif decision.deferred:
                    self._deferred.append(item)
                # Denied on re-check (machine shrank): drop, but say so.
                else:
                    self._log("deferred_dropped",
                              {"task_id": item["task_id"],
                               "reason": decision.reason})
                    self._emit("deny", decision)
            return resumed

    def cancel_deferred(self, task_id: str) -> bool:
        with self._lock:
            before = len(self._deferred)
            self._deferred = [q for q in self._deferred
                              if q["task_id"] != task_id]
            return len(self._deferred) < before

    # -- upgrade detection --------------------------------------------------
    def check_for_upgrade(self, profile: HardwareProfile | dict | None = None
                          ) -> UpgradeReport:
        """Compare against the last persisted profile; persist + changelog."""
        with self._lock:
            if profile is None:
                new = self.current_profile()
            elif isinstance(profile, HardwareProfile):
                new = profile
            else:
                new = HardwareProfile.from_dict(profile)
            row = self._db.execute(
                "SELECT profile FROM ri_profiles ORDER BY id DESC LIMIT 1"
            ).fetchone()
            old = (HardwareProfile.from_dict(json.loads(row["profile"]))
                   if row else None)
            report = compare_profiles(old, new)
            if old is None or report.changed:
                with self._db:
                    self._db.execute(
                        "INSERT INTO ri_profiles (ts, fingerprint, profile) "
                        "VALUES (?, ?, ?)",
                        (self._clock(), new.fingerprint,
                         json.dumps(new.to_dict())))
                kind = ("baseline" if old is None else
                        "upgrade" if report.is_upgrade else
                        "downgrade" if report.is_downgrade else
                        "hardware_change")
                self._log(kind, report.to_dict())
                if report.changed:
                    self._emit("upgrade", report)
            return report

    # -- status -------------------------------------------------------------
    def status(self) -> dict:
        with self._lock:
            snap = self.current_snapshot()
            return {
                "snapshot": snap.to_dict(),
                "hardware_source": self._hardware_source,
                "degradation": self.degradation_plan(snap),
                "next_monitor_interval_s": self.next_monitor_interval(snap),
                "running": [{"grant_id": a["grant_id"],
                             "task_id": a["task_id"],
                             "priority": a["priority"].name.lower(),
                             "estimate": a["estimate"].to_dict()}
                            for a in self._running.values()],
                "deferred": [{"task_id": q["task_id"],
                              "priority": q["priority"].name.lower()}
                             for q in self._deferred],
                "corrections": dict(self._corrections),
                "policy": self.policy.to_dict(),
                "simulated": snap.simulated,
            }
