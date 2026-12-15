import pytest
from tests.backend.second_check_fakes import confirm_all_in  # the second check, explicit (phase 6 I1)
from glyph.improve.usertest import (extract_findings, findings_to_proposals,
                                    maybe_file_usertest_findings, FINDINGS_START, FINDINGS_END)


def test_extract_findings_parses_the_delimited_json():
    text = f"I tested it.\n{FINDINGS_START}\n[{{\"title\":\"Contact form 500s\",\"severity\":\"high\",\"route\":\"/contact\"}}]\n{FINDINGS_END}"
    f = extract_findings(text)
    assert f and f[0]["title"] == "Contact form 500s"


def test_extract_findings_none_while_testing_empty_when_clean():
    assert extract_findings("Clicking the CTA now…") is None      # still testing
    assert extract_findings(f"{FINDINGS_START}\n[]\n{FINDINGS_END}") == []   # tested, nothing wrong


def test_findings_to_proposals_are_health_flow():
    props = findings_to_proposals([
        {"title": "Signup submit does nothing", "detail": "the button is dead", "severity": "high", "route": "/signup"},
        {"title": "", "detail": "no title", "severity": "low"},        # dropped
    ])
    assert len(props) == 1
    p = props[0]
    assert p.category == "health" and p.source["audit_kind"] == "flow" and p.area == "/signup"
    assert p.source["severity"] == "high" and p.tier == "subjective"
    # a model walked the product and wrote this: an opinion, never labelled a measurement (I1)
    assert p.found_by == "model" and "model" in p.source["made_by"]


class FakeDB:
    def __init__(self, kind):
        self._s = {"id": "s1", "kind": kind, "project_id": "p1"}
    async def get_session(self, sid):
        return self._s


@pytest.mark.asyncio
async def test_maybe_file_ignores_non_usertest_sessions():
    t = [{"role": "assistant", "content": f"{FINDINGS_START}\n[{{\"title\":\"x\"}}]\n{FINDINGS_END}"}]
    assert await maybe_file_usertest_findings(FakeDB("normal"), "s1", t) == 0


@pytest.mark.asyncio
async def test_maybe_file_writes_health_proposals(tmp_path, monkeypatch):
    import glyph.improve.usertest as ut
    from glyph.knowledge.improve import ProposalStore
    monkeypatch.setattr("glyph.improve.dispatch.project_dir", lambda pid: str(tmp_path))
    t = [{"role": "assistant", "content": f"{FINDINGS_START}\n[{{\"title\":\"Checkout hangs\",\"route\":\"/checkout\",\"severity\":\"high\"}}]\n{FINDINGS_END}"}]
    n = await maybe_file_usertest_findings(FakeDB("usertest"), "s1", t, checker=confirm_all_in)
    assert n == 1
    saved = ProposalStore(str(tmp_path)).load()
    assert saved[0].category == "health" and saved[0].source["audit_kind"] == "flow"
    # idempotent: filing the same findings again adds nothing (dedup by id)
    assert await maybe_file_usertest_findings(FakeDB("usertest"), "s1", t, checker=confirm_all_in) == 0


# --- the harvest must survive anything the model says after its report ------------------
# A real user-test drove 23 browser calls, produced a valid findings block naming a 500 on the
# contact form, and filed NOTHING: the harvester looked at the last assistant message, found no
# block, and returned 0. `extract_findings` returns None for ANY message without the delimiters —
# an empty turn or a tool-calling turn included — so one trailing message loses the whole run.
# Same lesson `parse_verdict` already learned: read back to the report, don't judge on the last line.

import json

import pytest

from glyph.improve.usertest import FINDINGS_START, FINDINGS_END, maybe_file_usertest_findings


def _report(items):
    return f"Here is what I found.\n{FINDINGS_START}\n{json.dumps(items)}\n{FINDINGS_END}"


class _FakeDB:
    def __init__(self, kind="usertest"):
        self._kind = kind

    async def get_session(self, session_id):
        return {"id": session_id, "kind": self._kind, "project_id": "p1"}


@pytest.fixture
def store_at(tmp_path, monkeypatch):
    import glyph.improve.usertest as ut
    monkeypatch.setattr("glyph.improve.dispatch.project_dir", lambda pid: str(tmp_path))
    (tmp_path / "improve").mkdir(parents=True, exist_ok=True)
    return tmp_path


FINDING = [{"title": "Contact form returns 500", "detail": "the primary conversion path is broken",
            "severity": "high", "route": "/kontakt"}]


async def test_findings_survive_a_trailing_message_with_no_block(store_at):
    """The failure that lost a real run: an empty assistant turn after the report."""
    transcript = [
        {"role": "user", "content": "test the site"},
        {"role": "assistant", "content": _report(FINDING)},
        {"role": "assistant", "content": ""},          # a tool-calling / empty turn
    ]
    n = await maybe_file_usertest_findings(_FakeDB(), "s1", transcript, checker=confirm_all_in)
    assert n == 1


async def test_findings_are_found_when_they_are_the_last_message(store_at):
    transcript = [
        {"role": "user", "content": "test the site"},
        {"role": "assistant", "content": _report(FINDING)},
    ]
    assert await maybe_file_usertest_findings(_FakeDB(), "s1", transcript, checker=confirm_all_in) == 1


async def test_a_run_that_never_reported_files_nothing(store_at):
    """Still testing — no block anywhere — must stay 0, not invent findings."""
    transcript = [
        {"role": "user", "content": "test the site"},
        {"role": "assistant", "content": "Let me click through the nav first."},
        {"role": "assistant", "content": ""},
    ]
    assert await maybe_file_usertest_findings(_FakeDB(), "s1", transcript, checker=confirm_all_in) == 0


async def test_an_explicitly_clean_report_files_nothing_and_stops_looking(store_at):
    """`[]` means the tester found nothing wrong. That is an answer — it must not fall through
    to an earlier message and file stale findings from mid-run."""
    transcript = [
        {"role": "user", "content": "test the site"},
        {"role": "assistant", "content": _report(FINDING)},   # an earlier, superseded draft
        {"role": "assistant", "content": _report([])},        # the real conclusion: all clear
        {"role": "assistant", "content": ""},
    ]
    assert await maybe_file_usertest_findings(_FakeDB(), "s1", transcript, checker=confirm_all_in) == 0


async def test_a_non_usertest_session_is_ignored(store_at):
    transcript = [{"role": "assistant", "content": _report(FINDING)}]
    assert await maybe_file_usertest_findings(_FakeDB(kind="normal"), "s1", transcript) == 0


# --- coverage: a user test must DRIVE the site, not just look at it ---------------------
# The observed run navigated 14 times but clicked twice and typed three times across 12 pages.
# The instruction already said "actually DRIVE the site"; saying it harder is not a mechanism.
# This is the mechanism: count what the browser actually did and send the run back if it only looked.

from glyph.improve.usertest import browser_coverage, needs_coverage_nudge, COVERAGE_NUDGE


def _ev(action, url=None):
    args = {"action": action}
    if url:
        args["url"] = url
    return {"tool": "browser", "args_json": json.dumps(args)}


def test_browser_coverage_counts_pages_and_interactions():
    events = [
        _ev("navigate", "http://x/"), _ev("navigate", "http://x/a"), _ev("navigate", "http://x/a"),
        _ev("click"), _ev("type"), _ev("screenshot"),
        {"tool": "files", "args_json": json.dumps({"action": "read"})},
    ]
    cov = browser_coverage(events)
    assert cov["pages"] == 2          # distinct urls, not navigations
    assert cov["interactions"] == 2   # click + type; a screenshot is not driving


def test_the_real_run_that_only_looked_is_sent_back():
    """12 distinct pages, 2 clicks and 3 types — the run that prompted this."""
    events = ([_ev("navigate", f"http://x/{i}") for i in range(12)]
              + [_ev("click")] * 2 + [_ev("type")] * 3)
    assert needs_coverage_nudge(browser_coverage(events)) is True


def test_a_run_that_actually_drove_the_pages_is_accepted():
    events = ([_ev("navigate", f"http://x/{i}") for i in range(5)]
              + [_ev("click")] * 6 + [_ev("type")] * 3)
    assert needs_coverage_nudge(browser_coverage(events)) is False


def test_a_single_page_app_is_not_punished_for_having_one_url():
    """One page driven hard is a real test; the gate must not demand breadth that isn't there."""
    events = [_ev("navigate", "http://x/")] + [_ev("click")] * 4
    assert needs_coverage_nudge(browser_coverage(events)) is False


def test_a_run_that_never_opened_the_browser_is_not_nudged_about_coverage():
    """Nothing to say — this is some other failure, and a coverage nudge would be noise."""
    assert needs_coverage_nudge(browser_coverage([])) is False


def test_the_nudge_names_what_is_missing():
    assert "click" in COVERAGE_NUDGE.lower()
