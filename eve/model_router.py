"""Model routing for EVE's central brain: one honest door to any model.

Zero budget, standard library only, 8 GB RAM. The only model provider
is a *local* Ollama the owner installed himself (small ~3B class);
EVE never downloads a model, never calls a paid/cloud API, and rejects
models too large for the machine. When no model is available the
router falls back to :class:`OfflineProvider`, which declares itself:
offline replies come from EVE's deterministic brain (context, memory,
tools), never from a pretend language model.

Every routing decision is logged (provider, model, reason, outcome)
so the owner/coordinator can audit why a reply came from where it did.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request

# Fits 8 GB RAM beside Windows + EVE (same ceiling as orchestrator).
MAX_MODEL_BYTES = 3_800_000_000
MAX_MODEL_PARAMS_B = 4.0  # ~3B class; 7B+ is rejected even if size unknown
PREFERRED_MODELS = ("llama3.2:3b", "qwen2.5:3b", "qwen2.5:1.5b",
                    "llama3.2:1b", "gemma2:2b", "phi3:mini")
EMBEDDING_MODELS = ("nomic-embed-text", "all-minilm", "mxbai-embed-large")

# Task -> capability a provider must offer. "offline" tasks never need
# a model; everything else degrades honestly to the offline provider.
TASK_CAPABILITIES = {
    "chat": "chat",
    "plan": "chat",
    "summarize": "chat",
    "explain": "chat",
    "embed": "embed",
    "offline": "offline",
}


class ProviderError(RuntimeError):
    """A provider was selected but failed to produce a usable reply."""


def _param_size_b(name: str) -> float | None:
    """'llama3.1:8b' -> 8.0 ; 'qwen2.5:1.5b' -> 1.5 ; else None."""
    match = re.search(r"[:\-_](\d+(?:\.\d+)?)b\b", str(name).lower())
    return float(match.group(1)) if match else None


def model_fits(name: str, size_bytes: int | None = None) -> tuple[bool, str]:
    """8 GB gate: reject oversized models before ever running them."""
    if size_bytes and int(size_bytes) > MAX_MODEL_BYTES:
        return False, (f"النموذج {name} حجمه أكبر من اللي تستحمله "
                       "ذاكرة 8 جيجا براحتها، فمش هشغله.")
    params = _param_size_b(name)
    if params is not None and params > MAX_MODEL_PARAMS_B:
        return False, (f"النموذج {name} ({params:g}B) أكبر من فئة ~3B "
                       "المناسبة لذاكرة 8 جيجا، فمش هشغله.")
    return True, ""


class OllamaProvider:
    """Localhost Ollama only. Probes, never downloads, never raises
    from ``available``; ``chat`` raises ProviderError on failure so the
    router can fall back and log it."""

    name = "ollama"
    mode = "model"
    capabilities = frozenset({"chat", "embed"})

    def __init__(self, host: str | None = None, opener=None,
                 probe_timeout: float = 0.8, chat_timeout: float = 30.0,
                 retries: int = 1, model: str | None = None) -> None:
        self.host = (host or os.environ.get(
            "EVE_OLLAMA_HOST", "http://127.0.0.1:11434")).rstrip("/")
        self._opener = opener or urllib.request.urlopen
        self.probe_timeout = probe_timeout
        self.chat_timeout = chat_timeout
        self.retries = max(0, min(int(retries), 2))  # hard cap: no loops
        self.forced_model = model or os.environ.get("EVE_OLLAMA_MODEL")
        self._probe_cache: dict | None = None

    # -- probing ------------------------------------------------------
    def _get_json(self, path: str, timeout: float) -> dict:
        request = urllib.request.Request(f"{self.host}{path}")
        with self._opener(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not isinstance(data, dict):
            raise ProviderError("رد Ollama مش JSON سليم")
        return data

    def probe(self, refresh: bool = False) -> dict:
        """{available, model, embedding_model, models, reason}."""
        if self._probe_cache is not None and not refresh:
            return dict(self._probe_cache)
        result = self._probe()
        self._probe_cache = result
        return dict(result)

    def _probe(self) -> dict:
        base = {"provider": self.name, "available": False, "model": None,
                "embedding_model": None, "models": [], "reason": ""}
        if os.environ.get("EVE_OLLAMA") == "0":
            base["reason"] = ("النموذج المحلي مقفول من الإعدادات "
                              "(EVE_OLLAMA=0).")
            return base
        try:
            data = self._get_json("/api/tags", self.probe_timeout)
        except Exception:
            base["reason"] = ("مفيش Ollama شغال على الجهاز ده، فأنا "
                              "شغالة بمخي المحلي من غير نموذج لغوي.")
            return base
        models = [m for m in (data.get("models") or [])
                  if isinstance(m, dict) and m.get("name")]
        base["models"] = [str(m["name"]) for m in models]
        sizes = {str(m["name"]): int(m.get("size") or 0) for m in models}
        for candidate in EMBEDDING_MODELS:
            hit = next((n for n in base["models"]
                        if n == candidate or n.startswith(candidate + ":")),
                       None)
            if hit and model_fits(hit, sizes.get(hit))[0]:
                base["embedding_model"] = hit
                break
        chat_models = [n for n in base["models"]
                       if "embed" not in n.lower()]
        if self.forced_model:
            if self.forced_model not in chat_models:
                base["reason"] = (f"النموذج المطلوب {self.forced_model} "
                                  "مش متثبت، ومش هنزل حاجة من غير ما تقولي.")
                return base
            fits, why = model_fits(self.forced_model,
                                   sizes.get(self.forced_model))
            if not fits:
                base["reason"] = why
                return base
            base.update(available=True, model=self.forced_model)
            return base
        for preferred in PREFERRED_MODELS:
            if preferred in chat_models and model_fits(
                    preferred, sizes.get(preferred))[0]:
                base.update(available=True, model=preferred)
                return base
        for name in chat_models:
            if model_fits(name, sizes.get(name))[0] and sizes.get(name):
                base.update(available=True, model=name)
                return base
        base["reason"] = (
            "النماذج المتثبتة أكبر من اللي تستحمله ذاكرة 8 جيجا "
            "براحتها، فمش هشغلها." if chat_models else
            "Ollama موجود بس مفيش نموذج صغير متثبت، "
            "ومش هنزل حاجة من غير ما تقولي.")
        return base

    def available(self) -> dict:
        return self.probe()

    # -- chat / embeddings ---------------------------------------------
    def _post_json(self, path: str, payload: dict, timeout: float) -> dict:
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{self.host}{path}", data=body,
            headers={"Content-Type": "application/json"})
        with self._opener(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not isinstance(data, dict):
            raise ProviderError("رد Ollama مش JSON سليم")
        return data

    def chat(self, messages: list[dict], task: str = "chat") -> dict:
        status = self.probe()
        if not status["available"]:
            raise ProviderError(status["reason"] or "Ollama مش متاح")
        payload = {
            "model": status["model"], "messages": list(messages),
            "stream": False,
            "options": {"num_ctx": 2048, "num_predict": 300,
                        "temperature": 0.4},
        }
        last_error: Exception | None = None
        for _attempt in range(self.retries + 1):
            try:
                data = self._post_json("/api/chat", payload,
                                       self.chat_timeout)
                message = data.get("message") or {}
                text = str(message.get("content")
                           or data.get("response") or "").strip()
                if not text:
                    raise ProviderError("النموذج رجع رد فاضي")
                return {"ok": True, "text": text, "mode": "model",
                        "provider": self.name, "model": status["model"],
                        "error": None}
            except Exception as error:  # timeout / bad JSON / empty
                last_error = error
        raise ProviderError(
            f"النموذج المحلي فشل بعد {self.retries + 1} محاولة: "
            f"{type(last_error).__name__}: {last_error}")

    def embed(self, text: str) -> list[float] | None:
        """Embedding vector if a small embedding model is installed,
        else None (callers fall back to lexical retrieval, declared)."""
        status = self.probe()
        model = status.get("embedding_model")
        if not model:
            return None
        try:
            data = self._post_json(
                "/api/embeddings", {"model": model, "prompt": text},
                self.chat_timeout)
            vector = data.get("embedding")
            if isinstance(vector, list) and vector:
                return [float(v) for v in vector]
        except Exception:
            return None
        return None


class OfflineProvider:
    """The honest no-model provider. It does not invent language: it
    declares the mode and lets the conversation engine answer from
    context/memory/tools. Its own text is only a last-resort notice."""

    name = "offline"
    mode = "offline"
    capabilities = frozenset({"offline"})

    def available(self) -> dict:
        return {"provider": self.name, "available": True, "model": None,
                "reason": "المخ المحلي (سياق وذاكرة وأدوات) من غير "
                          "نموذج لغوي."}

    def chat(self, messages: list[dict], task: str = "chat") -> dict:
        return {"ok": True, "mode": "offline", "provider": self.name,
                "model": None, "error": None,
                "text": "أنا شغالة دلوقتي من غير نموذج لغوي، بمخي "
                        "المحلي: سياق كلامنا وذاكرتي وأدواتي. لو ثبتّ "
                        "Ollama بنموذج صغير (~3B) هقدر أرد بحرية أكبر."}


class ModelRouter:
    """Selects a provider by task capability + real availability,
    falls back on failure, and logs every decision."""

    def __init__(self, providers: list | None = None) -> None:
        self.providers = (list(providers) if providers is not None
                          else [OllamaProvider(), OfflineProvider()])
        self.routing_log: list[dict] = []

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _status(provider) -> dict:
        try:
            status = provider.available()
        except Exception as error:
            return {"available": False, "model": None,
                    "reason": f"{type(error).__name__}: {error}"}
        if isinstance(status, bool):
            return {"available": status, "model": getattr(
                provider, "model", None), "reason": ""}
        return {"available": bool(status.get("available")),
                "model": status.get("model"),
                "reason": status.get("reason", "")}

    def _log(self, task: str, provider, model, reason: str,
             outcome: str) -> None:
        self.routing_log.append({
            "ts": time.time(), "task": task,
            "provider": getattr(provider, "name", str(provider)),
            "model": model, "reason": reason, "outcome": outcome,
        })
        self.routing_log = self.routing_log[-200:]

    # -- selection --------------------------------------------------------
    def select(self, task: str = "chat"):
        """Return the provider object chosen for ``task`` (logged)."""
        provider, _info = self._select(task)
        return provider

    def select_info(self, task: str = "chat") -> dict:
        _provider, info = self._select(task)
        return info

    def _select(self, task: str):
        capability = TASK_CAPABILITIES.get(task, "chat")
        skipped = []
        for provider in self.providers:
            caps = getattr(provider, "capabilities", frozenset())
            if capability not in caps and getattr(
                    provider, "mode", "") != "offline":
                skipped.append(f"{provider.name}: مبيعرفش {capability}")
                continue
            status = self._status(provider)
            if status["available"]:
                reason = (f"مهمة {task} محتاجة {capability}، "
                          f"{provider.name} متاح"
                          + (f" بنموذج {status['model']}"
                             if status["model"] else ""))
                self._log(task, provider, status["model"], reason,
                          "selected")
                return provider, {
                    "provider": provider.name,
                    "mode": getattr(provider, "mode", "offline"),
                    "model": status["model"], "task": task,
                    "reason": reason}
            skipped.append(f"{provider.name}: {status['reason']}")
        # No provider at all (custom list without offline): synthesize
        # the honest offline provider rather than crash or pretend.
        provider = OfflineProvider()
        reason = "مفيش مزود متاح (" + "؛ ".join(skipped) + ") فوقعنا للأوفلاين."
        self._log(task, provider, None, reason, "fallback-offline")
        return provider, {"provider": provider.name, "mode": "offline",
                          "model": None, "task": task, "reason": reason}

    def status(self) -> dict:
        providers = []
        for provider in self.providers:
            status = self._status(provider)
            providers.append({
                "provider": provider.name,
                "mode": getattr(provider, "mode", "offline"),
                "available": status["available"],
                "model": status["model"], "reason": status["reason"],
                "capabilities": sorted(
                    getattr(provider, "capabilities", [])),
            })
        model = next((p for p in providers
                      if p["mode"] == "model" and p["available"]), None)
        return {"mode": "model" if model else "offline",
                "model": model["model"] if model else None,
                "providers": providers}

    # -- chat -------------------------------------------------------------
    def chat(self, messages: list[dict], task: str = "chat") -> dict:
        """{ok, text, mode: 'model'|'offline', provider, model,
        reason, error}. Failure of a model provider falls back to
        offline and says so in ``error`` — never silently."""
        provider, info = self._select(task)
        try:
            result = provider.chat(list(messages), task=task)
            if not isinstance(result, dict) or not str(
                    result.get("text") or "").strip():
                raise ProviderError("المزود رجع رد فاضي أو مش سليم")
        except Exception as error:
            self._log(task, provider, info["model"], info["reason"],
                      f"failed: {type(error).__name__}: {error}")
            offline = next((p for p in self.providers
                            if getattr(p, "mode", "") == "offline"),
                           OfflineProvider())
            if offline is provider:
                return {"ok": False, "text": "", "mode": "offline",
                        "provider": provider.name, "model": None,
                        "reason": info["reason"],
                        "error": f"{type(error).__name__}: {error}"}
            fallback = offline.chat(list(messages), task=task)
            self._log(task, offline, None,
                      f"بديل بعد فشل {provider.name}", "fallback-offline")
            return {"ok": True, "text": fallback["text"],
                    "mode": "offline", "provider": offline.name,
                    "model": None, "reason": info["reason"],
                    "error": f"{provider.name} فشل: {error}"}
        self._log(task, provider, info["model"], info["reason"], "ok")
        return {"ok": True, "text": str(result["text"]).strip(),
                "mode": result.get("mode", info["mode"]),
                "provider": provider.name,
                "model": result.get("model", info["model"]),
                "reason": info["reason"], "error": None}

    def embedder(self):
        """Callable text->vector|None if any provider can embed."""
        for provider in self.providers:
            if "embed" in getattr(provider, "capabilities", frozenset()) \
                    and hasattr(provider, "embed"):
                return provider.embed
        return None
