"""Turn one exploration's recorded browser events into a journey a second run can replay.

The whole feature rests on one recovery: a recorded click is `element_index: 7`, and an index is
meaningless on replay because the list shifts with the page — but the read or navigate immediately
before it carries `elements: [{index, role, name}]`, and index 7 in THAT list is the visible name
`run_journey` matches on. Every test here is really a test of that recovery, or of what happens
when it cannot be made.

Event dicts are shaped like `tool_events` rows (`db.py:54`): `tool`, `args_json`, `result_json`,
`ok`, `seq`."""
import json

import pytest

from glyph.journeys.draft import journey_from_events, to_yaml
from glyph.journeys.model import load_journeys

BASE = "http://localhost:3000"


def ev(action, result=None, ok=True, tool="browser", **args):
    return {"tool": tool, "ok": 1 if ok else 0,
            "args_json": json.dumps({"action": action, **args}),
            "result_json": json.dumps(result if result is not None else {"ok": ok})}


def frame(url, *names, ok=True):
    """A read/navigate result carrying the indexed element list clicks resolve against."""
    return {"ok": ok, "url": url,
            "elements": [{"index": i, "role": "button", "name": n} for i, n in enumerate(names)]}


def nav(url, *names):
    return ev("navigate", frame(url, *names), url=url)


def read(url, *names):
    return ev("read", frame(url, *names))


# --- the recovery ---------------------------------------------------------------------

def test_a_click_becomes_the_elements_visible_name_not_its_index():
    j, problems = journey_from_events(
        [nav(f"{BASE}/kontakt", "Om os", "Send Besked"),
         ev("click", {"ok": True, "action_done": "click"}, element_index=1)],
        name="contact", base_url=BASE)
    assert problems == []
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/kontakt"), ("click", "Send Besked")]


def test_a_type_carries_the_recovered_name_and_the_text():
    j, problems = journey_from_events(
        [nav(f"{BASE}/kontakt", "Dit navn", "din@email.dk"),
         ev("type", {"ok": True, "action_done": "type"}, element_index=0, text="Test Person")],
        name="contact", base_url=BASE)
    assert problems == []
    assert (j.steps[1].action, j.steps[1].target, j.steps[1].text) == ("type", "Dit navn", "Test Person")


def test_the_frame_is_the_MOST_RECENT_one_not_the_first():
    """Kills "remember the first read": the explorer navigated twice, and index 0 means something
    different on each page."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"),
         nav(f"{BASE}/b", "Beta"),
         ev("click", {"ok": True}, element_index=0)],
        name="two-pages", base_url=BASE)
    assert problems == []
    assert j.steps[-1].target == "Beta"


def test_a_scroll_re_frames_the_indices():
    """`_scroll` ends in `result = await self._read()` (browser.py:424), which re-runs
    `_extract_elements` and rebuilds `self._handles`. So an index after a scroll resolves against
    the SCROLL's list. Kills a translator that only tracks read/navigate: it would answer 'Alpha'."""
    scrolled = frame(f"{BASE}/a", "Zulu")
    scrolled["action_done"] = "scroll"
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"),
         ev("scroll", scrolled, direction="down"),
         ev("click", {"ok": True}, element_index=0)],
        name="scrolled", base_url=BASE)
    assert problems == []
    assert [s.action for s in j.steps] == ["goto", "click"]     # the scroll itself is not a step
    assert j.steps[-1].target == "Zulu"


def test_a_screenshot_is_not_a_step_and_does_not_disturb_the_frame():
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha", "Beta"),
         ev("screenshot", {"ok": True, "path": "/tmp/x.png"}),
         ev("click", {"ok": True}, element_index=1)],
        name="shot", base_url=BASE)
    assert problems == []
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/a"), ("click", "Beta")]


# --- goto ------------------------------------------------------------------------------

def test_goto_is_made_relative_to_base_url():
    j, _ = journey_from_events([nav(f"{BASE}/services/service-aftaler", "x")],
                               name="s", base_url=BASE)
    assert j.steps[0].target == "/services/service-aftaler"


def test_the_root_is_a_slash_not_an_empty_target():
    j, _ = journey_from_events([nav(f"{BASE}/", "x")], name="s", base_url=BASE)
    assert j.steps[0].target == "/"


def test_a_host_that_merely_STARTS_with_the_base_url_is_not_relative():
    """`http://localhost:3000` is a raw-string prefix of `http://localhost:30001/x`. A naive
    `startswith` emits `1/x`, which `run_journey` then joins onto the base as
    `http://localhost:3000/1/x` — a URL on the WRONG host, replayed without a word."""
    j, problems = journey_from_events([nav("http://localhost:30001/admin", "x")],
                                      name="s", base_url=BASE)
    assert j.steps[0].target == "http://localhost:30001/admin"
    assert problems == []


def test_an_off_base_url_survives_the_round_trip_to_run_journey():
    """`run_journey` only leaves a target alone when it contains `://` (run.py:135)."""
    j, _ = journey_from_events([nav("https://other.test/x", "x")], name="s", base_url=BASE)
    assert "://" in j.steps[0].target


def test_a_failed_navigate_is_not_a_step():
    """The explorer is told to open a URL that does not exist (usertest.py step 4). Replayed, a 404
    makes `run_journey` return `unverifiable` and stop (run.py:138) — so a journey containing one
    can never be green, whatever the product does."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"),
         ev("navigate", {"ok": False, "url": f"{BASE}/nope", "status": 404},
            ok=False, url=f"{BASE}/nope")],
        name="s", base_url=BASE)
    assert [s.target for s in j.steps] == ["/a"]
    assert any("404" in p or "/nope" in p for p in problems)


def test_a_navigate_failure_stays_on_ONE_line():
    """Real, from session a1b646a4: a failed `goto` comes back carrying Playwright's own multi-line
    call log. A problems list is rendered one line per problem, so an unflattened message breaks the
    list open and three of them in a row make it something a person skips."""
    err = ('tool failed: Error: Page.goto: Download is starting\nCall log:\n  - navigating to '
           '"https://www.stern.nyu.edu/sites/default/files/2025-05/Glucksman_Lahanis.pdf", '
           'waiting until "domcontentloaded"\n')
    _, problems = journey_from_events(
        [ev("navigate", {"ok": False, "url": f"{BASE}/x", "error": err}, ok=False, url=f"{BASE}/x")],
        name="s", base_url=BASE)
    assert len(problems) == 1
    assert "\n" not in problems[0] and len(problems[0]) < 300
    assert "Download is starting" in problems[0]         # the reason itself is still there


def test_a_failed_navigate_INVALIDATES_the_frame():
    """It moved the browser without producing an element list: `_navigate` returns early on a >=400
    status (browser.py:387) before ever calling `_read`, so the tool's own `self._handles` still
    holds the previous page's now-detached handles. An index after it resolves against a page that
    is no longer on screen. Kills a translator that only clears the frame on success."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"),
         ev("navigate", {"ok": False, "url": f"{BASE}/nope", "status": 404},
            ok=False, url=f"{BASE}/nope"),
         ev("click", {"ok": True}, element_index=0)],
        name="s", base_url=BASE)
    assert [s.target for s in j.steps] == ["/a"]
    assert any("Alpha" in p for p in problems) is False
    assert any("no read" in p or "no element list" in p for p in problems)


# --- sign in ---------------------------------------------------------------------------

def test_sign_in_is_not_a_step_but_becomes_the_precondition():
    """`_observe_one_pass` draws the line: signing in happens identically in both runs, so it is
    the journey's precondition, not part of the flow. The format already has a place for it."""
    j, problems = journey_from_events(
        [ev("sign_in", {"ok": True, "signed_in_as": "dev-admin"}, account="dev-admin"),
         nav(f"{BASE}/clients", "Danske Spil A/S"),
         ev("click", {"ok": True}, element_index=0)],
        name="pick-a-client", base_url=BASE)
    assert problems == []
    assert [s.action for s in j.steps] == ["goto", "click"]
    assert j.account == "dev-admin"


def test_a_sign_in_does_not_disturb_the_frame():
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha", "Beta"),
         ev("sign_in", {"ok": True, "signed_in_as": "dev-admin"}, account="dev-admin"),
         ev("click", {"ok": True}, element_index=1)],
        name="s", base_url=BASE)
    assert problems == []
    assert j.steps[-1].target == "Beta"


# --- what cannot be recovered ----------------------------------------------------------

def test_a_click_with_no_preceding_read_is_a_problem_and_never_an_index():
    j, problems = journey_from_events([ev("click", {"ok": True}, element_index=7)],
                                      name="s", base_url=BASE)
    assert j.steps == []
    assert problems and "7" in problems[0]


def test_an_index_out_of_range_is_a_problem():
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"), ev("click", {"ok": True}, element_index=9)],
        name="s", base_url=BASE)
    assert [s.target for s in j.steps] == ["/a"]
    assert any("9" in p for p in problems)


def test_an_element_with_an_empty_name_is_a_problem_not_an_empty_target():
    """Real recording, session d9df949b: index 0 on every page of that site is `{'role': 'a',
    'name': ''}` — the logo link, whose whole content is an image. `run_journey` matches on the
    name, and `""` matches the first nameless element on whatever page it lands on."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "", "Beta"), ev("click", {"ok": True}, element_index=0)],
        name="s", base_url=BASE)
    assert all(s.target != "" for s in j.steps)
    assert any("no name" in p or "empty" in p for p in problems)


def test_a_name_shared_with_an_EARLIER_element_is_a_problem_not_a_wrong_click():
    """Real recording, session e6f96e08 on `quaternius.com/packs/ultimatemodularcharacters.html`:
    seventeen elements, two of them named `Download` — the `a` at index 10 in the page body and the
    `button` at index 15 in the download dialog. The explorer clicked 15.

    A name is only a handle if it identifies ONE element. `run_journey` resolves a step by taking
    the first element whose name matches (run.py:146-147), so `- click: "Download"` replays onto
    index 10 and the download never starts. The name is recoverable and still cannot be
    represented: that is a problem, exactly like a name that is not recoverable at all."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/pack", "CC0", "Download", "Support", "Join", "Download"),
         ev("click", {"ok": True}, element_index=4)],
        name="pack", base_url=BASE)
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/pack")]
    assert any("Download" in p and "1" in p for p in problems), problems


def test_the_FIRST_element_with_a_repeated_name_is_still_recoverable():
    """Deliberately allowed, and measured. If the recorded index is the first match, replay resolves
    to that same element and the step is safe — the duplicate further down never gets looked at.

    Refusing every repeated name instead would be strictly worse than useless here: over every real
    recording in the live database, 4 of the 36 recoverable-name actions sit on a page that repeats
    the name, and 2 of those 4 are the first match — provably safe steps. Refusing one TRUNCATES
    the whole flow after it, so the strict rule would throw away two journeys to prevent nothing."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Download", "Support", "Download"),
         ev("click", {"ok": True}, element_index=0)],
        name="s", base_url=BASE)
    assert problems == []
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/a"), ("click", "Download")]


def test_the_duplicate_check_uses_run_journeys_OWN_comparison():
    """`run_journey` compares `str(e["name"]).strip().lower()` against `step.target.strip().lower()`
    (run.py:150-151). The uniqueness test has to use that same comparison or it disagrees with the
    one thing it exists to predict: `  DOWNLOAD ` and `Download` are two different strings and one
    element as far as the replay is concerned, so the earlier one is what a `click: "Download"`
    would hit."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "  DOWNLOAD ", "Support", "Download"),
         ev("click", {"ok": True}, element_index=2)],
        name="s", base_url=BASE)
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/a")]
    assert any("Download" in p for p in problems), problems


def test_an_ambiguous_name_TRUNCATES_like_any_other_unrecoverable_step():
    """Same reasoning as an unrecoverable name, and it binds harder: a wrong click does not fail
    where it stands, it lands on a different page, and every step after it then aims at a page the
    replay never reached."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Download", "Support", "Download"),
         ev("click", {"ok": True}, element_index=2),          # the later duplicate — ambiguous
         nav(f"{BASE}/b", "Beta"),
         ev("type", {"ok": True}, element_index=0, text="hi")],
        name="s", base_url=BASE)
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/a")]
    assert any("2 further" in p for p in problems), problems


def test_an_unrecoverable_step_TRUNCATES_the_rest_of_the_flow():
    """A journey is a sequence: step N+1 is performed wherever step N left the browser. If the
    click cannot be replayed, the type after it is not one lost step — it is a step aimed at a page
    the replay never reached, and `run_journey` would look for that field on the previous page."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"),
         ev("click", {"ok": True}, element_index=9),           # out of range — unrecoverable
         nav(f"{BASE}/b", "Beta"),
         ev("type", {"ok": True}, element_index=0, text="hi")],
        name="s", base_url=BASE)
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/a")]
    assert any("2 further" in p for p in problems)


def test_a_failed_click_is_skipped_WITHOUT_truncating():
    """`_bad_index` re-extracts and returns the fresh `elements` (browser.py:558-570), so the tool's
    handles — and this translator's frame — are rebuilt by the very result that reports the
    failure. The page did not change, the explorer carried on, and so does the draft."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"),
         ev("click", {"ok": False, "error": "element_index 9 did not work",
                      "elements": [{"index": 0, "role": "button", "name": "Alpha"}]},
            ok=False, element_index=9),
         ev("click", {"ok": True}, element_index=0)],
        name="s", base_url=BASE)
    assert [(s.action, s.target) for s in j.steps] == [("goto", "/a"), ("click", "Alpha")]
    assert problems and all("further" not in p for p in problems)


def test_a_non_browser_tool_between_a_read_and_a_click_is_ignored():
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha", "Beta"),
         {"tool": "files", "ok": 1, "args_json": '{"path": "x"}', "result_json": '{"ok": true}'},
         ev("click", {"ok": True}, element_index=1)],
        name="s", base_url=BASE)
    assert problems == []
    assert j.steps[-1].target == "Beta"


def test_unparseable_json_does_not_take_the_whole_draft_down():
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "Alpha"),
         {"tool": "browser", "ok": 1, "args_json": "{not json", "result_json": "{}"}],
        name="s", base_url=BASE)
    assert [s.target for s in j.steps] == ["/a"]
    assert problems


# --- the YAML -------------------------------------------------------------------------

def _load_back(tmp_path, text):
    d = tmp_path / ".glyph" / "journeys"
    d.mkdir(parents=True, exist_ok=True)
    (d / "drafted.yaml").write_text(text, encoding="utf-8")
    return load_journeys(str(tmp_path))


def test_the_yaml_loads_back_as_the_same_journey(tmp_path):
    """The one assertion that cannot be satisfied by a plausible-looking dump: `load_journeys` has a
    CLOSED vocabulary at every level (model.py:102), so a key this writer gets wrong comes back as a
    problem rather than as a journey."""
    j, problems = journey_from_events(
        [ev("sign_in", {"ok": True}, account="dev-admin"),
         nav(f"{BASE}/kontakt", "Dit navn", "Send Besked"),
         ev("type", {"ok": True}, element_index=0, text="Test Person"),
         ev("click", {"ok": True}, element_index=1)],
        name="contact-form", base_url=BASE)
    assert problems == []
    loaded, load_problems = _load_back(tmp_path, to_yaml(j))
    assert load_problems == []
    assert len(loaded) == 1
    back = loaded[0]
    assert back.name == "contact-form" and back.account == "dev-admin"
    assert [(s.action, s.target, s.text) for s in back.steps] == \
           [("goto", "/kontakt", ""), ("type", "Dit navn", "Test Person"), ("click", "Send Besked", "")]


@pytest.mark.parametrize("nasty", [
    # Measured against pyyaml written UNQUOTED (`yaml.safe_load("- click: " + name)`), the ten
    # divide three ways, and all three are worth holding:
    #
    #   silently WRONG — no problem reported, a target that matches nothing:
    "yes",                                   # -> True    -> model.py's str() -> "True"
    "#hash",                                 # -> None    -> "None" (the rest is a comment)
    #   a PARSE error — bad, but `load_journeys` says so out loud:
    "no: really",
    "- dash",
    "*anchor",
    "line\nbreak",
    #   already SAFE unquoted — here in the other direction, to catch a quoting writer that mangles
    #   an ordinary name (a real one from session d9df949b leads):
    "Fortæl os om dit projekt...",
    'He said "go"',
    "  padded  ",
    "100",
])
def test_an_awkward_element_name_survives_the_yaml(tmp_path, nasty):
    """Every one of these is a name a real page can produce. `yes` and `#hash` are the sharpest,
    because they are the two that do not fail: a file that reports no problem, carrying a step that
    can never match. The last four are the control — they prove the quoting is not itself the
    corruption."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", nasty), ev("click", {"ok": True}, element_index=0)],
        name="awkward", base_url=BASE)
    assert problems == []
    drafted = j.steps[-1].target
    assert drafted == nasty.strip()                      # the ONLY change the draft is allowed
    loaded, load_problems = _load_back(tmp_path, to_yaml(j))
    assert load_problems == []
    assert loaded[0].steps[-1].target == drafted


def test_surrounding_whitespace_is_stripped_from_a_recovered_name(tmp_path):
    """The one transformation the draft makes, and it is safe for the reason `run_journey` makes it
    safe: it strips BOTH sides before comparing (run.py:147), so a stripped target still matches an
    element the live page reports padded. It is not cosmetic — a target that keeps `\\n      ` from a
    multi-line button reads as a broken file to the person reviewing the draft."""
    j, problems = journey_from_events(
        [nav(f"{BASE}/a", "\n  Send Besked  \n"), ev("click", {"ok": True}, element_index=0)],
        name="padded", base_url=BASE)
    assert problems == []
    assert j.steps[-1].target == "Send Besked"
    live = {"name": "\n  Send Besked  \n"}               # what the page reports on replay
    assert str(live["name"]).strip().lower() == j.steps[-1].target.strip().lower()


def test_a_journey_with_no_steps_still_writes_a_loadable_file(tmp_path):
    j, _ = journey_from_events([ev("screenshot", {"ok": True})], name="nothing", base_url=BASE)
    assert j.steps == []
    loaded, load_problems = _load_back(tmp_path, to_yaml(j))
    assert load_problems == [] and loaded[0].name == "nothing" and loaded[0].steps == []


def test_the_draft_is_never_written_to_disk_by_this_module(tmp_path):
    """A journey file lands in the user's checkout and is versioned with their code; that is a
    person's decision. `to_yaml` returns a string and takes no path, and the module imports nothing
    that could write one."""
    import inspect

    from glyph.journeys import draft
    src = inspect.getsource(draft)
    for forbidden in ("write_text(", "open(", "mkdir(", "Path("):
        assert forbidden not in src, f"draft.py must not touch the filesystem ({forbidden})"
