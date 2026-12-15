"""run_models: the one place a run's models are decided (pure; no server is contacted)."""
from __future__ import annotations

import pytest

from glyph import config
from glyph.agent.run_models import RunModels, availability, run_models
from glyph.model_servers import ChatModel, ServerModels

SERVERS = [{"id": "router", "name": "chip", "base_url": "http://router/v1"},
           {"id": "mac", "name": "Mac", "base_url": "http://mac/v1"}]


def _settings(**over) -> dict:
    s = {"model": "glm", "base_url": "http://router/v1", "model_servers": SERVERS,
         "utility_model": "small", "execution_model": "exec", "decomposition_model": "decomp",
         "verification_model": "judge", "escalation_model": "esc", "model_routing": True,
         "categories": [{"name": "code", "model": "coder"}]}
    s.update(over)
    return s


@pytest.fixture(autouse=True)
def _no_env_execution(monkeypatch):
    monkeypatch.setattr(config, "EXECUTION_MODEL", "")


@pytest.mark.parametrize("routing,single,category,main,util", [
    (True, False, "code", "coder", "small"),     # the session's category picks the model
    (True, False, "", "glm", "small"),
    (False, False, "code", "glm", "small"),      # routing off: always the main model
    (True, True, "code", "glm", "glm"),          # single model: every role on the one model
    (False, True, "", "glm", "glm"),
])
def test_follow_settings_matches_todays_resolution(routing, single, category, main, util):
    rm = run_models({"category": category, "model": ""},
                    _settings(model_routing=routing, single_model=single))
    assert rm == RunModels(main=main, decomposition="decomp", execution="exec", escalation="esc",
                           verification="judge", utility=util, chosen=False)


def test_follow_settings_keeps_unset_roles_unset_and_reads_the_env_execution_model(monkeypatch):
    monkeypatch.setattr(config, "EXECUTION_MODEL", "from-env")
    rm = run_models({}, _settings(execution_model="", decomposition_model="",
                                  verification_model="", escalation_model=""))
    assert (rm.execution, rm.decomposition, rm.verification, rm.escalation) == (
        "from-env", "", "", "")


def test_an_injected_resolver_decides_main_and_utility():
    rm = run_models({}, _settings(), resolve=lambda s: ("m0", ""))
    assert (rm.main, rm.utility) == ("m0", "")


def test_a_chosen_model_replaces_main_and_decomposition_while_execution_follows_settings_or_main():
    # When Settings has an execution_model (and single_model is off), a session's worker_model=""
    # keeps Settings' execution_model so planner + worker pairs work out of the box (Option 1A).
    rm = run_models({"model": "mac::qwen", "category": "code"}, _settings())
    assert rm.chosen is True
    assert rm.worker_chosen is False
    assert (rm.main, rm.decomposition, rm.execution) == ("mac::qwen", "mac::qwen", "exec")
    assert rm.fallback_note == ""

    # When Settings has no execution_model, execution inherits the conversation's chosen model.
    rm_no_exec = run_models({"model": "mac::qwen"}, _settings(execution_model=""))
    assert (rm_no_exec.main, rm_no_exec.decomposition, rm_no_exec.execution) == ("mac::qwen",) * 3

    # Explicit worker_model="same" always matches the main model, even if Settings sets execution_model.
    rm_same = run_models({"model": "mac::qwen", "worker_model": "same"}, _settings())
    assert rm_same.execution == "mac::qwen"

    # Explicit worker_model="<server>::<model>" overrides execution independently (even under single_model).
    rm_worker = run_models(
        {"model": "router::glm", "worker_model": "router::qwen"},
        _settings(single_model=True),
    )
    assert rm_worker.chosen is True
    assert rm_worker.worker_chosen is True
    assert (rm_worker.main, rm_worker.execution) == ("router::glm", "router::qwen")


def test_a_missing_worker_model_falls_back_with_a_note():
    rm = run_models(
        {"model": "router::glm", "worker_model": "router::gone"},
        _settings(execution_model="exec"),
        available=lambda ref: "not listed" if ref == "router::gone" else "",
    )
    assert rm.chosen is True
    assert rm.worker_chosen is False
    assert rm.main == "router::glm"
    assert rm.execution == "exec"
    assert "gone is not available on chip" in rm.worker_fallback_note


def test_verification_second_opinion_escalation_and_utility_stay_on_settings():
    rm = run_models({"model": "mac::qwen"}, _settings())
    assert (rm.verification, rm.escalation, rm.utility) == ("judge", "esc", "small")
    # An unset verification role means "the main model" — the SETTINGS main, never the chosen one:
    # a check by a different model is the point of it.
    rm = run_models({"model": "mac::qwen"}, _settings(verification_model=""))
    assert rm.verification == "glm"


def test_single_model_mode_honours_a_session_choice():
    rm = run_models({"model": "router::qwen"}, _settings(single_model=True))
    assert rm.chosen and rm.main == rm.execution == rm.decomposition == "router::qwen"
    assert rm.utility == "glm"          # the roles that stay on Settings still collapse


@pytest.mark.parametrize("reason,said", [
    ("not listed", "Qwen3.8-Flash-Next is not available on chip"),
    ("unreachable", "could not reach chip"),
])
def test_a_missing_model_falls_back_with_a_note(reason, said):
    rm = run_models({"model": "router::Qwen3.8-Flash-Next"}, _settings(model="GLM-5.3-Flash"),
                    available=lambda ref: reason)
    assert rm.chosen is False
    assert rm.main == "GLM-5.3-Flash" and rm.execution == "exec" and rm.decomposition == "decomp"
    assert rm.fallback_note == f"{said} — this message ran on GLM-5.3-Flash (Settings)."


def test_availability_reads_the_listing():
    listing = [ServerModels("router", "chip", True, [ChatModel("glm", "router::glm", "ready", None, None)]),
               ServerModels("mac", "Mac", False, [])]
    ok = availability(listing)
    assert ok("router::glm") == ""
    assert ok("router::gone") == "not listed"
    assert ok("mac::qwen") == "unreachable"
    assert ok("nowhere::x") == "not listed"
    assert ok("glm") == ""                    # an unqualified id listed anywhere
    assert availability(None)("router::glm") == "unreachable"   # the listing itself timed out


def test_a_fallback_note_with_no_known_model_names_settings_alone():
    from glyph.agent.run_models import fallback_note
    assert fallback_note("router::q", "", _settings()) == (
        "q is not available on chip — this message ran on the Settings model.")


def test_a_chosen_model_carries_its_window_and_settings_carry_none():
    rm = run_models({"model": "mac::qwen"}, _settings(), window=850_000)
    assert rm.window == 850_000
    assert run_models({}, _settings(), window=850_000).window == 0     # follows Settings


def test_the_fallback_note_says_why_by_reason():
    rm = run_models({"model": "router::q"}, _settings(), available=lambda ref: "unreachable")
    assert rm.fallback_reason == "unreachable"
    assert rm.fallback_note == "could not reach chip — this message ran on glm (Settings)."
    rm = run_models({"model": "router::q"}, _settings(), available=lambda ref: "not listed")
    assert rm.fallback_reason == "not listed"
    assert rm.fallback_note == "q is not available on chip — this message ran on glm (Settings)."
