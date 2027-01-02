"""Model provider layer for EVE's central brain: one honest door to a model.

Zero budget, standard library only, target device 8 GB RAM.

Providers
---------
``OllamaProvider``   Local Ollama the owner installed himself. This is
                     the default and the only provider that can ever
                     produce model text. EVE never downloads a model,
                     never pulls, and rejects models too large for the
                     detected RAM before running them.
``ExternalProvider`` Placeholder for a cloud/external model. Disabled
                     by default, explicit-opt-in only, and even then
                     unconfigured in this layer: it performs no network
                     call, holds no key, and reports itself unavailable
                     frankly. Wiring a real external service is a
                     separate owner-approved decision (account, key,
                     cost, data leaving the device).
``OfflineProvider``  The honest no-model provider. It does not invent
                     language; it declares the mode and lets the
                     conversation engine answer from context / memory /
                     tools. Its own text is only a last-resort notice.

Selection is by detected device (RAM + CPU, stdlib only) and by the
models Ollama actually reports via ``/api/tags``: on 8 GB a ~3B model
is preferred and 7B+ / oversized files are rejected with a stated
reason. Every probe / chat / embed decision is appended to the
provider's bounded ``event_log`` so routing can be audited.

Nothing here fakes intelligence: without a real local model the status
says so in plain Arabic and callers fall back to the offline brain.
"""

from __future__ import annotations

import json
import math
import os
import platform
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Protocol, runtime_checkable

GIB = 1024 ** 3
TARGET_RAM_BYTES = 8 * GIB  # owner's machine; assumed when detection fails

# Historical 8 GB ceiling: fits beside Windows + EVE. Kept exact so
# model_fits() with no RAM argument behaves as it always has.
MAX_MODEL_BYTES = 3_800_000_000
MAX_MODEL_PARAMS_B = 4.0  # ~3B class on 8 GB; 7B+ rejected there

# qwen2.5:3b first: strongest Arabic in the ~3B class that fits 8 GB,
# and it is the model the one-click setup installs (eve.model_setup).
PREFERRED_MODELS = ("qwen2.5:3b", "llama3.2:3b", "qwen2.5:1.5b",
                    "llama3.2:1b", "gemma2:2b", "phi3:mini")

# Probe cache lifetimes. Negative results expire fast so a model the
# owner just installed/started is noticed within seconds; positive
# results are trusted longer so status checks stay cheap. A failed
# chat invalidates the cache immediately (see OllamaProvider.chat).
PROBE_TTL_NEGATIVE_S = 15.0
PROBE_TTL_POSITIVE_S = 60.0
# Keep the model resident between turns instead of paying a cold
# reload (slow on 8 GB) for every message.
CHAT_KEEP_ALIVE = "10m"
EMBEDDING_MODELS = ("nomic-embed-text", "all-minilm", "mxbai-embed-large")

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_VALID_ROLES = frozenset({"system", "user", "assistant", "tool"})
_MAX_MESSAGES = 40
_MAX_MESSAGE_CHARS = 8_000
_LOG_CAP = 200


class ProviderError(RuntimeError):
    """A provider was selected but failed to produce a usable reply."""


# ----------------------------------------------------------------------
# Device detection (stdlib only, never raises)
# ----------------------------------------------------------------------

@dataclass
class DeviceProfile:
    total_ram_bytes: int | None = None
    available_ram_bytes: int | None = None
    cpu_count: int | None = None
    cpu_name: str = ""
    system: str = ""
    machine: str = ""
    ram_source: str = "unknown"  # /proc/meminfo | windows | sysconf | env | assumed-8gb

    @property
    def ram_gb(self) -> float | None:
        return (self.total_ram_bytes / GIB
                if self.total_ram_bytes else None)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["ram_gb"] = (round(self.ram_gb, 2)
                          if self.ram_gb is not None else None)
        return data


def parse_meminfo(text: str) -> tuple[int | None, int | None]:
    """Linux /proc/meminfo -> (total_bytes, available_bytes)."""
    total = available = None
    for line in str(text).splitlines():
        match = re.match(r"(MemTotal|MemAvailable):\s+(\d+)\s*kB", line)
        if match:
            value = int(match.group(2)) * 1024
            if match.group(1) == "MemTotal":
                total = value
            else:
                available = value
    return total, available


def _ram_windows() -> tuple[int | None, int | None]:
    import ctypes

    class _MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(_MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(  # type: ignore[attr-defined]
            ctypes.byref(status)):
        return None, None
    return int(status.ullTotalPhys) or None, int(status.ullAvailPhys) or None


def _ram_sysconf() -> tuple[int | None, int | None]:
    pages = os.sysconf("SC_PHYS_PAGES")
    page_size = os.sysconf("SC_PAGE_SIZE")
    total = int(pages) * int(page_size)
    available = None
    try:
        available = int(os.sysconf("SC_AVPHYS_PAGES")) * int(page_size)
    except (ValueError, OSError, AttributeError):
        pass
    return total or None, available or None


def detect_device(ram_bytes: int | None = None) -> DeviceProfile:
    """Best-effort RAM/CPU detection. Never raises; unknown RAM is
    reported as the assumed 8 GB target, labeled as assumed.

    ``ram_bytes`` (or env ``EVE_RAM_GB``) is an explicit override, used
    by tests and by an owner whose detection is wrong."""
    profile = DeviceProfile(
        cpu_count=os.cpu_count(),
        cpu_name=platform.processor() or "",
        system=platform.system() or "",
        machine=platform.machine() or "",
    )
    override = ram_bytes
    if override is None and os.environ.get("EVE_RAM_GB"):
        try:
            override = int(float(os.environ["EVE_RAM_GB"]) * GIB)
        except ValueError:
            override = None
    if override:
        profile.total_ram_bytes = int(override)
        profile.ram_source = "explicit" if ram_bytes else "env"
        return profile
    attempts = []
    if profile.system == "Windows":
        attempts.append(("windows", _ram_windows))
    attempts.append(("/proc/meminfo", lambda: parse_meminfo(
        open("/proc/meminfo", encoding="utf-8").read())))
    attempts.append(("sysconf", _ram_sysconf))
    for source, fn in attempts:
        try:
            total, available = fn()
        except Exception:
            continue
        if total:
            profile.total_ram_bytes = int(total)
            profile.available_ram_bytes = (
                int(available) if available else None)
            profile.ram_source = source
            return profile
    profile.total_ram_bytes = TARGET_RAM_BYTES
    profile.ram_source = "assumed-8gb"
    return profile


# ----------------------------------------------------------------------
# RAM-aware model sizing / selection (pure functions, unit-testable)
# ----------------------------------------------------------------------

def budget_for_ram(ram_bytes: int | None) -> int:
    """Largest model file we will run: ~45% of RAM, capped at the
    historical 3.8 GB on an 8 GB machine (Windows + EVE need the rest)."""
    ram = int(ram_bytes) if ram_bytes else TARGET_RAM_BYTES
    budget = int(ram * 0.45)
    if ram <= 9 * GIB:
        budget = min(budget, MAX_MODEL_BYTES)
    return max(budget, 200_000_000)


def params_cap_for_ram(ram_bytes: int | None) -> float:
    ram = int(ram_bytes) if ram_bytes else TARGET_RAM_BYTES
    if ram <= 9 * GIB:
        return MAX_MODEL_PARAMS_B
    if ram <= 17 * GIB:
        return 9.0
    if ram <= 33 * GIB:
        return 15.0
    return 35.0


def target_params_for_ram(ram_bytes: int | None) -> float:
    """Preferred size class: ~3B on 8 GB, larger only with real RAM."""
    ram = int(ram_bytes) if ram_bytes else TARGET_RAM_BYTES
    if ram <= 9 * GIB:
        return 3.0
    if ram <= 17 * GIB:
        return 7.0
    if ram <= 33 * GIB:
        return 14.0
    return 32.0


def _ram_label(ram_bytes: int | None) -> str:
    # Detected RAM reads 7.81 GiB on an "8 GB" machine; label the
    # class the owner bought, not the kernel's exact figure.
    ram = int(ram_bytes) if ram_bytes else TARGET_RAM_BYTES
    return f"{round(ram / GIB):g} جيجا"


def param_size_b(name: str, details: dict | None = None) -> float | None:
    """'llama3.1:8b' -> 8.0; Ollama details '3.2B' -> 3.2; else None."""
    if details:
        raw = str(details.get("parameter_size") or "")
        match = re.search(r"(\d+(?:\.\d+)?)\s*B\b", raw, re.IGNORECASE)
        if match:
            return float(match.group(1))
    match = re.search(r"[:\-_](\d+(?:\.\d+)?)b\b", str(name).lower())
    return float(match.group(1)) if match else None


def model_fits(name: str, size_bytes: int | None = None,
               ram_bytes: int | None = None,
               params_b: float | None = None) -> tuple[bool, str]:
    """RAM gate: reject oversized models before ever running them.

    With no ``ram_bytes`` this is the original 8 GB gate, unchanged."""
    budget = budget_for_ram(ram_bytes)
    if size_bytes and int(size_bytes) > budget:
        return False, (f"النموذج {name} حجمه أكبر من اللي تستحمله "
                       f"ذاكرة {_ram_label(ram_bytes)} براحتها، "
                       "فمش هشغله.")
    params = params_b if params_b is not None else param_size_b(name)
    cap = params_cap_for_ram(ram_bytes)
    if params is not None and params > cap:
        return False, (f"النموذج {name} ({params:g}B) أكبر من فئة "
                       f"~{target_params_for_ram(ram_bytes):g}B المناسبة "
                       f"لذاكرة {_ram_label(ram_bytes)}، فمش هشغله.")
    if not size_bytes and params is None:
        return False, (f"مش عارفة حجم النموذج {name}، فمش هشغله "
                       "على عمايا.")
    return True, ""


def _is_embedding_name(name: str) -> bool:
    lowered = str(name).lower()
    return ("embed" in lowered
            or any(lowered == m or lowered.startswith(m + ":")
                   for m in EMBEDDING_MODELS))


def describe_models(raw_models: list, ram_bytes: int | None) -> list[dict]:
    """Normalize an Ollama /api/tags model list with fit verdicts."""
    described = []
    for entry in raw_models or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        name = str(entry["name"])
        size = int(entry.get("size") or 0) or None
        params = param_size_b(name, entry.get("details") or {})
        fits, why = model_fits(name, size, ram_bytes, params)
        described.append({
            "name": name, "size_bytes": size, "params_b": params,
            "kind": "embed" if _is_embedding_name(name) else "chat",
            "fits": fits, "reject_reason": why,
        })
    return described


def select_model(models: list[dict], ram_bytes: int | None,
                 forced: str | None = None) -> tuple[str | None, str]:
    """Pick the chat model closest to the RAM's target class (~3B on
    8 GB); known-good names win ties. Returns (name|None, reason)."""
    chat = [m for m in models if m["kind"] == "chat"]
    if forced:
        hit = next((m for m in chat if m["name"] == forced), None)
        if hit is None:
            return None, (f"النموذج المطلوب {forced} مش متثبت، "
                          "ومش هنزل حاجة من غير ما تقولي.")
        if not hit["fits"]:
            return None, hit["reject_reason"]
        return forced, ""
    fitting = [m for m in chat if m["fits"]]
    if not fitting:
        if chat:
            return None, ("النماذج المتثبتة أكبر من اللي تستحمله ذاكرة "
                          f"{_ram_label(ram_bytes)} براحتها، فمش هشغلها.")
        return None, ("Ollama موجود بس مفيش نموذج صغير متثبت، "
                      "ومش هنزل حاجة من غير ما تقولي.")
    target = target_params_for_ram(ram_bytes)

    def score(model: dict) -> tuple:
        params = model["params_b"]
        if params is None:  # estimate from file size for scoring only
            params = (model["size_bytes"] or 0) / 650_000_000
        bonus = 0.0
        if model["name"] in PREFERRED_MODELS:
            idx = PREFERRED_MODELS.index(model["name"])
            bonus = 0.15 * (len(PREFERRED_MODELS) - idx) / len(
                PREFERRED_MODELS)
        return (-abs(params - target) + bonus,
                -(model["size_bytes"] or 0))

    return max(fitting, key=score)["name"], ""


def select_embedding_model(models: list[dict]) -> str | None:
    fitting = [m for m in models if m["kind"] == "embed" and m["fits"]]
    for preferred in EMBEDDING_MODELS:
        hit = next((m for m in fitting
                    if m["name"] == preferred
                    or m["name"].startswith(preferred + ":")), None)
        if hit:
            return hit["name"]
    return fitting[0]["name"] if fitting else None


# ----------------------------------------------------------------------
# Provider abstraction
# ----------------------------------------------------------------------

@runtime_checkable
class ModelProvider(Protocol):
    """Contract every provider satisfies. ``available``/``health``
    never raise; ``chat`` raises ProviderError on failure so the
    router can fall back and log it; ``embed`` returns None when no
    embedding model is usable (declared, never faked)."""

    name: str
    mode: str  # "model" | "offline" | "external"
    capabilities: frozenset

    def available(self) -> dict: ...
    def health(self) -> dict: ...
    def chat(self, messages: list[dict], task: str = "chat") -> dict: ...
    def embed(self, text: str) -> list[float] | None: ...


def normalize_messages(messages: list[dict]) -> list[dict]:
    """Validate + bound context messages for a small local model.
    Keeps the system message and the most recent turns."""
    if not isinstance(messages, (list, tuple)) or not messages:
        raise ProviderError("مفيش رسايل أبعتها للنموذج")
    cleaned = []
    for message in messages:
        if not isinstance(message, dict):
            raise ProviderError("رسالة مش سليمة الشكل")
        role = str(message.get("role") or "user").lower()
        content = str(message.get("content") or "").strip()
        if role not in _VALID_ROLES or not content:
            continue
        cleaned.append({"role": role,
                        "content": content[:_MAX_MESSAGE_CHARS]})
    if not cleaned:
        raise ProviderError("الرسايل فاضية، مفيش حاجة أبعتها للنموذج")
    if len(cleaned) > _MAX_MESSAGES:
        head = [m for m in cleaned if m["role"] == "system"][:1]
        cleaned = head + cleaned[-(_MAX_MESSAGES - len(head)):]
    return cleaned


class _LoggingProvider:
    """Bounded audit log shared by concrete providers."""

    name = "provider"
    event_log: list[dict]

    def _log_event(self, event: str, outcome: str, model=None,
                   detail: str = "") -> None:
        self.event_log.append({
            "ts": time.time(), "event": event, "provider": self.name,
            "model": model, "outcome": outcome, "detail": detail,
        })
        self.event_log = self.event_log[-_LOG_CAP:]


# ----------------------------------------------------------------------
# Ollama (local default)
# ----------------------------------------------------------------------

class OllamaProvider(_LoggingProvider):
    """Localhost Ollama only (remote host needs explicit opt-in).
    Probes, never downloads, never raises from ``available``/``health``;
    ``chat`` raises ProviderError after bounded retries."""

    name = "ollama"
    mode = "model"
    capabilities = frozenset({"chat", "embed"})

    def __init__(self, host: str | None = None, opener=None,
                 probe_timeout: float = 0.8, chat_timeout: float = 30.0,
                 retries: int = 1, model: str | None = None,
                 device: DeviceProfile | None = None,
                 ram_bytes: int | None = None,
                 allow_remote: bool | None = None,
                 sleep_fn=time.sleep,
                 clock_fn=time.monotonic) -> None:
        self.host = (host or os.environ.get(
            "EVE_OLLAMA_HOST", "http://127.0.0.1:11434")).rstrip("/")
        self._opener = opener or urllib.request.urlopen
        self.probe_timeout = max(0.05, min(float(probe_timeout), 5.0))
        self.chat_timeout = max(0.1, min(float(chat_timeout), 120.0))
        self.retries = max(0, min(int(retries), 2))  # hard cap: no loops
        self.forced_model = model or os.environ.get("EVE_OLLAMA_MODEL")
        self.device = device or detect_device(ram_bytes)
        if allow_remote is None:
            allow_remote = os.environ.get("EVE_OLLAMA_ALLOW_REMOTE") == "1"
        self.allow_remote = bool(allow_remote)
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._probe_cache: dict | None = None
        self._probe_cached_at: float | None = None
        self.event_log: list[dict] = []

    # -- host safety ----------------------------------------------------
    def _host_blocked_reason(self) -> str:
        parsed = urllib.parse.urlparse(self.host)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return f"عنوان Ollama مش سليم: {self.host}"
        if parsed.hostname.lower() not in _LOCAL_HOSTS \
                and not self.allow_remote:
            return ("عنوان Ollama مش على الجهاز ده، ومش هكلم جهاز "
                    "تاني من غير ما تفعّل ده بنفسك "
                    "(EVE_OLLAMA_ALLOW_REMOTE=1).")
        return ""

    # -- HTTP -----------------------------------------------------------
    def _request_json(self, path: str, timeout: float,
                      payload: dict | None = None) -> dict:
        data = (json.dumps(payload).encode("utf-8")
                if payload is not None else None)
        request = urllib.request.Request(
            f"{self.host}{path}", data=data,
            headers={"Content-Type": "application/json"} if data else {})
        with self._opener(request, timeout=timeout) as response:
            parsed = json.loads(response.read().decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ProviderError("رد Ollama مش JSON سليم")
        return parsed

    # -- discovery / health ----------------------------------------------
    def discover_models(self, refresh: bool = False) -> list[dict]:
        """Models Ollama reports, each with a RAM fit verdict.
        Empty list when Ollama is unreachable (see probe reason)."""
        return list(self.probe(refresh=refresh).get("model_details") or [])

    def probe(self, refresh: bool = False) -> dict:
        """{available, model, mode, embedding_model, models,
        model_details, rejected, device, budget_bytes, reason,
        latency_ms}. ``mode`` is the effective mode ("model" only
        when a fitting chat model really answers the probe, else
        "offline") and ``reason`` always says why, in Arabic.

        Cached: 15 s when unavailable, 60 s when available, so a
        freshly started Ollama is noticed quickly without probing
        on every status check. ``refresh=True`` bypasses the cache.
        """
        if self._probe_cache is not None and not refresh:
            ttl = (PROBE_TTL_POSITIVE_S
                   if self._probe_cache.get("available")
                   else PROBE_TTL_NEGATIVE_S)
            age = self._clock() - (self._probe_cached_at or 0.0)
            if age < ttl:
                return dict(self._probe_cache)
        result = self._probe()
        self._probe_cache = result
        self._probe_cached_at = self._clock()
        return dict(result)

    def invalidate_probe(self) -> None:
        """Drop the cached probe; the next probe really re-checks.

        Called after a chat failure: a model that just failed must
        not keep reporting itself available from a stale cache."""
        self._probe_cache = None
        self._probe_cached_at = None

    def _probe(self) -> dict:
        ram = self.device.total_ram_bytes
        base = {"provider": self.name, "available": False, "model": None,
                "mode": "offline",
                "embedding_model": None, "models": [], "model_details": [],
                "rejected": [], "reason": "", "latency_ms": None,
                "device": self.device.to_dict(),
                "budget_bytes": budget_for_ram(ram),
                "target_params_b": target_params_for_ram(ram)}
        if os.environ.get("EVE_OLLAMA") == "0":
            base["reason"] = ("النموذج المحلي مقفول من الإعدادات "
                              "(EVE_OLLAMA=0).")
            self._log_event("probe", "disabled", detail=base["reason"])
            return base
        blocked = self._host_blocked_reason()
        if blocked:
            base["reason"] = blocked
            self._log_event("probe", "blocked-host", detail=blocked)
            return base
        started = time.monotonic()
        try:
            data = self._request_json("/api/tags", self.probe_timeout)
        except Exception as error:
            base["reason"] = ("مفيش Ollama شغال على الجهاز ده، فأنا "
                              "شغالة بمخي المحلي من غير نموذج لغوي.")
            self._log_event("probe", "unreachable",
                            detail=f"{type(error).__name__}: {error}")
            return base
        base["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        details = describe_models(data.get("models") or [], ram)
        base["model_details"] = details
        base["models"] = [m["name"] for m in details]
        base["rejected"] = [{"name": m["name"],
                             "reason": m["reject_reason"]}
                            for m in details if not m["fits"]]
        base["embedding_model"] = select_embedding_model(details)
        model, reason = select_model(details, ram, self.forced_model)
        if model:
            base.update(available=True, model=model, mode="model",
                        reason=f"نموذج محلي شغال: {model} على ذاكرة "
                               f"{_ram_label(ram)}.")
            self._log_event("probe", "available", model=model,
                            detail=f"ram={_ram_label(ram)} "
                                   f"embed={base['embedding_model']}")
        else:
            base["reason"] = reason
            self._log_event("probe", "no-fitting-model", detail=reason)
        return base

    def available(self) -> dict:
        return self.probe()

    def health(self) -> dict:
        status = self.probe(refresh=True)
        status["ok"] = bool(status["available"])
        status["frank"] = (
            f"نموذج محلي شغال: {status['model']} على ذاكرة "
            f"{_ram_label(self.device.total_ram_bytes)}."
            if status["available"] else
            status["reason"] or "النموذج المحلي مش متاح.")
        return status

    # -- chat -------------------------------------------------------------
    def _chat_options(self, task: str) -> dict:
        # 4096 context: enough for system + recent turns + tool
        # results on the 8 GB target with a ~3B model resident
        # (keep_alive below); 500 predicted tokens so Arabic replies
        # are not cut mid-sentence; repeat_penalty curbs the small
        # model's tendency to loop phrases.
        return {"num_ctx": 4096,
                "num_predict": 500,
                "repeat_penalty": 1.1,
                "temperature": 0.2 if task in ("plan", "summarize")
                else 0.4}

    def chat(self, messages: list[dict], task: str = "chat") -> dict:
        status = self.probe()
        if not status["available"]:
            raise ProviderError(status["reason"] or "Ollama مش متاح")
        cleaned = normalize_messages(messages)
        payload = {"model": status["model"], "messages": cleaned,
                   "stream": False, "keep_alive": CHAT_KEEP_ALIVE,
                   "options": self._chat_options(task)}
        last_error: Exception | None = None
        started = time.monotonic()
        for attempt in range(self.retries + 1):
            try:
                data = self._request_json("/api/chat", self.chat_timeout,
                                          payload)
                message = data.get("message") or {}
                text = str(message.get("content")
                           or data.get("response") or "").strip()
                if not text:
                    raise ProviderError("النموذج رجع رد فاضي")
                result = {
                    "ok": True, "text": text, "mode": "model",
                    "provider": self.name, "model": status["model"],
                    "error": None, "attempts": attempt + 1,
                    "messages_sent": len(cleaned),
                    "latency_ms": round(
                        (time.monotonic() - started) * 1000, 1),
                    "usage": {
                        "prompt_tokens": data.get("prompt_eval_count"),
                        "output_tokens": data.get("eval_count")},
                }
                self._log_event("chat", "ok", model=status["model"],
                                detail=f"task={task} attempts={attempt + 1}")
                return result
            except urllib.error.HTTPError as error:
                last_error = error
                if error.code not in (408, 429) and error.code < 500:
                    break  # client error: retrying cannot help
            except Exception as error:  # timeout / bad JSON / empty
                last_error = error
            if attempt < self.retries:
                self._sleep(min(0.2 * (2 ** attempt), 1.0))
        self.invalidate_probe()
        self._log_event("chat", "failed", model=status["model"],
                        detail=f"{type(last_error).__name__}: {last_error}")
        raise ProviderError(
            f"النموذج المحلي فشل بعد {attempt + 1} محاولة: "
            f"{type(last_error).__name__}: {last_error}")

    # -- embeddings ---------------------------------------------------------
    def embed(self, text: str) -> list[float] | None:
        """Embedding vector if a fitting embedding model is installed,
        else None (callers fall back to lexical retrieval, declared)."""
        vectors = self.embeddings([text])
        return vectors[0] if vectors else None

    def embeddings(self, texts: list[str]) -> list[list[float]] | None:
        status = self.probe()
        model = status.get("embedding_model")
        if not model or not texts:
            self._log_event("embed", "unavailable", model=model,
                            detail="no fitting embedding model installed")
            return None
        try:
            try:  # modern Ollama endpoint
                data = self._request_json(
                    "/api/embed", self.chat_timeout,
                    {"model": model, "input": list(texts)})
                raw = data.get("embeddings")
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                raw = []
                for text in texts:  # legacy endpoint, one at a time
                    legacy = self._request_json(
                        "/api/embeddings", self.chat_timeout,
                        {"model": model, "prompt": text})
                    raw.append(legacy.get("embedding"))
            vectors = []
            for vector in raw or []:
                if not isinstance(vector, list) or not vector:
                    raise ProviderError("متجه تضمين مش سليم")
                cleaned = [float(v) for v in vector]
                if not all(math.isfinite(v) for v in cleaned):
                    raise ProviderError("متجه تضمين مش سليم")
                vectors.append(cleaned)
            if len(vectors) != len(texts):
                raise ProviderError("عدد متجهات التضمين مش مطابق")
            self._log_event("embed", "ok", model=model,
                            detail=f"texts={len(texts)}")
            return vectors
        except Exception as error:
            self._log_event("embed", "failed", model=model,
                            detail=f"{type(error).__name__}: {error}")
            return None


# ----------------------------------------------------------------------
# External placeholder (explicit-only, disabled, no network ever)
# ----------------------------------------------------------------------

class ExternalProvider(_LoggingProvider):
    """Placeholder for an external/cloud model. Disabled unless the
    owner explicitly opts in (``enabled=True`` or
    ``EVE_EXTERNAL_MODEL=1``) — and even then this layer has no
    endpoint, no key and no budget, so it stays unavailable and says
    why. It never performs a network call."""

    name = "external"
    mode = "external"
    capabilities = frozenset({"chat", "embed"})

    def __init__(self, enabled: bool | None = None) -> None:
        if enabled is None:
            enabled = os.environ.get("EVE_EXTERNAL_MODEL") == "1"
        self.enabled = bool(enabled)
        self.event_log: list[dict] = []

    def _reason(self) -> str:
        if not self.enabled:
            return ("النموذج الخارجي مقفول، ومش هيتفتح غير بقرار "
                    "صريح منك.")
        return ("النموذج الخارجي لسه مش مربوط: محتاج حساب ومفتاح "
                "وموافقتك على التكلفة وإن كلامك يطلع بره الجهاز، "
                "وميزانية صفر يعني مش شغال دلوقتي.")

    def available(self) -> dict:
        return {"provider": self.name, "available": False, "model": None,
                "mode": "offline",
                "embedding_model": None, "enabled": self.enabled,
                "reason": self._reason()}

    def health(self) -> dict:
        status = self.available()
        status.update(ok=False, frank=status["reason"])
        return status

    def chat(self, messages: list[dict], task: str = "chat") -> dict:
        self._log_event("chat", "refused-disabled", detail=self._reason())
        raise ProviderError(self._reason())

    def embed(self, text: str) -> list[float] | None:
        return None


# ----------------------------------------------------------------------
# Offline (frank no-model)
# ----------------------------------------------------------------------

class OfflineProvider(_LoggingProvider):
    """The honest no-model provider. It does not invent language: it
    declares the mode and lets the conversation engine answer from
    context/memory/tools. Its own text is only a last-resort notice."""

    name = "offline"
    mode = "offline"
    capabilities = frozenset({"offline"})

    def __init__(self) -> None:
        self.event_log: list[dict] = []

    def available(self) -> dict:
        return {"provider": self.name, "available": True, "model": None,
                "mode": "offline", "embedding_model": None,
                "reason": "المخ المحلي (سياق وذاكرة وأدوات) من غير "
                          "نموذج لغوي."}

    def health(self) -> dict:
        status = self.available()
        status.update(ok=True, frank=status["reason"])
        return status

    def chat(self, messages: list[dict], task: str = "chat") -> dict:
        self._log_event("chat", "offline-notice", detail=f"task={task}")
        return {"ok": True, "mode": "offline", "provider": self.name,
                "model": None, "error": None,
                "text": "أنا شغالة دلوقتي من غير نموذج لغوي، بمخي "
                        "المحلي: سياق كلامنا وذاكرتي وأدواتي. لو ثبتّ "
                        "Ollama بنموذج صغير (~3B) هقدر أرد بحرية أكبر."}

    def embed(self, text: str) -> list[float] | None:
        return None


def build_default_providers() -> list:
    """Default chain: local Ollama, disabled external placeholder,
    frank offline. ``EVE_MODEL_PROVIDER=offline`` forces offline-only;
    ``=external`` is the explicit opt-in that still stays unconfigured
    (see ExternalProvider) and falls back honestly."""
    choice = os.environ.get("EVE_MODEL_PROVIDER", "ollama").lower()
    if choice == "offline":
        return [OfflineProvider()]
    if choice == "external":
        return [ExternalProvider(enabled=True), OllamaProvider(),
                OfflineProvider()]
    return [OllamaProvider(), ExternalProvider(), OfflineProvider()]


__all__ = [
    "DeviceProfile", "detect_device", "parse_meminfo",
    "budget_for_ram", "params_cap_for_ram", "target_params_for_ram",
    "param_size_b", "model_fits", "describe_models", "select_model",
    "select_embedding_model", "normalize_messages", "ModelProvider",
    "ProviderError", "OllamaProvider", "ExternalProvider",
    "OfflineProvider", "build_default_providers",
    "MAX_MODEL_BYTES", "MAX_MODEL_PARAMS_B", "PREFERRED_MODELS",
    "EMBEDDING_MODELS", "TARGET_RAM_BYTES",
    "PROBE_TTL_NEGATIVE_S", "PROBE_TTL_POSITIVE_S", "CHAT_KEEP_ALIVE",
]
