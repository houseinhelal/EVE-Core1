"""Model routing for EVE's central brain.

The providers themselves live in :mod:`eve.model_provider` (local
Ollama default, explicit-only disabled external placeholder, frank
offline). This module only *routes*: it selects a provider by task
capability + real availability, falls back honestly on failure, and
logs every decision (provider, model, reason, outcome) so the owner
can audit why a reply came from where it did.

Backward compatible: ``OllamaProvider``, ``OfflineProvider``,
``ProviderError``, ``model_fits`` and the sizing constants are
re-exported here exactly as before.
"""

from __future__ import annotations

import time

from eve.model_provider import (  # noqa: F401  (re-exported)
    EMBEDDING_MODELS,
    MAX_MODEL_BYTES,
    MAX_MODEL_PARAMS_B,
    PREFERRED_MODELS,
    ExternalProvider,
    OfflineProvider,
    OllamaProvider,
    ProviderError,
    build_default_providers,
    model_fits,
)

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


class ModelRouter:
    """Selects a provider by task capability + real availability,
    falls back on failure, and logs every decision."""

    def __init__(self, providers: list | None = None) -> None:
        self.providers = (list(providers) if providers is not None
                          else build_default_providers())
        self.routing_log: list[dict] = []

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _status(provider) -> dict:
        try:
            status = provider.available()
        except Exception as error:
            return {"available": False, "model": None,
                    "embedding_model": None,
                    "reason": f"{type(error).__name__}: {error}"}
        if isinstance(status, bool):
            return {"available": status, "model": getattr(
                provider, "model", None), "embedding_model": None,
                "reason": ""}
        return {"available": bool(status.get("available")),
                "model": status.get("model"),
                "embedding_model": status.get("embedding_model"),
                "reason": status.get("reason", "")}

    def _log(self, task: str, provider, model, reason: str,
             outcome: str, **extra) -> None:
        entry = {
            "ts": time.time(), "task": task,
            "provider": getattr(provider, "name", str(provider)),
            "model": model, "reason": reason, "outcome": outcome,
        }
        entry.update({k: v for k, v in extra.items() if v is not None})
        self.routing_log.append(entry)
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
            if status["available"] and capability == "embed" \
                    and getattr(provider, "mode", "") == "model" \
                    and not status["embedding_model"]:
                # Chat model present but no embedding model: do not
                # pretend this provider can embed.
                skipped.append(f"{provider.name}: مفيش نموذج تضمين متثبت")
                continue
            if status["available"]:
                model = (status["embedding_model"]
                         if capability == "embed" else status["model"])
                reason = (f"مهمة {task} محتاجة {capability}، "
                          f"{provider.name} متاح"
                          + (f" بنموذج {model}" if model else ""))
                self._log(task, provider, model, reason, "selected")
                return provider, {
                    "provider": provider.name,
                    "mode": getattr(provider, "mode", "offline"),
                    "model": model, "task": task, "reason": reason}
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
        device = None
        for provider in self.providers:
            status = self._status(provider)
            entry = {
                "provider": provider.name,
                "mode": getattr(provider, "mode", "offline"),
                "available": status["available"],
                "model": status["model"], "reason": status["reason"],
                "embedding_model": status["embedding_model"],
                "capabilities": sorted(
                    getattr(provider, "capabilities", [])),
            }
            providers.append(entry)
            if device is None and getattr(provider, "device", None):
                device = provider.device.to_dict()
        model = next((p for p in providers
                      if p["mode"] == "model" and p["available"]), None)
        if model:
            frank = f"نموذج محلي شغال: {model['model']}."
        else:
            why = next((p["reason"] for p in providers
                        if p["mode"] == "model" and p["reason"]), "")
            frank = why or ("شغالة بمخي المحلي من غير نموذج لغوي.")
        return {"mode": "model" if model else "offline",
                "model": model["model"] if model else None,
                "embedding_model": (model["embedding_model"]
                                    if model else None),
                "device": device, "frank": frank,
                "providers": providers}

    def health(self) -> dict:
        """Per-provider health (never raises) + overall frank status."""
        checks = []
        for provider in self.providers:
            try:
                check = (provider.health() if hasattr(provider, "health")
                         else self._status(provider))
            except Exception as error:
                check = {"provider": provider.name, "ok": False,
                         "available": False,
                         "reason": f"{type(error).__name__}: {error}"}
            checks.append(check)
        overall = self.status()
        return {"ok": overall["mode"] == "model",
                "mode": overall["mode"], "model": overall["model"],
                "frank": overall["frank"], "device": overall["device"],
                "providers": checks}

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
        self._log(task, provider, info["model"], info["reason"], "ok",
                  latency_ms=result.get("latency_ms"),
                  attempts=result.get("attempts"))
        return {"ok": True, "text": str(result["text"]).strip(),
                "mode": result.get("mode", info["mode"]),
                "provider": provider.name,
                "model": result.get("model", info["model"]),
                "reason": info["reason"], "error": None,
                "latency_ms": result.get("latency_ms"),
                "attempts": result.get("attempts")}

    # -- embeddings ---------------------------------------------------------
    def embedder(self):
        """Callable text->vector|None if any provider can embed."""
        for provider in self.providers:
            if getattr(provider, "mode", "") == "external":
                continue  # placeholder never embeds, opt-in or not
            if "embed" in getattr(provider, "capabilities", frozenset()) \
                    and hasattr(provider, "embed"):
                return provider.embed
        return None

    def embed(self, text: str) -> list[float] | None:
        """Embedding via the selected provider, or None (declared
        absence; callers fall back to lexical retrieval)."""
        provider, info = self._select("embed")
        embed = getattr(provider, "embed", None)
        if embed is None or getattr(provider, "mode", "") == "offline":
            self._log("embed", provider, None, info["reason"],
                      "unavailable")
            return None
        vector = embed(text)
        self._log("embed", provider, info["model"], info["reason"],
                  "ok" if vector else "unavailable")
        return vector
