"""Code checks every piece of a report's evidence before anything reaches GitHub, and writes the
comment only from what survives (memory reviews-must-cite: a four-repo review's findings were invented
and nothing checked a citation)."""
from __future__ import annotations

import json
import subprocess

import pytest

from glyph.github.desk_report import check_report, parse_marker, render_claim, render_comment


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def clone(tmp_path):
    root = tmp_path / "copy"
    root.mkdir()
    git(root, "init", "-b", "beta")
    git(root, "config", "user.email", "t@t"); git(root, "config", "user.name", "t")
    (root / "src").mkdir()
    (root / "src" / "save.js").write_text("line1\nline2\nthrow new TypeError('x')\nline4\n")
    git(root, "add", "."); git(root, "commit", "-m", "x")
    return str(root), git(root, "rev-parse", "HEAD")


def ev(tool, result, session="s1", args=None):
    return {"session_id": session, "tool": tool, "args_json": json.dumps(args or {}),
            "result_json": json.dumps(result)}


def report(*findings, question="", reproduced=True):
    return {"summary": "Saving crashes.", "reproduced": reproduced, "findings": list(findings),
            "question": question}


def finding(*evidence, claim="Saving throws a TypeError"):
    return {"claim": claim, "evidence": list(evidence)}


def test_a_permalink_to_real_lines_is_kept_with_a_range_url(clone):
    root, sha = clone
    c = check_report(report(finding({"kind": "permalink", "path": "src/save.js", "start": 3, "end": 3})),
                     events=[], clone=root, sha=sha, slug="o__r")
    assert len(c.kept) == 1
    assert c.kept[0].evidence[0]["url"] == f"https://github.com/o/r/blob/{sha}/src/save.js#L3-L3"


def test_a_permalink_past_the_end_is_dropped(clone):
    root, sha = clone
    c = check_report(report(finding({"kind": "permalink", "path": "src/save.js", "start": 3, "end": 9})),
                     events=[], clone=root, sha=sha, slug="o__r")
    assert c.kept == [] and c.dropped == 1


def test_a_permalink_to_a_missing_file_is_dropped(clone):
    root, sha = clone
    c = check_report(report(finding({"kind": "permalink", "path": "src/nope.js", "start": 1, "end": 1})),
                     events=[], clone=root, sha=sha, slug="o__r")
    assert c.kept == []


def test_a_command_quote_must_be_in_this_runs_output(clone):
    root, sha = clone
    events = [ev("repo_check", {"ok": True, "name": "npm test", "output": "FAIL  TypeError:   x  at save"})]
    r = report(finding({"kind": "command", "quote": "TypeError: x"}))
    assert len(check_report(r, events=events, clone=root, sha=sha, slug="o__r").kept) == 1
    other = [ev("shell", {"output": "TypeError: x"})]          # not a repo_check result
    assert check_report(r, events=other, clone=root, sha=sha, slug="o__r").kept == []


def test_browser_text_must_be_what_the_browser_read(clone):
    root, sha = clone
    events = [ev("browser", {"ok": True, "text": "Something went wrong. Please retry."})]
    r = report(finding({"kind": "browser_text", "quote": "Something went wrong"}))
    assert len(check_report(r, events=events, clone=root, sha=sha, slug="o__r").kept) == 1


def test_a_screenshot_alone_does_not_keep_a_finding(clone, tmp_path):
    root, sha = clone
    shot = tmp_path / "glyph-shot-1.png"
    shot.write_bytes(b"PNG")
    events = [ev("browser", {"ok": True, "path": str(shot)}, args={"action": "screenshot"})]
    c = check_report(report(finding({"kind": "screenshot", "file": str(shot)})),
                     events=events, clone=root, sha=sha, slug="o__r")
    assert c.kept == [] and c.screenshots == [str(shot)]
    assert c.kept_screenshots() == []            # nothing to upload: it illustrates no finding


def test_a_screenshot_not_taken_by_this_run_is_ignored(clone, tmp_path):
    root, sha = clone
    shot = tmp_path / "planted.png"
    shot.write_bytes(b"PNG")
    events = [ev("repo_check", {"ok": True, "output": "TypeError: x"})]
    c = check_report(report(finding({"kind": "command", "quote": "TypeError: x"},
                                    {"kind": "screenshot", "file": str(shot)})),
                     events=events, clone=root, sha=sha, slug="o__r")
    assert len(c.kept) == 1 and c.screenshots == []


def test_everything_dropped_says_so_and_asks(clone):
    root, sha = clone
    c = check_report(report(finding({"kind": "command", "quote": "never printed"}),
                            question="Which browser were you using?"),
                     events=[], clone=root, sha=sha, slug="o__r")
    body = render_comment(c, instance="abc", round=1, image_urls={})
    assert "Nothing about this could be confirmed with evidence yet." in body
    assert "left out" not in body                       # what Glyph dropped is its business (30/11)
    assert "Which browser were you using?" in body
    assert "Findings" not in body


def test_the_comment_carries_the_marker_findings_and_images(clone, tmp_path):
    root, sha = clone
    shot = tmp_path / "s.png"
    shot.write_bytes(b"PNG")
    events = [ev("repo_check", {"output": "TypeError: x"}),
              ev("browser", {"path": str(shot)}, args={"action": "screenshot"})]
    c = check_report(report(finding({"kind": "command", "quote": "TypeError: x"},
                                    {"kind": "screenshot", "file": str(shot)})),
                     events=events, clone=root, sha=sha, slug="o__r")
    body = render_comment(c, instance="abc", round=2,
                          image_urls={str(shot): "https://github.com/o/r/blob/glyph/evidence/a.png?raw=true"})
    marker = parse_marker(body)
    assert {k: marker[k] for k in ("instance", "round", "state", "claimed")} == \
        {"instance": "abc", "round": 2, "state": "answered", "claimed": None}
    assert "Saving throws a TypeError" in body and "TypeError: x" in body
    assert "![" in body and "?raw=true" in body
    assert c.kept_screenshots() == [str(shot)]


def test_a_question_without_findings_is_a_question_state(clone):
    root, sha = clone
    c = check_report(report(question="Does it happen on mobile?", reproduced=False),
                     events=[], clone=root, sha=sha, slug="o__r")
    assert parse_marker(render_comment(c, instance="a", round=1, image_urls={}))["state"] == "question"


def test_a_stop_reason_is_a_stopped_state():
    from glyph.github.desk_report import Checked
    c = Checked(kept=[], dropped=0, screenshots=[], question="", reproduced=False, summary="")
    body = render_comment(c, instance="a", round=1, image_urls={},
                          stopped="the investigation ended without a report")
    assert parse_marker(body)["state"] == "stopped"
    assert "without a report" not in body and "No answer yet" in body   # why goes to the tab


def test_marker_round_trips():
    m = parse_marker(render_claim(instance="abc", round=3, claimed_at=1700000000.0))
    assert {k: m[k] for k in ("instance", "round", "state", "claimed")} == \
        {"instance": "abc", "round": 3, "state": "investigating", "claimed": 1700000000.0}
    assert m["fix"] == 0 and m["doing"] == ""
    assert "Looking into this." in render_claim(instance="abc", round=3, claimed_at=1.0)
    assert parse_marker("an ordinary comment") is None


def test_a_tiny_quote_is_not_evidence(clone):
    """Quoting `FAIL` or `ok` proves nothing about a claim; a quote must say something."""
    root, sha = clone
    events = [ev("repo_check", {"output": "FAIL ok 1"})]
    c = check_report(report(finding({"kind": "command", "quote": "FAIL"})), events=events, clone=root,
                     sha=sha, slug="o__r")
    assert c.kept == []


# ---- the Tester's verdict (step 3) -----------------------------------------------------------------
from glyph.github.desk_report import tester_verdict as verdict_of  # noqa: E402


def _verdict(passed, quote, clone):
    root, sha = clone
    events = [ev("repo_check", {"ok": True, "output": "PASS saving works again after the fix"})]
    rep = {"passed": passed, "summary": "s",
           "findings": [finding({"kind": "command", "quote": quote}, claim="Saving works")]}
    return verdict_of(rep, events=events, clone=root, sha=sha, slug="o__r")[0]


def test_verdict_pass_needs_evidence(clone):
    assert _verdict(True, "saving works again after the fix", clone) == "pass"
    assert _verdict(True, "this text was never in any result", clone) == "inconclusive"
    assert _verdict(False, "saving works again after the fix", clone) == "fail"
    assert _verdict(False, "this text was never in any result", clone) == "inconclusive"


def test_verdict_pass_with_no_findings_is_inconclusive(clone):
    root, sha = clone
    got, _ = verdict_of({"passed": True, "summary": "s", "findings": []}, events=[], clone=root, sha=sha,
                            slug="o__r")
    assert got == "inconclusive"


def test_tester_verdict_accepts_non_denied_shell_output_and_rejects_denied(clone):
    root, sha = clone
    rep = {"passed": True, "summary": "s",
           "findings": [finding({"kind": "command", "quote": "41 tests passed in queue suite"},
                                claim="Queue suite passes")]}
    ok_events = [ev("shell", {"ok": True, "stdout": "41 tests passed in queue suite", "stderr": ""})]
    assert verdict_of(rep, events=ok_events, clone=root, sha=sha, slug="o__r")[0] == "pass"
    denied_events = [ev("shell", {"ok": False, "denied": True, "stdout": "",
                                  "stderr": "41 tests passed in queue suite"})]
    assert verdict_of(rep, events=denied_events, clone=root, sha=sha, slug="o__r")[0] == "inconclusive"


def _tested(clone, passed, *kinds):
    quote = {"kind": "command", "quote": "PASS it works"}
    report = {"passed": passed, "summary": "s", "findings": [
        {"claim": f"c{i}", "kind": k, "evidence": [quote if k != "unproven regression" else {"kind": "command", "quote": "never seen"}]}
        for i, k in enumerate(kinds)]}
    for f in report["findings"]:
        f["kind"] = f["kind"].replace("unproven ", "")
    root, sha = clone
    events = [ev("repo_check", {"ok": True, "output": "PASS it works"})]
    return verdict_of(report, events=events, clone=root, sha=sha, slug="o__r")


@pytest.mark.parametrize("passed,kinds,verdict", [
    (False, ["works", "note"], "pass"),                       # only things noticed beside the issue
    (False, ["works", "problem_remains", "note"], "fail"),
    (False, ["regression"], "fail"),
    (True, ["works", "regression"], "fail"),                  # the findings decide, not the flag
    (True, ["works"], "pass"),
    (False, ["works", "unproven regression"], "inconclusive"),  # claimed, not shown
    (False, [""], "fail"),                                    # says nothing about it: as before
])
def test_only_a_remaining_problem_or_a_regression_fails_a_fix(clone, passed, kinds, verdict):
    got, checked = _tested(clone, passed, *kinds)
    assert got == verdict
    if verdict == "fail" and any(kinds):                      # the Worker is sent only what it must fix
        assert {k.claim for k in checked.kept} == {f"c{i}" for i, k in enumerate(kinds) if k in ("problem_remains", "regression")}
