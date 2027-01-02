"""Adaptive local-model selection: fit the model to the device, honestly.

This module is a *policy / estimation* layer.  It does not download,
install, load, or unload any real model process, and it never talks to
the network.  A caller (e.g. the Ollama provider) performs the actual
load/unload; this module decides *which* model may run, *where* it
would run (CPU vs GPU), and *when* an unused model should be unloaded.

Honesty rules, same spirit as :mod:`eve.self_model` and
:mod:`eve.model_provider`:

- Every size/speed figure here is a labelled estimate derived from
  parameter count, quantization, and context length — not a measured
  benchmark.  ``estimate`` is ``True`` on every estimate object.
- Unknown hardware stays unknown.  If RAM is unknown we cannot prove a
  model fits, so selection refuses rather than guessing.  If VRAM is
  unknown (``None``) we plan for CPU and never claim GPU placement;
  ``0`` VRAM means "detected: no usable GPU", which is different.
- Oversized models are refused even when explicitly forced, and even
  when they are the only model in the catalog/installed list.  On an
  8 GiB machine that keeps EVE in the ~3B class; 7B+ becomes selectable
  only after a real RAM upgrade is re-evaluated.
- A running task keeps its current model.  Device upgrades and better
  selections are recorded as *pending* and applied only once idle.
- Unused models get an unload policy (idle timeout), but a model is
  never unloaded from under a running task.

Standard library only.  No network, no downloads, no external actions.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

GIB = 1024 ** 3

# Effective bits per weight for common quantization labels.  These are
# planning approximations (real files carry scales/metadata on top);
# a known on-disk ``file_size_bytes`` always wins over this estimate.
QUANT_BITS = {
    "q2": 2.6, "q3": 3.4, "q4": 4.5, "q5": 5.5, "q6": 6.6,
    "q8": 8.5, "f16": 16.0, "bf16": 16.0, "f32": 32.0,
}
# Common Ollama/GGUF spellings -> canonical label above.
_QUANT_ALIASES = {
    "q2_k": "q2", "q3_k": "q3", "q3_k_m": "q3", "q4_0": "q4",
    "q4_k": "q4", "q4_k_m": "q4", "q4_k_s": "q4", "q5_0": "q5",
    "q5_k": "q5", "q5_k_m": "q5", "q6_k": "q6", "q8_0": "q8",
    "fp16": "f16", "float16": "f16", "float32": "f32",
    "4bit": "q4", "8bit": "q8", "int4": "q4", "int8": "q8",
}

MODEL_KINDS = frozenset({"chat", "embed", "code", "vision", "audio"})
PLACEMENTS = frozenset({"cpu", "gpu", "partial_gpu", "none"})
SPEED_CLASSES = frozenset({"fast", "moderate", "slow", "very_slow",
                           "unknown"})

_RUNTIME_OVERHEAD_BYTES = 350 * 1024 ** 2  # loader/runtime/workspace floor
_KV_BYTES_PER_TOKEN_PER_B = 32 * 1024      # conservative KV-cache planning


def normalize_quant(quant: str) -> str:
    """Canonical quantization label, or raise on an unknown label.

    Silently treating an unknown quant as q4 would understate the
    memory need and could approve a model that does not fit.
    """
    key = str(quant or "").strip().lower()
    key = _QUANT_ALIASES.get(key, key)
    if key not in QUANT_BITS:
        raise ValueError(
            f"unknown quantization {quant!r}; known: {sorted(QUANT_BITS)}")
    return key


def _fmt_gib(num_bytes: float | int | None) -> str:
    if num_bytes is None:
        return "unknown"
    return f"{num_bytes / GIB:.2f} GiB"


# --------------------------------------------------------------------------
# Catalog entries and device description
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ModelSpec:
    """One catalog model and what running it is estimated to require.

    ``context_tokens`` is the model's maximum context; the runtime
    estimate uses the (usually smaller) context a task actually asks
    for.  ``quality_rank`` is a coarse ordinal for ordering candidates
    of the same kind — it is *not* a measured quality score.
    """

    name: str
    params_b: float
    quant: str = "q4"
    context_tokens: int = 8192
    kind: str = "chat"
    tasks: tuple[str, ...] = ("chat",)
    quality_rank: int = 0
    file_size_bytes: int | None = None
    kv_bytes_per_token: int | None = None
    layers: int | None = None
    source: str = "catalog-estimate; verify installed model metadata"

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("model name must not be empty")
        if not isinstance(self.params_b, (int, float)) \
                or isinstance(self.params_b, bool) or self.params_b <= 0:
            raise ValueError("params_b must be a positive number")
        object.__setattr__(self, "quant", normalize_quant(self.quant))
        if self.context_tokens <= 0:
            raise ValueError("context_tokens must be positive")
        if self.kind not in MODEL_KINDS:
            raise ValueError(
                f"kind must be one of {sorted(MODEL_KINDS)}, "
                f"got {self.kind!r}")
        if self.file_size_bytes is not None and self.file_size_bytes <= 0:
            raise ValueError("file_size_bytes must be positive or None")
        if self.kv_bytes_per_token is not None \
                and self.kv_bytes_per_token <= 0:
            raise ValueError("kv_bytes_per_token must be positive or None")
        object.__setattr__(self, "tasks",
                           tuple(str(t).lower() for t in self.tasks))

    @property
    def bits_per_weight(self) -> float:
        return QUANT_BITS[self.quant]

    @property
    def weights_bytes(self) -> int:
        """Estimated resident weights; known file size wins."""
        if self.file_size_bytes:
            return int(self.file_size_bytes)
        raw = self.params_b * 1e9 * self.bits_per_weight / 8
        return int(raw * 1.05)  # scales/metadata allowance

    def kv_bytes(self, context_tokens: int) -> int:
        per_token = self.kv_bytes_per_token or int(
            self.params_b * _KV_BYTES_PER_TOKEN_PER_B)
        return int(per_token) * int(context_tokens)

    def to_dict(self) -> dict:
        return {
            "name": self.name, "params_b": self.params_b,
            "quant": self.quant, "bits_per_weight": self.bits_per_weight,
            "context_tokens": self.context_tokens, "kind": self.kind,
            "tasks": list(self.tasks), "quality_rank": self.quality_rank,
            "file_size_bytes": self.file_size_bytes,
            "estimated_weights_bytes": self.weights_bytes,
            "source": self.source, "estimate": True,
        }


# Planning catalog.  Names/sizes mirror the models EVE already prefers
# (eve.model_provider.PREFERRED_MODELS); the larger entries exist so an
# upgraded machine can be re-evaluated, not so an 8 GiB machine runs
# them.  Nothing here implies a model is installed or downloadable.
DEFAULT_CATALOG: tuple[ModelSpec, ...] = (
    ModelSpec("all-minilm", 0.023, "f16", 512, "embed", ("embed",), 1),
    ModelSpec("nomic-embed-text", 0.137, "f16", 8192, "embed",
              ("embed",), 2),
    ModelSpec("llama3.2:1b", 1.2, "q4", 32768, "chat",
              ("chat", "summarize"), 10),
    ModelSpec("qwen2.5:1.5b", 1.5, "q4", 32768, "chat",
              ("chat", "summarize", "code"), 11),
    ModelSpec("gemma2:2b", 2.6, "q4", 8192, "chat",
              ("chat", "summarize"), 12),
    ModelSpec("llama3.2:3b", 3.2, "q4", 32768, "chat",
              ("chat", "summarize", "reason"), 20),
    ModelSpec("qwen2.5:3b", 3.1, "q4", 32768, "chat",
              ("chat", "summarize", "code", "reason"), 21),
    ModelSpec("phi3:mini", 3.8, "q4", 8192, "chat",
              ("chat", "reason"), 19),
    ModelSpec("qwen2.5:7b", 7.6, "q4", 32768, "chat",
              ("chat", "summarize", "code", "reason"), 30),
    ModelSpec("llama3.1:8b", 8.0, "q4", 32768, "chat",
              ("chat", "summarize", "reason"), 31),
    ModelSpec("qwen2.5:14b", 14.8, "q4", 32768, "chat",
              ("chat", "summarize", "code", "reason"), 40),
    ModelSpec("qwen2.5:32b", 32.5, "q4", 32768, "chat",
              ("chat", "code", "reason"), 50),
)


@dataclass(frozen=True)
class DeviceResources:
    """What the device offers.  ``None`` = unknown, never guessed.

    ``vram_total_bytes=None`` means no GPU was probed/detected by the
    caller; ``0`` means the caller positively knows there is no usable
    GPU.  The distinction drives honest placement wording.
    """

    ram_total_bytes: int | None = None
    ram_available_bytes: int | None = None
    vram_total_bytes: int | None = None
    vram_available_bytes: int | None = None
    cpu_count: int | None = None
    gpu_name: str = ""
    disk_free_bytes: int | None = None
    label: str = ""

    def __post_init__(self) -> None:
        for name in ("ram_total_bytes", "ram_available_bytes",
                     "vram_total_bytes", "vram_available_bytes",
                     "disk_free_bytes"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} must be >= 0 or None")
        if self.cpu_count is not None and self.cpu_count <= 0:
            raise ValueError("cpu_count must be positive or None")

    @property
    def ram_gb(self) -> float | None:
        return (self.ram_total_bytes / GIB
                if self.ram_total_bytes else None)

    @property
    def usable_ram_bytes(self) -> int | None:
        """RAM a model may plan against: total minus OS+EVE reserve.

        Reserve is max(2 GiB, 30% of total): Windows/EVE/other apps
        must keep living beside the model.  This is what refuses a 7B
        q4 model on 8 GiB while accepting a ~3B one.
        """
        if not self.ram_total_bytes:
            return None
        reserve = max(2 * GIB, int(self.ram_total_bytes * 0.30))
        return max(0, self.ram_total_bytes - reserve)

    @property
    def usable_vram_bytes(self) -> int | None:
        total = self.vram_available_bytes
        if total is None:
            total = self.vram_total_bytes
        if total is None:
            return None
        # Leave a small driver/display allowance on a real GPU.
        return max(0, int(total) - 256 * 1024 ** 2) if total else 0

    @classmethod
    def from_any(cls, source) -> "DeviceResources":
        """Build from a dict, a SelfModel resources dict, a
        ``model_provider.DeviceProfile``-like object, or pass through
        an existing DeviceResources.  Missing fields stay ``None``."""
        if isinstance(source, cls):
            return source
        if source is None:
            return cls()
        if isinstance(source, dict):
            get = source.get
        else:
            get = lambda key, default=None: getattr(source, key, default)  # noqa: E731
        ram = get("ram_total_bytes", None)
        if ram is None:
            ram = get("total_ram_bytes", None)
        if ram is None and get("ram_total_gb", None):
            ram = int(get("ram_total_gb") * GIB)
        if ram is None and get("ram_gb", None):
            ram = int(get("ram_gb") * GIB)
        avail = get("ram_available_bytes", None)
        if avail is None:
            avail = get("available_ram_bytes", None)
        return cls(
            ram_total_bytes=int(ram) if ram else None,
            ram_available_bytes=int(avail) if avail else None,
            vram_total_bytes=get("vram_total_bytes", None),
            vram_available_bytes=get("vram_available_bytes", None),
            cpu_count=get("cpu_count", None),
            gpu_name=str(get("gpu_name", "") or ""),
            disk_free_bytes=get("disk_free_bytes", None),
            label=str(get("label", "") or ""),
        )

    def to_dict(self) -> dict:
        return {
            "ram_total_bytes": self.ram_total_bytes,
            "ram_available_bytes": self.ram_available_bytes,
            "ram_gb": round(self.ram_gb, 2) if self.ram_gb else None,
            "usable_ram_bytes": self.usable_ram_bytes,
            "vram_total_bytes": self.vram_total_bytes,
            "vram_available_bytes": self.vram_available_bytes,
            "usable_vram_bytes": self.usable_vram_bytes,
            "cpu_count": self.cpu_count, "gpu_name": self.gpu_name,
            "disk_free_bytes": self.disk_free_bytes, "label": self.label,
        }


@dataclass(frozen=True)
class TaskRequirement:
    """What a task needs from a model."""

    name: str = "chat"
    kind: str = "chat"
    context_tokens: int = 4096
    min_params_b: float | None = None
    requires_gpu: bool = False

    def __post_init__(self) -> None:
        if self.context_tokens <= 0:
            raise ValueError("context_tokens must be positive")
        if self.kind not in MODEL_KINDS:
            raise ValueError(f"unknown task kind {self.kind!r}")
        object.__setattr__(self, "name", str(self.name).lower())

    @classmethod
    def from_any(cls, task, context_tokens: int | None = None,
                 **overrides) -> "TaskRequirement":
        if isinstance(task, cls):
            base = task
            if context_tokens is None and not overrides:
                return base
            values = {"name": base.name, "kind": base.kind,
                      "context_tokens": base.context_tokens,
                      "min_params_b": base.min_params_b,
                      "requires_gpu": base.requires_gpu}
        elif isinstance(task, dict):
            values = dict(task)
        elif task is None:
            values = {}
        else:
            name = str(task).lower()
            values = {"name": name,
                      "kind": "embed" if name == "embed" else "chat"}
        if context_tokens is not None:
            values["context_tokens"] = context_tokens
        values.update(overrides)
        return cls(**values)


# --------------------------------------------------------------------------
# Runtime estimation and placement
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class RuntimeEstimate:
    model_name: str
    context_tokens: int
    weights_bytes: int
    kv_cache_bytes: int
    overhead_bytes: int
    total_bytes: int
    placement: str            # cpu | gpu | partial_gpu | none
    gpu_fraction: float       # 0..1 of weights estimated on GPU
    fits: bool                # may run on this device at all
    fits_now: bool            # ... and with currently-free RAM
    speed_class: str
    reasons: tuple[str, ...] = ()
    estimate: bool = True

    def to_dict(self) -> dict:
        return {
            "model_name": self.model_name,
            "context_tokens": self.context_tokens,
            "weights_bytes": self.weights_bytes,
            "kv_cache_bytes": self.kv_cache_bytes,
            "overhead_bytes": self.overhead_bytes,
            "total_bytes": self.total_bytes,
            "total_gib": round(self.total_bytes / GIB, 3),
            "placement": self.placement,
            "gpu_fraction": round(self.gpu_fraction, 3),
            "fits": self.fits, "fits_now": self.fits_now,
            "speed_class": self.speed_class,
            "reasons": list(self.reasons), "estimate": self.estimate,
        }


def _speed_class(model: ModelSpec, placement: str,
                 device: DeviceResources) -> str:
    """Coarse speed class only — no invented tokens/second figure."""
    if placement == "gpu":
        return "fast" if model.params_b <= 14 else "moderate"
    if placement == "partial_gpu":
        return "moderate" if model.params_b <= 8 else "slow"
    if placement != "cpu":
        return "unknown"
    cpus = device.cpu_count
    if model.params_b <= 1.6:
        return "fast" if (cpus or 0) >= 4 else "moderate"
    if model.params_b <= 4:
        return "moderate" if (cpus or 0) >= 4 else "slow"
    if model.params_b <= 9:
        return "slow"
    return "very_slow"


def estimate_runtime(model: ModelSpec, device,
                     task=None, context_tokens: int | None = None
                     ) -> RuntimeEstimate:
    """Estimate memory need + honest placement for one model/device.

    ``fits`` is the device-class verdict (total RAM minus reserve).
    ``fits_now`` additionally respects currently-available RAM when
    the caller actually measured it.
    """
    device = DeviceResources.from_any(device)
    req = TaskRequirement.from_any(task, context_tokens)
    ctx = req.context_tokens
    weights = model.weights_bytes
    kv = model.kv_bytes(ctx)
    overhead = _RUNTIME_OVERHEAD_BYTES + int(weights * 0.10)
    total = weights + kv + overhead
    reasons: list[str] = []

    if ctx > model.context_tokens:
        reasons.append(
            f"task needs {ctx} context tokens but {model.name} "
            f"supports at most {model.context_tokens}")
    if req.min_params_b is not None and model.params_b < req.min_params_b:
        reasons.append(
            f"task needs at least ~{req.min_params_b:g}B params; "
            f"{model.name} is {model.params_b:g}B")

    usable_ram = device.usable_ram_bytes
    usable_vram = device.usable_vram_bytes

    # --- placement (honest about unknown / absent GPU) ---
    placement, gpu_fraction = "cpu", 0.0
    if usable_vram is None:
        reasons.append("VRAM unknown/not probed; planning CPU "
                       "placement, no GPU claimed")
    elif usable_vram == 0:
        reasons.append("no usable GPU/VRAM detected; CPU placement")
    elif usable_vram >= total:
        placement, gpu_fraction = "gpu", 1.0
        reasons.append(
            f"estimated {_fmt_gib(total)} fits usable VRAM "
            f"{_fmt_gib(usable_vram)}; full GPU placement estimated")
    elif usable_vram >= weights * 0.35:
        placement = "partial_gpu"
        gpu_fraction = min(1.0, usable_vram / total)
        reasons.append(
            f"usable VRAM {_fmt_gib(usable_vram)} holds only part of "
            f"the estimated {_fmt_gib(total)}; partial GPU offload, "
            "rest on CPU/RAM")
    else:
        reasons.append(
            f"usable VRAM {_fmt_gib(usable_vram)} too small for "
            f"{model.name}; CPU placement")

    # RAM still has to hold whatever is not on the GPU (plus, in
    # practice, a host copy/workspace — counted via overhead).
    ram_needed = total if placement == "cpu" else \
        int(total * (1.0 - gpu_fraction)) + _RUNTIME_OVERHEAD_BYTES

    fits = True
    if ctx > model.context_tokens or (
            req.min_params_b is not None
            and model.params_b < req.min_params_b):
        fits = False
    if usable_ram is None:
        fits = False
        reasons.append("RAM unknown; cannot prove the model fits, "
                       "so it is refused rather than guessed")
    elif ram_needed > usable_ram:
        fits = False
        reasons.append(
            f"oversized for this device: needs ~{_fmt_gib(ram_needed)} "
            f"RAM (weights {_fmt_gib(weights)} + KV cache "
            f"{_fmt_gib(kv)} at {ctx} tokens + overhead "
            f"{_fmt_gib(overhead)}), usable RAM is "
            f"{_fmt_gib(usable_ram)} of {_fmt_gib(device.ram_total_bytes)} "
            "total after OS/EVE reserve; refused")
    if req.requires_gpu and placement != "gpu":
        fits = False
        reasons.append("task requires full GPU placement, which this "
                       "device cannot provide for this model")

    fits_now = fits
    if fits and device.ram_available_bytes is not None:
        headroom = 512 * 1024 ** 2
        if ram_needed + headroom > device.ram_available_bytes:
            fits_now = False
            reasons.append(
                f"fits the device class but not right now: only "
                f"{_fmt_gib(device.ram_available_bytes)} RAM free, "
                f"needs ~{_fmt_gib(ram_needed)} plus headroom; "
                "defer or free memory first")

    if not fits:
        placement_out = "none"
    else:
        placement_out = placement
    return RuntimeEstimate(
        model_name=model.name, context_tokens=ctx,
        weights_bytes=weights, kv_cache_bytes=kv,
        overhead_bytes=overhead, total_bytes=total,
        placement=placement_out,
        gpu_fraction=gpu_fraction if fits else 0.0,
        fits=fits, fits_now=fits_now,
        speed_class=_speed_class(model, placement_out, device),
        reasons=tuple(reasons))


# --------------------------------------------------------------------------
# Selection
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Selection:
    chosen: ModelSpec | None
    estimate: RuntimeEstimate | None
    task: TaskRequirement
    rejected: tuple[dict, ...] = ()
    reasons: tuple[str, ...] = ()
    kept_current: bool = False
    deferred: bool = False

    @property
    def ok(self) -> bool:
        return self.chosen is not None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "chosen": self.chosen.to_dict() if self.chosen else None,
            "estimate": self.estimate.to_dict() if self.estimate else None,
            "task": {"name": self.task.name, "kind": self.task.kind,
                     "context_tokens": self.task.context_tokens,
                     "min_params_b": self.task.min_params_b,
                     "requires_gpu": self.task.requires_gpu},
            "rejected": list(self.rejected),
            "reasons": list(self.reasons),
            "kept_current": self.kept_current,
            "deferred": self.deferred,
        }


def _target_params(device: DeviceResources) -> float:
    """Preferred size class for balanced selection (mirrors the
    provider's RAM classes: ~3B on 8 GiB, larger only with real RAM)."""
    ram = device.ram_total_bytes
    if not ram:
        return 0.0
    # A real GPU raises the sensible class too: weights live in VRAM.
    if device.vram_total_bytes:
        ram = max(ram, device.vram_total_bytes)
    if ram <= 9 * GIB:
        return 3.0
    if ram <= 17 * GIB:
        return 7.0
    if ram <= 33 * GIB:
        return 14.0
    return 32.0


def select_model(device, task=None, catalog=None,
                 context_tokens: int | None = None,
                 prefer: str = "balanced",
                 installed_names=None,
                 forced_name: str | None = None) -> Selection:
    """Pick a suitable model for device+task, or refuse with reasons.

    ``installed_names`` (when given) restricts candidates to models
    actually installed — selection never implies a download.
    ``forced_name`` is still subject to the oversized refusal.
    ``prefer``: ``balanced`` (size class for the RAM), ``quality``
    (largest fitting), or ``speed`` (smallest adequate).
    """
    if prefer not in ("balanced", "quality", "speed"):
        raise ValueError("prefer must be balanced|quality|speed")
    device = DeviceResources.from_any(device)
    req = TaskRequirement.from_any(task, context_tokens)
    models = list(catalog) if catalog is not None else list(DEFAULT_CATALOG)
    installed = None if installed_names is None else {
        str(n) for n in installed_names}

    rejected: list[dict] = []
    candidates: list[tuple[ModelSpec, RuntimeEstimate]] = []
    for model in models:
        if forced_name and model.name != forced_name:
            continue
        if installed is not None and model.name not in installed:
            rejected.append({"name": model.name,
                             "reason": "not installed; EVE does not "
                                       "download models on its own"})
            continue
        if model.kind != req.kind:
            rejected.append({"name": model.name,
                             "reason": f"kind {model.kind} != task kind "
                                       f"{req.kind}"})
            continue
        if req.name not in model.tasks and req.name != req.kind:
            rejected.append({"name": model.name,
                             "reason": f"not catalogued for task "
                                       f"{req.name!r}"})
            continue
        estimate = estimate_runtime(model, device, req)
        if not estimate.fits or not estimate.fits_now:
            rejected.append({"name": model.name,
                             "reason": "; ".join(estimate.reasons)
                             or "does not fit"})
            continue
        candidates.append((model, estimate))

    if forced_name and not any(m.name == forced_name for m in models):
        return Selection(None, None, req, tuple(rejected),
                         (f"forced model {forced_name!r} is not in the "
                          "catalog; refused, nothing downloaded",))
    if not candidates:
        why = ("no catalog model fits this device/task; oversized "
               "models are refused rather than run into swap/failure"
               if not forced_name else
               f"forced model {forced_name!r} refused for this "
               "device/task (see rejected reasons)")
        return Selection(None, None, req, tuple(rejected), (why,))

    target = _target_params(device)

    def score(pair: tuple[ModelSpec, RuntimeEstimate]) -> tuple:
        model, estimate = pair
        headroom_bonus = 0.0
        if device.usable_ram_bytes:
            headroom_bonus = min(
                0.2, (device.usable_ram_bytes - estimate.total_bytes)
                / device.usable_ram_bytes * 0.2)
        if prefer == "quality":
            return (model.quality_rank, model.params_b)
        if prefer == "speed":
            return (-model.params_b, model.quality_rank)
        # balanced: near the RAM's target class, quality as tie-break
        return (-abs(model.params_b - target) + headroom_bonus,
                model.quality_rank)

    model, estimate = max(candidates, key=score)
    reasons = [
        f"selected {model.name} ({model.params_b:g}B {model.quant}) "
        f"for task {req.name!r}: estimated {_fmt_gib(estimate.total_bytes)}"
        f" at {req.context_tokens} context tokens, placement "
        f"{estimate.placement}, speed class {estimate.speed_class} "
        "(estimate, not measured)",
    ]
    reasons.extend(estimate.reasons)
    return Selection(model, estimate, req, tuple(rejected),
                     tuple(reasons))


# --------------------------------------------------------------------------
# Lifecycle policy: keep during task, unload when idle, re-evaluate
# --------------------------------------------------------------------------

@dataclass
class _Pending:
    device: DeviceResources
    task: TaskRequirement
    reason: str


class AdaptiveModelManager:
    """Stateful policy around selection.

    Tracks the currently-loaded model (as decided here; the caller
    performs the real load/unload), running tasks, idle time, and a
    pending re-evaluation.  All time comes from an injectable clock so
    the policy is deterministically testable.
    """

    def __init__(self, device, catalog=None,
                 idle_unload_seconds: float = 300.0,
                 clock=time.monotonic) -> None:
        if idle_unload_seconds < 0:
            raise ValueError("idle_unload_seconds must be >= 0")
        self.device = DeviceResources.from_any(device)
        self.catalog = tuple(catalog) if catalog is not None \
            else DEFAULT_CATALOG
        self.idle_unload_seconds = float(idle_unload_seconds)
        self._clock = clock
        self._lock = threading.RLock()
        self.current: ModelSpec | None = None
        self.current_estimate: RuntimeEstimate | None = None
        self._loaded_at: float | None = None
        self._last_used_at: float | None = None
        self._running: set[str] = set()
        self._pending: _Pending | None = None
        self.events: list[dict] = []

    # -- introspection -------------------------------------------------
    @property
    def running_tasks(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._running))

    @property
    def has_pending_reevaluation(self) -> bool:
        return self._pending is not None

    def _event(self, kind: str, reason: str) -> dict:
        entry = {"kind": kind, "reason": reason,
                 "model": self.current.name if self.current else None,
                 "at": self._clock()}
        self.events.append(entry)
        return entry

    def status(self) -> dict:
        with self._lock:
            now = self._clock()
            return {
                "device": self.device.to_dict(),
                "current_model": self.current.name if self.current else None,
                "estimate": (self.current_estimate.to_dict()
                             if self.current_estimate else None),
                "running_tasks": list(self.running_tasks),
                "idle_seconds": (round(now - self._last_used_at, 3)
                                 if self._last_used_at is not None
                                 else None),
                "idle_unload_seconds": self.idle_unload_seconds,
                "pending_reevaluation": self._pending is not None,
                "events": list(self.events[-20:]),
            }

    # -- task bracketing ----------------------------------------------
    def begin_task(self, task_id: str) -> None:
        with self._lock:
            self._running.add(str(task_id))
            self._last_used_at = self._clock()

    def end_task(self, task_id: str) -> dict:
        """End a task; if now idle, apply any pending re-evaluation."""
        with self._lock:
            self._running.discard(str(task_id))
            self._last_used_at = self._clock()
            if not self._running and self._pending is not None:
                return self._apply_pending_locked()
            return {"action": "none",
                    "reason": "task ended; no pending re-evaluation"
                    if not self._running else
                    "other tasks still running; current model kept"}

    @contextmanager
    def task_running(self, task_id: str):
        self.begin_task(task_id)
        try:
            yield self
        finally:
            self.end_task(task_id)

    def note_used(self) -> None:
        with self._lock:
            self._last_used_at = self._clock()

    # -- selection / loading decision ----------------------------------
    def select_for_task(self, task=None, context_tokens: int | None = None,
                        prefer: str = "balanced", installed_names=None,
                        forced_name: str | None = None) -> Selection:
        """Select (and mark loaded) a model for a task.

        While any task is running the current model is kept as-is,
        even if a better one now fits; the better selection is stored
        as pending and applied when the manager goes idle.
        """
        req = TaskRequirement.from_any(task, context_tokens)
        with self._lock:
            if self._running and self.current is not None:
                self._pending = _Pending(
                    self.device, req,
                    "selection requested during a running task")
                self._event("kept_current",
                            "running task keeps its model; "
                            "re-evaluation deferred until idle")
                return Selection(
                    self.current, self.current_estimate, req, (),
                    ("kept current model "
                     f"{self.current.name}: a task is running, so the "
                     "model is not swapped mid-task; re-evaluation "
                     "deferred until idle",),
                    kept_current=True, deferred=True)
            selection = select_model(
                self.device, req, catalog=self.catalog, prefer=prefer,
                installed_names=installed_names, forced_name=forced_name)
            if selection.chosen is not None:
                self._adopt_locked(selection)
            return selection

    def _adopt_locked(self, selection: Selection) -> None:
        changed = (self.current is None
                   or self.current.name != selection.chosen.name)
        self.current = selection.chosen
        self.current_estimate = selection.estimate
        now = self._clock()
        if changed:
            self._loaded_at = now
        self._last_used_at = now
        self._event("selected" if changed else "reselected",
                    "; ".join(selection.reasons))

    # -- unload policy ---------------------------------------------------
    def should_unload(self, now: float | None = None) -> tuple[bool, str]:
        with self._lock:
            if self.current is None:
                return False, "no model loaded"
            if self._running:
                return False, ("task running; never unload from under "
                               "a running task")
            if self._last_used_at is None:
                return False, "no usage timestamp recorded"
            idle = (self._clock() if now is None else now) \
                - self._last_used_at
            if idle >= self.idle_unload_seconds:
                return True, (f"idle {idle:.0f}s >= "
                              f"{self.idle_unload_seconds:.0f}s policy; "
                              "unload to free RAM/VRAM")
            return False, (f"idle {idle:.0f}s < "
                           f"{self.idle_unload_seconds:.0f}s policy; keep")

    def unload_unused(self, now: float | None = None) -> dict:
        """Apply the idle-unload policy.  Returns the decision; the
        caller performs the real unload when ``action == 'unload'``."""
        with self._lock:
            should, reason = self.should_unload(now)
            if not should:
                return {"action": "keep",
                        "model": self.current.name if self.current else None,
                        "reason": reason}
            name = self.current.name if self.current else None
            self._event("unload_unused", reason)
            self.current = None
            self.current_estimate = None
            self._loaded_at = None
            return {"action": "unload", "model": name, "reason": reason}

    def unload(self, reason: str = "manual unload") -> dict:
        with self._lock:
            if self._running:
                return {"action": "keep",
                        "model": self.current.name if self.current else None,
                        "reason": "task running; unload refused until idle"}
            name = self.current.name if self.current else None
            if name is not None:
                self._event("unload", reason)
            self.current = None
            self.current_estimate = None
            self._loaded_at = None
            return {"action": "unload" if name else "none",
                    "model": name, "reason": reason}

    # -- device change / upgrade ----------------------------------------
    def reevaluate_on_device_change(self, new_device,
                                    task=None) -> dict:
        """Re-evaluate after a hardware change (upgrade or downgrade).

        Idle: re-select immediately; a current model that no longer
        fits is unloaded, a better fitting model replaces it.
        Running: keep the current model, defer to idle — the report
        says so instead of pretending the upgrade already applies.
        """
        new_device = DeviceResources.from_any(new_device)
        req = TaskRequirement.from_any(task) if task is not None else \
            TaskRequirement()
        with self._lock:
            before = self.current.name if self.current else None
            if self._running:
                self._pending = _Pending(new_device, req,
                                         "device changed during task")
                self._event("reevaluation_deferred",
                            "device changed while a task is running; "
                            "current model kept until idle")
                return {"action": "deferred", "before": before,
                        "after": before, "changed": False,
                        "deferred": True,
                        "reason": "task running; current model kept, "
                                  "upgrade re-evaluated when idle"}
            self.device = new_device
            return self._reevaluate_locked(req, before)

    # Backwards-friendly alias: upgrades are the common case.
    reevaluate_on_upgrade = reevaluate_on_device_change

    def _apply_pending_locked(self) -> dict:
        pending, self._pending = self._pending, None
        before = self.current.name if self.current else None
        self.device = pending.device
        result = self._reevaluate_locked(pending.task, before)
        result["applied_pending"] = pending.reason
        return result

    def _reevaluate_locked(self, req: TaskRequirement,
                           before: str | None) -> dict:
        selection = select_model(self.device, req, catalog=self.catalog)
        if selection.chosen is None:
            # Nothing fits the (possibly downgraded) device: unload
            # rather than keep an oversized model resident.
            if self.current is not None:
                self._event("unload_oversized",
                            "no model fits the new device; current "
                            "model unloaded instead of kept oversized")
            self.current = None
            self.current_estimate = None
            self._loaded_at = None
            return {"action": "unload", "before": before, "after": None,
                    "changed": before is not None, "deferred": False,
                    "reason": "; ".join(selection.reasons),
                    "selection": selection.to_dict()}
        self._adopt_locked(selection)
        after = selection.chosen.name
        return {"action": "selected", "before": before, "after": after,
                "changed": before != after, "deferred": False,
                "reason": "; ".join(selection.reasons),
                "selection": selection.to_dict()}
