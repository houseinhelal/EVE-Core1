"""EVE's honest self-model and evidence-based self-assessment.

Two ideas, kept deliberately separate:

- ``SelfModel`` — what EVE believes it can and cannot do, and on what
  hardware.  Resources are *detected* (CPU count, RAM where the OS
  reports it); anything that cannot be detected is reported as
  ``None`` / ``"unknown"``, never guessed.  A capability EVE has not
  probed (a local LLM, the network) is ``"unknown"``, not "available".
- ``SelfAssessment`` — scores computed *only* from evidence the caller
  supplies (benchmark axes, test counts).  No evidence means no score:
  ``overall`` is ``None`` and the verdict says so, instead of inventing
  a flattering number.  Weaknesses are simply the categories whose
  measured score falls below a threshold, worst first.

Standard library only.  No network, no external actions.
"""

from __future__ import annotations

import os
import platform
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

CAPABILITY_STATUSES = frozenset({"available", "limited", "unavailable", "unknown"})


# --------------------------------------------------------------------------
# Resource detection (honest: unknown stays unknown)
# --------------------------------------------------------------------------

def _ram_total_bytes() -> tuple[int | None, str]:
    """Total physical RAM, or (None, reason) if the OS won't say."""
    # POSIX (Linux/macOS): sysconf is the portable stdlib route.
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return int(pages) * int(page_size), "os.sysconf"
    except (ValueError, OSError, AttributeError):
        pass
    # Windows: GlobalMemoryStatusEx via ctypes (stdlib).
    if sys.platform.startswith("win"):
        try:
            import ctypes

            class _MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatus()
            status.dwLength = ctypes.sizeof(_MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(  # type: ignore[attr-defined]
                    ctypes.byref(status)):
                return int(status.ullTotalPhys), "GlobalMemoryStatusEx"
        except Exception:
            pass
    return None, "not reported by this OS via stdlib"


def _ram_available_bytes() -> int | None:
    """Available RAM from /proc/meminfo on Linux; None elsewhere."""
    try:
        for line in Path("/proc/meminfo").read_text(
                encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def detect_resources(disk_path: str | Path | None = None) -> dict:
    """Detect local resources.  Undetectable values are ``None``.

    The result is JSON-serializable and states *how* each number was
    obtained, so a reader can tell measurement from absence.
    """
    ram_total, ram_source = _ram_total_bytes()
    try:
        load_average = list(os.getloadavg())
    except (OSError, AttributeError):
        load_average = None
    disk_free = disk_total = None
    try:
        usage = shutil.disk_usage(str(disk_path or Path.cwd()))
        disk_total, disk_free = usage.total, usage.free
    except OSError:
        pass
    return {
        "cpu_count": os.cpu_count(),  # may be None; that is honest
        "ram_total_bytes": ram_total,
        "ram_total_gb": (round(ram_total / 1024 ** 3, 2)
                         if ram_total else None),
        "ram_available_bytes": _ram_available_bytes(),
        "ram_source": ram_source,
        "disk_total_bytes": disk_total,
        "disk_free_bytes": disk_free,
        "load_average": load_average,
        "platform": platform.platform(),
        "system": platform.system() or "unknown",
        "machine": platform.machine() or "unknown",
        "python_version": platform.python_version(),
        "detected_at": time.time(),
    }


def local_model_advice(ram_total_bytes: int | None) -> dict:
    """Rough, labelled-as-estimate guidance for a local LLM size class.

    This is an estimate from RAM alone (quantized ~Q4 weights plus
    context and the OS itself), not a promise that any model runs well.
    Unknown RAM yields unknown advice — no guessing.
    """
    if not ram_total_bytes:
        return {"max_params_class": None, "basis": "RAM unknown",
                "estimate": True}
    gb = ram_total_bytes / 1024 ** 3
    if gb < 4:
        size = "none/tiny (<1B); prefer the offline brain"
    elif gb < 6:
        size = "~1-2B quantized"
    elif gb < 12:
        size = "~3B quantized (7-9B will swap or fail)"
    elif gb < 24:
        size = "~7-8B quantized"
    else:
        size = "~14B quantized or larger, CPU speed permitting"
    return {"max_params_class": size,
            "basis": f"{gb:.1f} GiB total RAM, quantized weights + OS headroom",
            "estimate": True}


# --------------------------------------------------------------------------
# Capabilities
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Capability:
    """One thing EVE can, might, or cannot do — with its evidence."""

    name: str
    status: str = "unknown"  # available | limited | unavailable | unknown
    evidence: str = ""
    limits: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("capability name must not be empty")
        if self.status not in CAPABILITY_STATUSES:
            raise ValueError(
                f"status must be one of {sorted(CAPABILITY_STATUSES)}, "
                f"got {self.status!r}")

    def to_dict(self) -> dict:
        return {"name": self.name, "status": self.status,
                "evidence": self.evidence, "limits": list(self.limits)}


# Limits that hold regardless of hardware; stated, not hidden.
HONEST_LIMITS = (
    "Not a giant language model; offline reasoning is rule/lexical based "
    "unless a local model is actually installed and probed.",
    "No guaranteed income, trading, or market outcomes.",
    "Money, contracts, accounts in the owner's name, and publishing "
    "require the owner's approval and identity.",
    "Self-reported scores come only from supplied test/benchmark "
    "evidence; unmeasured areas are unknown, not assumed good.",
)


def default_capabilities(resources: dict) -> list[Capability]:
    """Capabilities derivable from detection alone — nothing probed
    beyond this machine, so model/network stay honestly ``unknown``."""
    cpus = resources.get("cpu_count")
    ram_gb = resources.get("ram_total_gb")
    advice = local_model_advice(resources.get("ram_total_bytes"))
    return [
        Capability(
            "local_python_execution", "available",
            evidence=f"running under Python {resources['python_version']}"),
        Capability(
            "cpu_parallelism",
            "available" if (cpus or 0) > 1 else
            ("limited" if cpus == 1 else "unknown"),
            evidence=f"os.cpu_count() = {cpus!r}",
            limits=() if (cpus or 0) > 1 else ("single/unknown CPU count",)),
        Capability(
            "local_llm", "unknown",
            evidence="not probed by SelfModel; a model router must probe "
                     "and report before this can be 'available'",
            limits=(f"RAM {ram_gb!r} GiB -> {advice['max_params_class']}",)),
        Capability(
            "network", "unknown",
            evidence="not probed; EVE must work offline where possible"),
        Capability(
            "paid_services", "unavailable",
            evidence="zero-budget mandate",
            limits=("no paid APIs, subscriptions, or ad spend",)),
    ]


class SelfModel:
    """EVE's picture of itself: resources + capabilities + limits."""

    def __init__(self, resources: dict | None = None,
                 capabilities: list[Capability] | None = None,
                 include_defaults: bool = True) -> None:
        self.resources = resources if resources is not None \
            else detect_resources()
        self._capabilities: dict[str, Capability] = {}
        if include_defaults:
            for cap in default_capabilities(self.resources):
                self._capabilities[cap.name] = cap
        for cap in capabilities or []:
            self.register(cap)

    def register(self, capability: Capability) -> Capability:
        """Add or replace a capability (newer evidence wins)."""
        self._capabilities[capability.name] = capability
        return capability

    def capability(self, name: str) -> Capability | None:
        return self._capabilities.get(name)

    def capabilities(self) -> list[Capability]:
        return [self._capabilities[k] for k in sorted(self._capabilities)]

    def can_do(self, name: str) -> tuple[bool, str]:
        """(can, why).  Unknown/unregistered is *not* a yes."""
        cap = self._capabilities.get(name)
        if cap is None:
            return False, f"{name!r} is not registered; capability unknown"
        if cap.status == "available":
            return True, cap.evidence or "registered as available"
        if cap.status == "limited":
            return True, ("limited: " + "; ".join(cap.limits)
                          if cap.limits else "limited")
        return False, f"{name!r} is {cap.status}: {cap.evidence}".strip()

    def limits(self) -> list[str]:
        out = list(HONEST_LIMITS)
        for cap in self.capabilities():
            for limit in cap.limits:
                entry = f"{cap.name}: {limit}"
                if entry not in out:
                    out.append(entry)
        return out

    def describe(self) -> dict:
        return {
            "resources": self.resources,
            "local_model_advice": local_model_advice(
                self.resources.get("ram_total_bytes")),
            "capabilities": [c.to_dict() for c in self.capabilities()],
            "limits": self.limits(),
        }

    to_dict = describe


# --------------------------------------------------------------------------
# Self-assessment from evidence
# --------------------------------------------------------------------------

@dataclass
class Assessment:
    overall: float | None          # 0..1, or None = insufficient evidence
    categories: dict[str, float]   # measured category -> 0..1 score
    weaknesses: list[dict]         # below threshold, worst first
    strengths: list[dict]          # at/above strength threshold, best first
    unknown: list[str]             # expected but unmeasured categories
    evidence_count: int            # number of measured categories
    sample_size: int | None        # summed passed+failed/total if known
    verdict: str

    def to_dict(self) -> dict:
        return {
            "overall": self.overall,
            "categories": dict(self.categories),
            "weaknesses": list(self.weaknesses),
            "strengths": list(self.strengths),
            "unknown": list(self.unknown),
            "evidence_count": self.evidence_count,
            "sample_size": self.sample_size,
            "verdict": self.verdict,
        }


def _score_from(value, category: str) -> tuple[float, int | None]:
    """Normalize one evidence entry to (score 0..1, sample size|None).

    Accepted: a number in [0, 1]; or a dict with ``score``/``pass_rate``
    in [0, 1], or ``passed`` + ``total`` (or ``passed`` + ``failed``).
    Anything else is an error — silently coercing bad evidence would
    fabricate a score.
    """
    if isinstance(value, bool):
        raise ValueError(f"{category}: boolean is not a score")
    if isinstance(value, (int, float)):
        if not 0.0 <= float(value) <= 1.0:
            raise ValueError(f"{category}: score {value!r} outside [0, 1]")
        return float(value), None
    if isinstance(value, dict):
        if "passed" in value and ("total" in value or "failed" in value):
            passed = value["passed"]
            total = value.get("total", passed + value.get("failed", 0))
            if not isinstance(passed, (int, float)) \
                    or not isinstance(total, (int, float)) \
                    or passed < 0 or total <= 0 or passed > total:
                raise ValueError(
                    f"{category}: invalid passed/total {passed!r}/{total!r}")
            return passed / total, int(total)
        for key in ("score", "pass_rate", "rate"):
            if key in value:
                return _score_from(value[key], category)
    raise ValueError(f"{category}: unrecognized evidence {value!r}")


def _flatten_evidence(evidence: dict) -> dict[str, object]:
    """Accept flat {category: score} and nested benchmark/test shapes.

    Nested containers recognized: ``axes``, ``categories``, ``results``
    (dicts of category -> evidence), plus top-level ``tests`` /
    ``benchmark`` entries that are themselves passed/total dicts.
    """
    flat: dict[str, object] = {}
    for key, value in evidence.items():
        if isinstance(value, dict) and any(
                isinstance(value.get(k), dict)
                for k in ("axes", "categories", "results")):
            for container in ("axes", "categories", "results"):
                inner = value.get(container)
                if isinstance(inner, dict):
                    for cat, entry in inner.items():
                        flat[f"{key}:{cat}"] = entry
            # A container dict may also carry its own passed/total.
            if "passed" in value:
                flat[key] = value
        elif key in ("axes", "categories", "results") \
                and isinstance(value, dict):
            for cat, entry in value.items():
                flat[str(cat)] = entry
        else:
            flat[str(key)] = value
    return flat


class SelfAssessment:
    """Score EVE from supplied evidence only; name the weak spots."""

    def __init__(self, weakness_threshold: float = 0.7,
                 strength_threshold: float = 0.85) -> None:
        if not 0.0 <= weakness_threshold <= strength_threshold <= 1.0:
            raise ValueError("need 0 <= weakness <= strength <= 1")
        self.weakness_threshold = weakness_threshold
        self.strength_threshold = strength_threshold

    def assess(self, evidence: dict | None,
               expected_categories: list[str] | tuple[str, ...] | None = None,
               weights: dict[str, float] | None = None) -> Assessment:
        if evidence is not None and not isinstance(evidence, dict):
            raise TypeError("evidence must be a dict or None")
        flat = _flatten_evidence(evidence or {})
        categories: dict[str, float] = {}
        samples: list[int] = []
        for category, entry in flat.items():
            score, sample = _score_from(entry, category)
            categories[category] = round(score, 6)
            if sample is not None:
                samples.append(sample)

        expected = [str(c) for c in (expected_categories or [])]
        unknown = [c for c in expected if c not in categories]

        if not categories:
            return Assessment(
                overall=None, categories={}, weaknesses=[], strengths=[],
                unknown=unknown, evidence_count=0, sample_size=None,
                verdict="insufficient evidence: nothing measured, "
                        "so no score is claimed")

        if weights:
            bad = [k for k, w in weights.items()
                   if not isinstance(w, (int, float)) or w < 0]
            if bad:
                raise ValueError(f"weights must be >= 0 numbers: {bad}")
            total_weight = sum(weights.get(c, 1.0) for c in categories)
            if total_weight <= 0:
                raise ValueError("weights sum to zero over measured categories")
            overall = sum(categories[c] * weights.get(c, 1.0)
                          for c in categories) / total_weight
        else:
            overall = sum(categories.values()) / len(categories)

        weaknesses = [
            {"category": c, "score": s,
             "gap": round(self.weakness_threshold - s, 6),
             "note": "measured below threshold; needs work or a fix, "
                     "then re-measurement"}
            for c, s in sorted(categories.items(), key=lambda kv: kv[1])
            if s < self.weakness_threshold
        ]
        strengths = [
            {"category": c, "score": s}
            for c, s in sorted(categories.items(),
                               key=lambda kv: kv[1], reverse=True)
            if s >= self.strength_threshold
        ]
        if unknown:
            verdict = (f"partial: {len(categories)} measured, "
                       f"{len(unknown)} expected but unmeasured "
                       f"({', '.join(unknown)}); overall covers measured "
                       "categories only")
        elif weaknesses:
            verdict = (f"measured overall {overall:.2f}; weakest: "
                       f"{weaknesses[0]['category']} "
                       f"({weaknesses[0]['score']:.2f})")
        else:
            verdict = f"measured overall {overall:.2f}; no category " \
                      "below the weakness threshold"
        return Assessment(
            overall=round(overall, 6), categories=categories,
            weaknesses=weaknesses, strengths=strengths, unknown=unknown,
            evidence_count=len(categories),
            sample_size=sum(samples) if samples else None,
            verdict=verdict)


def assess_evidence(evidence: dict | None, **kwargs) -> Assessment:
    """Convenience wrapper around :class:`SelfAssessment`."""
    return SelfAssessment().assess(evidence, **kwargs)
