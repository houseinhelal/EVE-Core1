"""Adaptive model selection + capability assessment tests.

Pure policy/estimation: no real model, no Ollama, no network, no
download.  Figures asserted here are the modules' labelled estimates,
not measured performance.
"""

import pytest

from eve.adaptive_models import (
    DEFAULT_CATALOG,
    GIB,
    AdaptiveModelManager,
    DeviceResources,
    ModelSpec,
    TaskRequirement,
    estimate_runtime,
    normalize_quant,
    select_model,
)
from eve.capability_assessment import (
    DEFAULT_WORKLOADS,
    Workload,
    assess_all,
    assess_capability,
    assess_from_self_model,
    assess_with_self_assessment,
    register_with_self_model,
    to_self_assessment_evidence,
)


def device(ram_gib=8, cpu=4, vram_gib=0, **kw):
    return DeviceResources(
        ram_total_bytes=int(ram_gib * GIB) if ram_gib else None,
        cpu_count=cpu,
        vram_total_bytes=(int(vram_gib * GIB)
                          if vram_gib is not None else None),
        **kw)


def catalog_model(name):
    return next(m for m in DEFAULT_CATALOG if m.name == name)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


# ---------------------------------------------------------------- catalog

def test_catalog_entries_carry_ram_vram_context_quant_requirements():
    for model in DEFAULT_CATALOG:
        data = model.to_dict()
        assert data["quant"] in ("q4", "f16")
        assert data["context_tokens"] > 0
        assert data["estimated_weights_bytes"] > 0
        assert data["estimate"] is True
    assert catalog_model("qwen2.5:3b").kind == "chat"
    assert catalog_model("nomic-embed-text").kind == "embed"


def test_quant_parsing_and_unknown_quant_refused():
    assert normalize_quant("Q4_K_M") == "q4"
    assert normalize_quant("q8_0") == "q8"
    with pytest.raises(ValueError):
        normalize_quant("q99")
    with pytest.raises(ValueError):
        ModelSpec("x", 3.0, quant="mystery")


def test_higher_quant_and_longer_context_cost_more_memory():
    q4 = ModelSpec("m-q4", 3.0, "q4")
    q8 = ModelSpec("m-q8", 3.0, "q8")
    dev = device(32)
    assert estimate_runtime(q8, dev).total_bytes > \
        estimate_runtime(q4, dev).total_bytes
    short = estimate_runtime(q4, dev, context_tokens=1024)
    long = estimate_runtime(q4, dev, context_tokens=16384)
    assert long.kv_cache_bytes > short.kv_cache_bytes
    assert long.total_bytes > short.total_bytes
    assert short.estimate is True


def test_known_file_size_wins_over_param_estimate():
    model = ModelSpec("known", 3.0, "q4", file_size_bytes=123_000_000)
    assert model.weights_bytes == 123_000_000


# --------------------------------------------------------------- selection

def test_8gb_selects_3b_class_not_7b():
    selection = select_model(device(8), "chat")
    assert selection.ok
    assert selection.chosen.params_b <= 4.0
    assert selection.estimate.placement == "cpu"
    rejected = {r["name"] for r in selection.rejected}
    assert "qwen2.5:7b" in rejected


def test_oversized_refused_even_when_forced_or_only_option():
    forced = select_model(device(8), "chat", forced_name="qwen2.5:7b")
    assert not forced.ok and forced.chosen is None
    assert "refused" in " ".join(forced.reasons)
    only = select_model(device(8), "chat",
                        catalog=[catalog_model("llama3.1:8b")])
    assert not only.ok
    unknown_forced = select_model(device(8), "chat",
                                  forced_name="nope:99b")
    assert not unknown_forced.ok


def test_unknown_ram_refuses_instead_of_guessing():
    selection = select_model(device(ram_gib=None), "chat")
    assert not selection.ok
    assert any("RAM unknown" in r["reason"] for r in selection.rejected)


def test_bigger_device_selects_bigger_model():
    assert select_model(device(16), "chat").chosen.params_b >= 7
    assert select_model(device(32), "chat").chosen.params_b >= 14
    small = select_model(device(4), "chat")
    assert small.ok and small.chosen.params_b <= 2


def test_task_kind_and_context_gate_selection():
    embed = select_model(device(8), "embed")
    assert embed.ok and embed.chosen.kind == "embed"
    # Context beyond every chat model's maximum: refuse, don't shrink.
    huge = select_model(device(64, cpu=16), "chat",
                        context_tokens=1_000_000)
    assert not huge.ok
    code = select_model(device(8), TaskRequirement("code", "chat", 4096))
    assert code.ok and "code" in code.chosen.tasks


def test_installed_names_restrict_without_implying_download():
    selection = select_model(device(8), "chat",
                             installed_names=["llama3.2:1b"])
    assert selection.chosen.name == "llama3.2:1b"
    none_installed = select_model(device(8), "chat", installed_names=[])
    assert not none_installed.ok
    assert any("not installed" in r["reason"]
               for r in none_installed.rejected)


def test_prefer_speed_and_quality():
    fast = select_model(device(32), "chat", prefer="speed")
    quality = select_model(device(32), "chat", prefer="quality")
    assert fast.chosen.params_b < quality.chosen.params_b
    with pytest.raises(ValueError):
        select_model(device(8), "chat", prefer="magic")


def test_fits_device_but_not_now_when_free_ram_low():
    dev = device(8, ram_available_bytes=1 * GIB)
    estimate = estimate_runtime(catalog_model("qwen2.5:3b"), dev)
    assert estimate.fits and not estimate.fits_now
    assert not select_model(dev, "chat",
                            forced_name="qwen2.5:3b").ok


# --------------------------------------------------------------- placement

def test_gpu_placement_only_when_vram_actually_fits():
    model = catalog_model("qwen2.5:7b")
    gpu = estimate_runtime(model, device(16, vram_gib=12))
    assert gpu.fits and gpu.placement == "gpu" and gpu.gpu_fraction == 1.0
    partial = estimate_runtime(model, device(16, vram_gib=3))
    assert partial.placement == "partial_gpu"
    assert 0 < partial.gpu_fraction < 1
    cpu = estimate_runtime(model, device(16, vram_gib=0))
    assert cpu.placement == "cpu"
    assert any("no usable GPU" in r for r in cpu.reasons)


def test_unknown_vram_never_claims_gpu():
    estimate = estimate_runtime(catalog_model("qwen2.5:3b"),
                                device(8, vram_gib=None))
    assert estimate.placement == "cpu"
    assert any("VRAM unknown" in r for r in estimate.reasons)
    gpu_task = TaskRequirement("chat", "chat", 4096, requires_gpu=True)
    refused = estimate_runtime(catalog_model("qwen2.5:3b"),
                               device(8, vram_gib=None), gpu_task)
    assert not refused.fits and refused.placement == "none"


def test_device_from_self_model_style_dict_and_profile():
    from_dict = DeviceResources.from_any(
        {"ram_total_bytes": 8 * GIB, "cpu_count": 4,
         "ram_total_gb": 8.0, "disk_free_bytes": 10 * GIB})
    assert from_dict.ram_total_bytes == 8 * GIB
    assert from_dict.vram_total_bytes is None  # unknown stays unknown

    class Profile:  # model_provider.DeviceProfile shape
        total_ram_bytes = 16 * GIB
        available_ram_bytes = 9 * GIB
        cpu_count = 8

    from_profile = DeviceResources.from_any(Profile())
    assert from_profile.ram_total_bytes == 16 * GIB
    assert from_profile.ram_available_bytes == 9 * GIB


# ------------------------------------------------------- manager lifecycle

def test_unload_unused_policy_and_never_during_task():
    clock = FakeClock()
    manager = AdaptiveModelManager(device(8), idle_unload_seconds=300,
                                   clock=clock)
    manager.select_for_task("chat")
    assert manager.current is not None
    clock.advance(299)
    assert manager.unload_unused()["action"] == "keep"
    clock.advance(2)
    result = manager.unload_unused()
    assert result["action"] == "unload" and manager.current is None

    manager.select_for_task("chat")
    manager.begin_task("job-1")
    clock.advance(10_000)
    assert manager.unload_unused()["action"] == "keep"
    assert manager.unload()["action"] == "keep"
    manager.end_task("job-1")
    clock.advance(301)
    assert manager.unload_unused()["action"] == "unload"


def test_running_task_keeps_current_model():
    clock = FakeClock()
    manager = AdaptiveModelManager(device(8), clock=clock)
    first = manager.select_for_task("chat")
    manager.begin_task("job-1")
    # Even a forced different model must not swap mid-task.
    during = manager.select_for_task("chat", forced_name="llama3.2:1b")
    assert during.kept_current and during.deferred
    assert during.chosen.name == first.chosen.name
    assert manager.has_pending_reevaluation
    manager.end_task("job-1")
    assert not manager.has_pending_reevaluation


def test_upgrade_reevaluated_when_idle_deferred_when_running():
    clock = FakeClock()
    manager = AdaptiveModelManager(device(8), clock=clock)
    manager.select_for_task("chat")
    assert manager.current.params_b <= 4

    manager.begin_task("job-1")
    deferred = manager.reevaluate_on_upgrade(device(32, cpu=8))
    assert deferred["action"] == "deferred" and deferred["deferred"]
    assert manager.current.params_b <= 4  # kept during the task
    applied = manager.end_task("job-1")
    assert applied["action"] == "selected"
    assert manager.current.params_b >= 14  # upgrade now applies

    # Idle downgrade to a tiny device: oversized model not kept.
    down = manager.reevaluate_on_device_change(device(2, cpu=2))
    assert manager.current is None or manager.current.params_b <= 1.6
    assert down["after"] is None or down["changed"]


def test_manager_status_is_json_shaped_and_honest():
    manager = AdaptiveModelManager(device(8, vram_gib=None))
    manager.select_for_task("chat")
    status = manager.status()
    assert status["current_model"]
    assert status["estimate"]["estimate"] is True
    assert status["device"]["vram_total_bytes"] is None


# ---------------------------------------------------- capability assessment

def verdicts_by_name(dev, **kw):
    return {v.name: v for v in assess_all(dev, **kw)}


def test_8gb_capability_verdicts():
    verdicts = verdicts_by_name(device(8))
    assert verdicts["offline_brain"].verdict == "fast"
    assert verdicts["local_llm_3b_chat"].verdict == "can"
    assert verdicts["local_llm_3b_chat"].can_do
    seven = verdicts["local_llm_7b_chat"]
    assert seven.verdict == "cannot" and not seven.can_do
    assert seven.blocker_kind == "ram" and "RAM short" in seven.blocker
    assert seven.after_upgrade["ram_tier_gib"] == 16
    assert verdicts["long_context_32k"].verdict == "costly"
    gpu = verdicts["gpu_llm_7b"]
    assert gpu.verdict == "cannot" and gpu.blocker_kind == "gpu"


def test_after_upgrade_device_verdict():
    verdict = assess_capability(
        device(8),
        next(w for w in DEFAULT_WORKLOADS
             if w.name == "local_llm_7b_chat"),
        upgrade_device=device(32, cpu=8))
    assert verdict.verdict == "cannot"
    assert verdict.after_upgrade["verdict_after"] in ("can", "costly",
                                                      "fast")
    assert verdict.after_upgrade["blocker_after"] is None


def test_unknown_resources_are_blocker_not_a_guess():
    verdict = assess_capability(
        DeviceResources(),  # everything unknown
        Workload("needs_ram", min_ram_bytes=2 * GIB))
    assert verdict.verdict == "cannot"
    assert verdict.blocker_kind == "unknown"
    gpu_unknown = verdicts_by_name(device(8, vram_gib=None))["gpu_llm_7b"]
    assert gpu_unknown.verdict == "cannot"
    assert gpu_unknown.blocker_kind == "unknown"


def test_context_blocker_is_not_fixed_by_ram():
    workload = Workload("too_long", model=catalog_model("gemma2:2b"),
                        context_tokens=999_999)
    verdict = assess_capability(device(64, cpu=16), workload)
    assert verdict.verdict == "cannot"
    assert verdict.blocker_kind == "context"
    assert "larger context" in verdict.after_upgrade["needed"]


def test_proof_required_until_tested_with_evidence():
    workload = next(w for w in DEFAULT_WORKLOADS
                    if w.name == "local_llm_3b_chat")
    predicted = assess_capability(device(8), workload)
    assert predicted.can_do and not predicted.proven
    assert predicted.proof_required
    assert predicted.claim_level == "predicted_not_proven"

    flag_only = assess_capability(
        device(8), workload.with_proof(True, ""))
    assert not flag_only.proven and flag_only.proof_required

    proven = assess_capability(
        device(8), workload.with_proof(
            True, "ran qwen2.5:3b chat on this device, 2027-01-02"))
    assert proven.proven and not proven.proof_required
    assert proven.claim_level == "proven_by_test"


def test_cpu_shortfall_is_costly_not_impossible():
    verdict = assess_capability(
        device(32, cpu=2),
        Workload("cpu_hungry", min_ram_bytes=2 * GIB, min_cpu_count=8))
    assert verdict.verdict == "costly" and verdict.can_do
    assert any("CPU cores" in r for r in verdict.reasons)


# ------------------------------------------------- self-model integration

def test_register_with_self_model_predicted_is_limited_not_available():
    from eve.self_model import SelfModel

    self_model = SelfModel(resources={
        "cpu_count": 4, "ram_total_bytes": 8 * GIB, "ram_total_gb": 8.0,
        "python_version": "3.12"})
    verdicts = assess_from_self_model(self_model)
    report = register_with_self_model(self_model, verdicts)
    assert report["ok"] and "local_llm_3b_chat" in report["registered"]
    # Predicted to fit, but untested: limited, never available.
    assert self_model.capability("local_llm_3b_chat").status == "limited"
    assert self_model.capability("local_llm_7b_chat").status == \
        "unavailable"
    can, why = self_model.can_do("local_llm_3b_chat")
    assert can and "proof required" in why

    proven = assess_all(
        device(8), proof={"local_llm_3b_chat":
                          (True, "tested on device, chat replied")})
    register_with_self_model(self_model, proven)
    assert self_model.capability("local_llm_3b_chat").status == \
        "available"


def test_register_with_non_self_model_reports_instead_of_breaking():
    verdicts = assess_all(device(8))
    report = register_with_self_model(object(), verdicts)
    assert report["ok"] is False and report["registered"] == []


def test_self_assessment_evidence_only_from_proven():
    verdicts, assessment = assess_with_self_assessment(device(8))
    assert to_self_assessment_evidence(verdicts) == {}
    assert assessment is not None
    assert assessment.overall is None  # nothing proven -> no score
    assert "local_llm_3b_chat" in assessment.unknown

    verdicts, assessment = assess_with_self_assessment(
        device(8),
        proof={"offline_brain": (True, "offline chat test passed"),
               "local_llm_7b_chat": (True, "attempted; OOM/refused")})
    evidence = to_self_assessment_evidence(verdicts)
    assert evidence == {"offline_brain": 1.0, "local_llm_7b_chat": 0.0}
    assert assessment.overall == pytest.approx(0.5)
    assert assessment.weaknesses[0]["category"] == "local_llm_7b_chat"
