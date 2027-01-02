"""Capability assessment: translate resources into an honest verdict.

Given a device (RAM/VRAM/CPU/disk, known or honestly unknown) and a
workload's requirements, answer in plain categories:

- ``fast``    — fits with comfortable headroom;
- ``can``     — fits with reasonable headroom;
- ``costly``  — fits, but tight/slow: expect swapping risk, long
                waits, or little room for anything else;
- ``cannot``  — does not fit (or a needed resource is unknown, so
                fitness cannot be proven).  ``blocker`` names exactly
                what is missing and by how much.

Every verdict also carries ``after_upgrade``: what the same workload
would look like on a supplied upgraded device, or the smallest
sensible upgrade tier that would unblock it.

Proof-required rule: a resource-based prediction is not a proven
capability.  Unless the caller supplies ``tested=True`` *with*
evidence text, ``proven`` is ``False`` and ``proof_required`` is
``True`` — the verdict reads "predicted to fit, not yet proven by a
test on this device".  Only proven entries are exported as scores to
``SelfAssessment``; untested ones stay unknown there, and only proven
``fast``/``can`` entries register as ``available`` in ``SelfModel``
(predicted ones register as ``limited``).  The self-model integration
is optional and guarded: if ``eve.self_model`` is absent or shaped
differently, assessment still works and registration reports failure
instead of breaking.

Standard library only.  No network, no external actions, no spending:
an "upgrade" here is a description of what *would* help, never a
purchase or a promise.
"""

from __future__ import annotations

from dataclasses import dataclass

from eve.adaptive_models import (
    DEFAULT_CATALOG,
    GIB,
    DeviceResources,
    ModelSpec,
    TaskRequirement,
    estimate_runtime,
)

VERDICTS = frozenset({"fast", "can", "costly", "cannot"})

_RAM_TIERS_GIB = (4, 8, 16, 32, 64, 128)
_VRAM_TIERS_GIB = (4, 6, 8, 12, 16, 24, 48)


def _fmt_gib(num_bytes: float | int | None) -> str:
    if num_bytes is None:
        return "unknown"
    return f"{num_bytes / GIB:.2f} GiB"


def _next_tier(needed_bytes: int, tiers: tuple[int, ...]) -> int | None:
    for tier in tiers:
        if tier * GIB >= needed_bytes:
            return tier
    return None


# --------------------------------------------------------------------------
# Workload requirements
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Workload:
    """What one capability needs from the device.

    Either give explicit resource floors, or name a catalog ``model``
    (its runtime estimate then drives the RAM/VRAM need at
    ``context_tokens``), or both — the stricter requirement wins.
    ``tested`` + ``evidence`` are the proof: both are required before
    a verdict may call itself proven.
    """

    name: str
    description: str = ""
    min_ram_bytes: int | None = None
    min_vram_bytes: int | None = None
    min_cpu_count: int | None = None
    min_disk_free_bytes: int | None = None
    model: ModelSpec | None = None
    context_tokens: int = 4096
    requires_gpu: bool = False
    tested: bool = False
    evidence: str = ""

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("workload name must not be empty")
        for field_name in ("min_ram_bytes", "min_vram_bytes",
                           "min_disk_free_bytes"):
            value = getattr(self, field_name)
            if value is not None and value < 0:
                raise ValueError(f"{field_name} must be >= 0 or None")
        if self.min_cpu_count is not None and self.min_cpu_count <= 0:
            raise ValueError("min_cpu_count must be positive or None")
        if self.context_tokens <= 0:
            raise ValueError("context_tokens must be positive")

    @property
    def proven(self) -> bool:
        """Tested *and* evidence supplied.  A bare flag is not proof."""
        return bool(self.tested and str(self.evidence).strip())

    def with_proof(self, tested: bool, evidence: str = "") -> "Workload":
        return Workload(
            name=self.name, description=self.description,
            min_ram_bytes=self.min_ram_bytes,
            min_vram_bytes=self.min_vram_bytes,
            min_cpu_count=self.min_cpu_count,
            min_disk_free_bytes=self.min_disk_free_bytes,
            model=self.model, context_tokens=self.context_tokens,
            requires_gpu=self.requires_gpu,
            tested=tested, evidence=evidence)


def _catalog_model(name: str) -> ModelSpec | None:
    return next((m for m in DEFAULT_CATALOG if m.name == name), None)


# Default workloads EVE is asked about.  Requirements are planning
# estimates, and every entry starts untested (proof required) — a
# caller who has actually run one on the device supplies the proof.
DEFAULT_WORKLOADS: tuple[Workload, ...] = (
    Workload("offline_brain", "rule/lexical offline conversation, "
             "no local model", min_ram_bytes=1 * GIB, min_cpu_count=1),
    Workload("embeddings", "local embedding model for semantic memory",
             model=_catalog_model("nomic-embed-text"),
             context_tokens=2048, min_cpu_count=2),
    Workload("local_llm_3b_chat", "~3B quantized chat model",
             model=_catalog_model("qwen2.5:3b"),
             context_tokens=4096, min_cpu_count=4),
    Workload("local_llm_7b_chat", "~7-8B quantized chat model",
             model=_catalog_model("qwen2.5:7b"),
             context_tokens=4096, min_cpu_count=4),
    Workload("local_llm_14b_chat", "~14B quantized chat model",
             model=_catalog_model("qwen2.5:14b"),
             context_tokens=4096, min_cpu_count=8),
    Workload("local_llm_32b_chat", "~32B quantized chat model",
             model=_catalog_model("qwen2.5:32b"),
             context_tokens=4096, min_cpu_count=8),
    Workload("long_context_32k", "~3B model at 32k context",
             model=_catalog_model("qwen2.5:3b"),
             context_tokens=32768, min_cpu_count=4),
    Workload("gpu_llm_7b", "~7B model fully on GPU",
             model=_catalog_model("qwen2.5:7b"),
             context_tokens=4096, requires_gpu=True),
)


# --------------------------------------------------------------------------
# Assessment
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class CapabilityVerdict:
    name: str
    verdict: str                 # fast | can | costly | cannot
    can_do: bool                 # predicted to fit (fast/can/costly)
    proven: bool                 # tested with evidence on this device
    proof_required: bool
    blocker: str | None          # exact missing resource, if cannot
    blocker_kind: str | None     # ram|vram|cpu|disk|context|unknown|gpu
    after_upgrade: dict          # verdict/need on an upgraded device
    reasons: tuple[str, ...] = ()
    requirements: dict | None = None
    estimate: bool = True

    @property
    def claim_level(self) -> str:
        return "proven_by_test" if self.proven \
            else "predicted_not_proven"

    def summary(self) -> str:
        proof = ("proven by test" if self.proven
                 else "predicted from resources, proof required "
                      "(not yet tested on this device)")
        text = f"{self.name}: {self.verdict} ({proof})"
        if self.blocker:
            text += f"; blocker: {self.blocker}"
        return text

    def to_dict(self) -> dict:
        return {
            "name": self.name, "verdict": self.verdict,
            "can_do": self.can_do, "proven": self.proven,
            "proof_required": self.proof_required,
            "claim_level": self.claim_level,
            "blocker": self.blocker, "blocker_kind": self.blocker_kind,
            "after_upgrade": dict(self.after_upgrade),
            "reasons": list(self.reasons),
            "requirements": self.requirements,
            "estimate": self.estimate, "summary": self.summary(),
        }


def _requirements(workload: Workload, device: DeviceResources) -> dict:
    """Effective resource needs, folding in the model estimate."""
    req = {
        "ram_bytes": workload.min_ram_bytes,
        "vram_bytes": workload.min_vram_bytes,
        "cpu_count": workload.min_cpu_count,
        "disk_free_bytes": workload.min_disk_free_bytes,
        "model": workload.model.name if workload.model else None,
        "context_tokens": workload.context_tokens,
        "model_estimate": None,
    }
    if workload.model is not None:
        task = TaskRequirement(
            name="embed" if workload.model.kind == "embed" else "chat",
            kind=workload.model.kind,
            context_tokens=workload.context_tokens,
            requires_gpu=workload.requires_gpu)
        estimate = estimate_runtime(workload.model, device, task)
        req["model_estimate"] = estimate.to_dict()
        # RAM need: full footprint on CPU; host remainder on GPU.
        if estimate.placement == "gpu":
            ram_need = 512 * 1024 ** 2
            vram_need = estimate.total_bytes
        elif estimate.placement == "partial_gpu":
            ram_need = int(estimate.total_bytes
                           * (1.0 - estimate.gpu_fraction))
            vram_need = int(estimate.total_bytes * estimate.gpu_fraction)
        else:
            ram_need = estimate.total_bytes
            vram_need = workload.min_vram_bytes
        # Model RAM must fit *usable* RAM (after OS/EVE reserve), so
        # express the total-RAM floor that implies, for blocker math.
        # usable = total - max(2GiB, 30%): invert both branches.
        total_floor = max(ram_need + 2 * GIB,
                          int(ram_need / 0.70) + 1)
        req["ram_bytes"] = max(req["ram_bytes"] or 0, total_floor)
        req["model_ram_need_bytes"] = ram_need
        if workload.requires_gpu or estimate.placement in (
                "gpu", "partial_gpu"):
            req["vram_bytes"] = max(req["vram_bytes"] or 0,
                                    vram_need or 0)
        req["_estimate_obj"] = estimate
    return req


def _assess_core(device: DeviceResources, workload: Workload
                 ) -> tuple[str, str | None, str | None, list[str], dict]:
    """(verdict, blocker, blocker_kind, reasons, requirements)."""
    req = _requirements(workload, device)
    reasons: list[str] = []
    estimate = req.pop("_estimate_obj", None)

    # Context / model-level refusal first (e.g. context beyond model).
    if workload.model is not None \
            and workload.context_tokens > workload.model.context_tokens:
        return ("cannot",
                f"context {workload.context_tokens} exceeds "
                f"{workload.model.name} maximum "
                f"{workload.model.context_tokens}; a larger-context "
                "model is needed, not more RAM",
                "context", reasons, req)
    if workload.requires_gpu:
        if device.vram_total_bytes is None:
            return ("cannot",
                    "VRAM/GPU unknown (not probed); GPU capability "
                    "cannot be claimed until a GPU is detected",
                    "unknown", reasons, req)
        if not device.vram_total_bytes:
            return ("cannot",
                    "no usable GPU/VRAM detected; this workload "
                    "requires a GPU",
                    "gpu", reasons, req)

    ratios: list[float] = []  # RAM/VRAM headroom only; CPU/disk are
    # floors, not headroom (exactly meeting a CPU floor is "can",
    # not automatically "costly").
    cpu_costly: list[str] = []

    def check(label, kind, need, have, fmt=_fmt_gib):
        """Append a headroom ratio, or return a blocker tuple."""
        if need is None:
            return None
        if have is None:
            return (f"{label} unknown (not detected/probed); need "
                    f"{fmt(need)} but fitness cannot be proven",
                    "unknown")
        if have < need:
            return (f"{label} short: need {fmt(need)}, device has "
                    f"{fmt(have)} (missing {fmt(need - have)})", kind)
        if kind in ("ram", "vram"):
            ratios.append(have / need if need else 99.0)
        reasons.append(f"{label}: {_fmt_gib(have) if kind != 'cpu' else have}"
                       f" vs need {_fmt_gib(need) if kind != 'cpu' else need}")
        return None

    for label, kind, need, have in (
            ("RAM", "ram", req["ram_bytes"], device.ram_total_bytes),
            ("VRAM", "vram", req["vram_bytes"],
             device.vram_available_bytes
             if device.vram_available_bytes is not None
             else device.vram_total_bytes),
            ("CPU cores", "cpu", req["cpu_count"], device.cpu_count),
            ("free disk", "disk", req["disk_free_bytes"],
             device.disk_free_bytes)):
        if kind == "cpu" and need is not None and have is not None \
                and have < need:
            cpu_costly.append(
                f"CPU cores {have} below the {need} wanted; runs, "
                "but slower (costly in time, not impossible)")
            continue
        blocker = check(label, kind, need, have,
                        fmt=(lambda v: str(v)) if kind == "cpu"
                        else _fmt_gib)
        if blocker:
            return "cannot", blocker[0], blocker[1], reasons, req

    if estimate is not None:
        reasons.extend(estimate.reasons)
        if not estimate.fits:
            # e.g. RAM unknown, or placement impossible.
            return ("cannot",
                    "; ".join(estimate.reasons)
                    or "model does not fit this device",
                    "ram" if device.ram_total_bytes else "unknown",
                    reasons, req)
        if not estimate.fits_now:
            reasons.append("fits the device class but free RAM right "
                           "now is tight; costly until memory frees up")
            return "costly", None, None, reasons, req
        if estimate.speed_class in ("slow", "very_slow"):
            reasons.append(
                f"estimated speed class {estimate.speed_class} on "
                f"{estimate.placement}; usable but costly in time")
            return "costly", None, None, reasons, req

    if cpu_costly:
        return "costly", None, None, reasons + cpu_costly, req
    headroom = min(ratios) if ratios else 99.0
    if headroom >= 2.0:
        verdict = "fast"
    elif headroom >= 1.25:
        verdict = "can"
    else:
        verdict = "costly"
        reasons.append(
            f"tight headroom (x{headroom:.2f} on the scarcest "
            "resource); fits, but little room for anything else")
    return verdict, None, None, reasons, req


def _suggested_upgrade(workload: Workload, req: dict,
                       blocker_kind: str | None,
                       comfort: bool = False) -> dict:
    # comfort=True: already possible; size the tier for comfortable
    # (fast-class, ~2x) headroom instead of the bare minimum, so the
    # suggestion is never "upgrade to what you already have".
    factor = 2.0 if comfort else 1.0
    """Smallest sensible tier that would unblock, as a description."""
    if blocker_kind == "context":
        return {"needed": "a model with a larger context window",
                "verdict_after": None,
                "note": "more RAM alone does not raise a model's "
                        "maximum context"}
    if blocker_kind == "cpu":
        return {"needed": f"at least {req['cpu_count']} CPU cores",
                "verdict_after": None,
                "note": "estimate only; not a purchase recommendation"}
    if blocker_kind in ("gpu", "vram", "unknown") \
            and (workload.requires_gpu or req.get("vram_bytes")):
        tier = _next_tier(int((req.get("vram_bytes") or 8 * GIB) * factor),
                          _VRAM_TIERS_GIB)
        return {"needed": (f"a GPU with ~{tier} GiB VRAM"
                           if tier else "a larger-VRAM GPU"),
                "vram_tier_gib": tier, "verdict_after": None,
                "note": "estimate only; zero-budget mandate means "
                        "this is information, not a spending plan"}
    if req.get("ram_bytes"):
        tier = _next_tier(int(req["ram_bytes"] * factor), _RAM_TIERS_GIB)
        return {"needed": (f"~{tier} GiB total RAM"
                           if tier else "more than 128 GiB RAM"),
                "ram_tier_gib": tier, "verdict_after": None,
                "note": "estimate only; zero-budget mandate means "
                        "this is information, not a spending plan"}
    return {"needed": None, "verdict_after": None,
            "note": "no upgrade identified from known requirements"}


def assess_capability(device, workload: Workload,
                      upgrade_device=None) -> CapabilityVerdict:
    """Assess one workload on one device (dicts/SelfModel resources
    accepted via ``DeviceResources.from_any``)."""
    device = DeviceResources.from_any(device)
    verdict, blocker, kind, reasons, req = _assess_core(device, workload)

    if upgrade_device is not None:
        upgraded = DeviceResources.from_any(upgrade_device)
        u_verdict, u_blocker, _k, _r, _req = _assess_core(
            upgraded, workload)
        after = {"verdict_after": u_verdict, "blocker_after": u_blocker,
                 "device": upgraded.to_dict(),
                 "note": "assessed on the supplied upgraded device; "
                         "still predicted until tested there"}
    elif verdict == "fast":
        after = {"verdict_after": "fast", "needed": None,
                 "note": "already fast on this device; no upgrade "
                         "needed for this workload"}
    elif verdict in ("can", "costly"):
        after = _suggested_upgrade(workload, req, kind, comfort=True)
        after["note"] = ("already possible here"
                         + (" but costly; " if verdict == "costly"
                            else "; ")
                         + "an upgrade to "
                         + str(after.get("needed") or "more headroom")
                         + " would make it comfortable (estimate)")
    else:
        after = _suggested_upgrade(workload, req, kind)

    proven = workload.proven
    if workload.tested and not proven:
        reasons = reasons + ["tested flag set but no evidence text; "
                             "proof still required"]
    if not proven:
        reasons = reasons + ["proof required: predicted from "
                             "resources, not tested on this device"]
    return CapabilityVerdict(
        name=workload.name, verdict=verdict,
        can_do=verdict in ("fast", "can", "costly"),
        proven=proven, proof_required=not proven,
        blocker=blocker, blocker_kind=kind,
        after_upgrade=after, reasons=tuple(reasons),
        requirements=req)


def assess_all(device, workloads=None, upgrade_device=None,
               proof: dict | None = None) -> list[CapabilityVerdict]:
    """Assess a workload set.  ``proof`` maps name -> (tested, evidence)
    or evidence string, for workloads actually run on this device."""
    device = DeviceResources.from_any(device)
    items = list(workloads) if workloads is not None \
        else list(DEFAULT_WORKLOADS)
    out = []
    for workload in items:
        if proof and workload.name in proof:
            entry = proof[workload.name]
            if isinstance(entry, (tuple, list)):
                workload = workload.with_proof(
                    bool(entry[0]),
                    str(entry[1]) if len(entry) > 1 else "")
            else:
                workload = workload.with_proof(True, str(entry))
        out.append(assess_capability(device, workload,
                                     upgrade_device=upgrade_device))
    return out


# --------------------------------------------------------------------------
# Optional Self-Model / Self-Assessment integration (never breaks)
# --------------------------------------------------------------------------

def device_from_self_model(self_model) -> DeviceResources:
    """DeviceResources from a SelfModel-like object's resources."""
    resources = getattr(self_model, "resources", None)
    return DeviceResources.from_any(resources)


def assess_from_self_model(self_model, workloads=None,
                           upgrade_device=None, proof=None
                           ) -> list[CapabilityVerdict]:
    return assess_all(device_from_self_model(self_model),
                      workloads=workloads,
                      upgrade_device=upgrade_device, proof=proof)


_STATUS_MAP = {  # verdict -> SelfModel status when proven / predicted
    "fast": ("available", "limited"),
    "can": ("available", "limited"),
    "costly": ("limited", "limited"),
    "cannot": ("unavailable", "unavailable"),
}


def register_with_self_model(self_model,
                             verdicts: list[CapabilityVerdict]) -> dict:
    """Register verdicts as SelfModel capabilities, if possible.

    Predicted (unproven) fast/can register as ``limited`` with the
    proof requirement in evidence — never ``available``.  Returns a
    report dict; any integration failure is reported, not raised.
    """
    try:
        from eve.self_model import Capability
    except Exception as exc:  # self_model absent/changed: don't break
        return {"ok": False, "registered": [],
                "reason": f"eve.self_model unavailable: {exc}"}
    register = getattr(self_model, "register", None)
    if not callable(register):
        return {"ok": False, "registered": [],
                "reason": "object has no register() method; "
                          "not a SelfModel"}
    registered = []
    for verdict in verdicts:
        proven_status, predicted_status = _STATUS_MAP[verdict.verdict]
        status = proven_status if verdict.proven else predicted_status
        limits = []
        if verdict.blocker:
            limits.append(verdict.blocker)
        if verdict.proof_required:
            limits.append("proof required: predicted from resources, "
                          "not tested on this device")
        if verdict.verdict == "costly":
            limits.append("costly: tight headroom or slow on this device")
        try:
            register(Capability(
                name=verdict.name, status=status,
                evidence=verdict.summary(), limits=tuple(limits)))
            registered.append(verdict.name)
        except Exception as exc:
            return {"ok": False, "registered": registered,
                    "reason": f"registering {verdict.name!r} failed: {exc}"}
    return {"ok": True, "registered": registered,
            "reason": "registered; unproven capabilities are 'limited', "
                      "not 'available', until tested"}


_VERDICT_SCORE = {"fast": 1.0, "can": 0.85, "costly": 0.5, "cannot": 0.0}


def to_self_assessment_evidence(
        verdicts: list[CapabilityVerdict]) -> dict:
    """Evidence dict for ``SelfAssessment.assess``.

    Only *proven* verdicts contribute a score.  Unproven ones are
    omitted entirely, so SelfAssessment reports them as unknown
    (when listed as expected) instead of scoring a prediction.
    """
    return {v.name: _VERDICT_SCORE[v.verdict]
            for v in verdicts if v.proven}


def assess_with_self_assessment(device, workloads=None,
                                upgrade_device=None, proof=None):
    """(verdicts, Assessment|None).  The Assessment covers proven
    workloads only; with no proof it is SelfAssessment's honest
    'insufficient evidence' result.  ``None`` if self_model is absent.
    """
    verdicts = assess_all(device, workloads=workloads,
                          upgrade_device=upgrade_device, proof=proof)
    try:
        from eve.self_model import SelfAssessment
    except Exception:
        return verdicts, None
    expected = [v.name for v in verdicts]
    assessment = SelfAssessment().assess(
        to_self_assessment_evidence(verdicts),
        expected_categories=expected)
    return verdicts, assessment
