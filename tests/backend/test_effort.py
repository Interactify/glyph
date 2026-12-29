from glyph.agent.effort import LADDER, calibrate, effort_wire, normalize_effort, resolve_effort


def test_ladder_is_the_four_levels_the_person_picks_from():
    # The names say what the person wants; which wire value gives it is measured per model
    # (calibrate). `minimal` is no longer a level: on GLM-5.3 it is the template's max, on
    # qwen3.8 it sat between low and medium — a name whose place depends on the model.
    assert LADDER == ("off", "low", "medium", "high")
    for alias in ("minimal", "xhigh", "ultra", "max"):
        assert alias not in LADDER


def test_resolve_effort_first_non_empty_wins():
    assert resolve_effort("high", "low", "medium") == "high"      # task beats all
    assert resolve_effort("", "low", "medium") == "low"           # project beats role
    assert resolve_effort("", "", "medium") == "medium"


def test_resolve_effort_all_empty_means_send_nothing():
    assert resolve_effort() is None
    assert resolve_effort("", "", None, "") is None


def test_effort_wire_maps_off_to_none_and_passes_others_through_when_nothing_is_measured():
    assert effort_wire("off") == "none"
    assert effort_wire("high") == "high"
    assert effort_wire("medium") == "medium"


def test_effort_wire_sends_the_measured_wire_value_for_a_level():
    # GLM-5.3-Flash: the template reads low/high, anything else (or nothing) is its max.
    levels = {"low": "low", "medium": "high", "high": ""}
    assert effort_wire("low", levels) == "low"
    assert effort_wire("medium", levels) == "high"
    assert effort_wire("high", levels) is None, "'' = leave the field out: the server's own default"
    assert effort_wire("off", levels) == "none", "off is never remapped"


def test_effort_wire_of_nothing_is_nothing():
    assert effort_wire(None) is None
    assert effort_wire("") is None


def test_normalize_effort_keeps_known_levels_and_drops_junk():
    assert normalize_effort("high") == "high"
    assert normalize_effort("  HIGH  ") == "high"
    assert normalize_effort("") == ""
    assert normalize_effort(None) == ""
    assert normalize_effort("ultra") == ""      # an alias is not a level we offer
    assert normalize_effort("minimal") == "low"  # a stored row from the five-level ladder
    assert normalize_effort("banana") == ""


# ---- non-string input must degrade, never raise --------------------------------------------
# `PUT /api/sampling-profiles` validates only the profile NAMES and stores the body verbatim, so
# a hand-written or buggy client can persist {"reasoning_effort": 3}. normalize_effort is the
# only thing standing between that and an AttributeError on every subsequent model call — it must
# be total over any value that can arrive from JSON, not just strings.

def test_normalize_effort_does_not_raise_on_an_int():
    assert normalize_effort(3) == ""


def test_normalize_effort_does_not_raise_on_a_float():
    assert normalize_effort(3.5) == ""


def test_normalize_effort_does_not_raise_on_a_bool():
    assert normalize_effort(True) == ""
    assert normalize_effort(False) == ""


def test_normalize_effort_does_not_raise_on_a_list():
    assert normalize_effort([1, 2, 3]) == ""


def test_normalize_effort_does_not_raise_on_a_dict():
    assert normalize_effort({"reasoning_effort": "high"}) == ""


def test_normalize_effort_accepts_extended_and_advertised_levels():
    assert normalize_effort("xhigh") == "xhigh"
    assert normalize_effort("max") == "max"
    assert normalize_effort("minimal", allowed=["off", "minimal", "low", "max"]) == "minimal"


def test_llm_client_uses_advertised_reasoning_efforts_and_skips_calibration(monkeypatch):
    from glyph import model_servers
    from glyph.agent import effort_calibration
    from glyph.agent.llm import OllamaClient

    base = "http://slipstream-test:8080/v1"
    model_servers.remember_reasoning_efforts(base, "DeepSeek-V4.1-Flash-1214", ["off", "low", "medium", "high", "max"])
    calibrated = []
    monkeypatch.setattr(effort_calibration, "ensure", lambda client: calibrated.append(client.model))
    try:
        c = OllamaClient(base_url=base, model="DeepSeek-V4.1-Flash-1214", api_key="k")
        c.effort_override = "max"
        assert c._effort_kwargs() == {"reasoning_effort": "max"}
        c.effort_override = "off"
        assert c._effort_kwargs() == {
            "reasoning_effort": "none",
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        }
        assert calibrated == []
    finally:
        model_servers.remember_reasoning_efforts(base, "DeepSeek-V4.1-Flash-1214", [])


def test_snap_to_advertised_maps_missing_levels_cleanly_for_all_slipstream_models():
    from glyph import model_servers
    from glyph.agent.effort import snap_to_advertised
    from glyph.agent.llm import OllamaClient

    # GLM-5.3: off, low, high, max (no medium) → medium snaps to high
    glm = ["off", "low", "high", "max"]
    assert snap_to_advertised("off", glm) == "off"
    assert snap_to_advertised("low", glm) == "low"
    assert snap_to_advertised("medium", glm) == "high"
    assert snap_to_advertised("high", glm) == "high"
    assert snap_to_advertised("max", glm) == "max"

    # Qwen4-35B-A3B: off, low, high, xhigh (no medium) → medium snaps to high
    qwen4 = ["off", "low", "high", "xhigh"]
    assert snap_to_advertised("medium", qwen4) == "high"
    assert snap_to_advertised("max", qwen4) == "xhigh"

    # Qwen3.8: off, low, medium, xhigh (no high) → high snaps to xhigh
    qwen38 = ["off", "low", "medium", "xhigh"]
    assert snap_to_advertised("medium", qwen38) == "medium"
    assert snap_to_advertised("high", qwen38) == "xhigh"

    # Muse-Glimmer: low, medium, high, xhigh (no off!) → off snaps to lowest (low)
    muse = ["low", "medium", "high", "xhigh"]
    assert snap_to_advertised("off", muse) == "low"
    assert snap_to_advertised("medium", muse) == "medium"

    # End-to-end via OllamaClient._effort_kwargs()
    base = "http://slipstream-snap:8080/v1"
    model_servers.remember_reasoning_efforts(base, "GLM-5.3-Flash-2.5bpw", glm)
    model_servers.remember_reasoning_efforts(base, "Muse-Glimmer-1.5-30B", muse)
    try:
        c_glm = OllamaClient(base_url=base, model="GLM-5.3-Flash-2.5bpw", api_key="k")
        c_glm.effort_override = "medium"
        assert c_glm.effective_effort() == "high"
        assert c_glm._effort_kwargs() == {"reasoning_effort": "high"}

        c_muse = OllamaClient(base_url=base, model="Muse-Glimmer-1.5-30B", api_key="k")
        c_muse.effort_override = "off"
        assert c_muse.effective_effort() == "low"
        # Does NOT send unsupported reasoning_effort="none" or enable_thinking=False
        assert c_muse._effort_kwargs() == {"reasoning_effort": "low"}
    finally:
        model_servers.remember_reasoning_efforts(base, "GLM-5.3-Flash-2.5bpw", [])
        model_servers.remember_reasoning_efforts(base, "Muse-Glimmer-1.5-30B", [])


# ---- calibrate: measured thinking per wire value -> which wire value each level sends ----------
# Input: reasoning chars per sample, keyed by the wire value sent ("" = field left out, "off" =
# Glyph's off). Values that think about the same are one group; groups are ordered by how much.

# Measured 2026-10-15 on GLM-5.3-Flash (vengine, llm-server.local): low < high < everything else (max).
_GLM = {"off": [0, 0, 0], "low": [0, 120, 350], "minimal": [3000, 7000, 10000],
        "medium": [4500, 9000, 25000], "high": [500, 1100, 2300], "": [13000, 18000, 26000]}


def test_calibrate_orders_glm_by_what_it_measured_not_by_the_names():
    c = calibrate(_GLM)
    assert c["wire"] == {"low": "low", "medium": "high", "high": ""}
    assert c["same_as"] == {}
    assert c["off_thinks"] is False
    assert c["chars"]["low"] < c["chars"]["medium"] < c["chars"]["high"]


def test_calibrate_prefers_the_level_s_own_name_inside_its_group():
    # qwen3.8-like: the names ascend; minimal and medium think about the same.
    c = calibrate({"off": [0], "low": [1000, 1200], "minimal": [3000, 3400], "medium": [3500, 3900],
                   "high": [20000, 24000], "": [3600, 3700]})
    assert c["wire"] == {"low": "low", "medium": "medium", "high": "high"}


def test_calibrate_says_so_when_a_model_has_only_two_depths():
    c = calibrate({"off": [0], "low": [100, 150], "minimal": [9000], "medium": [9500],
                   "high": [8800], "": [9100]})
    assert c["wire"]["low"] == "low"
    assert c["wire"]["medium"] == c["wire"]["high"]
    assert c["same_as"] == {"medium": "high"}


def test_calibrate_with_one_depth_marks_every_level_the_same():
    # A server that ignores reasoning_effort: every value thinks alike.
    c = calibrate({"off": [0], "low": [5000], "minimal": [5200], "medium": [4900], "high": [5100],
                   "": [5000]})
    assert c["same_as"] == {"medium": "low", "high": "low"}


def test_calibrate_reports_an_off_that_still_thinks():
    c = calibrate({**_GLM, "off": [4500, 9000, 19000]})
    assert c["off_thinks"] is True
    assert c["chars"]["off"] == 9000


def test_calibrate_ignores_a_noisy_outlier_by_using_the_median():
    c = calibrate({**_GLM, "high": [500, 1100, 30000]})
    assert c["wire"] == {"low": "low", "medium": "high", "high": ""}


def test_calibrate_does_not_map_low_to_zero_thinking_server_default():
    # Measured 2026-12-06 on Qwen4-35B-A3B (oMLX): omitting reasoning_effort ("") disabled thinking
    # completely (0 chars), while "low" thought ~534 chars. `low` must never map to 0-thinking "".
    qwen4 = {
        "off": [0, 0, 0],
        "": [0, 0, 0],
        "low": [315, 16003, 534],
        "minimal": [1820, 1532, 1963],
        "medium": [8851, 11542, 16000],
        "high": [16002, 10033, 16004],
    }
    c = calibrate(qwen4)
    assert c["wire"]["low"] == "low"
    assert c["chars"]["low"] == 534
    assert c["wire"]["high"] == "high"
    assert c["chars"]["low"] < c["chars"]["medium"] < c["chars"]["high"]


def test_calibrate_still_handles_non_reasoning_model_where_all_values_are_zero():
    c = calibrate({"off": [0, 0], "": [0, 0], "low": [0, 0], "minimal": [0, 0],
                   "medium": [0, 0], "high": [0, 0]})
    assert c["same_as"] == {"medium": "low", "high": "low"}
    assert c["chars"]["low"] == 0
