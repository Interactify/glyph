"""30/11: the answer on the issue holds only the issue — the prompt alone did not hold that."""
from __future__ import annotations

from glyph.tools.report_investigation import (ReportArgs, ReportInvestigationTool, environment_talk)

ROUND_2_SUMMARY = ("Follow-up round: confirmed again that the Review view has no route. I attempted to "
                   "reproduce in the running app but could not get past the login screen (no credentials "
                   "available to me), so reproduction is by code reading. The repo's own checks pass.")
ROUND_2_QUESTION = ("I could not get past the login screen to click the Review link in the running app "
                    "myself — do you have a test login (email/password) for the local copy?")


def _args(summary=ROUND_2_SUMMARY, question=ROUND_2_QUESTION, claim="The view sets state only."):
    return ReportArgs(summary=summary, reproduced=False, question=question,
                      findings=[{"claim": claim, "evidence": [{"kind": "command", "quote": "x"}]}])


def test_the_real_round_2_answer_is_caught():
    assert environment_talk(ROUND_2_SUMMARY) and environment_talk(ROUND_2_QUESTION)


def test_an_issue_about_logins_or_reproduction_is_not_environment_talk():
    for text in ("Users cannot log in on Safari.", "I could not reproduce it on Chrome.",
                 "Does the login page break for a user with two companies?",
                 "The container list page is empty after a refresh."):
        assert environment_talk(text) == [], text


async def test_it_asks_twice_then_takes_the_sentences_out_itself():
    tool = ReportInvestigationTool()
    for _ in range(2):
        res = await tool.run(_args())
        assert res["ok"] is False and "available to me" in res["error"]
    res = await tool.run(_args())
    assert res["ok"] is True
    report = res["report"]
    assert "login screen" not in report["summary"] and "no route" in report["summary"]
    assert report["question"] == "" and len(report["findings"]) == 1


async def test_a_clean_report_is_accepted_at_once():
    res = await ReportInvestigationTool().run(_args(summary="The Review view has no route.",
                                                    question="Should the link open the item directly?"))
    assert res["ok"] is True and res["report"]["question"].startswith("Should")


async def test_a_fixed_report_must_name_its_files_inside_the_repository():
    from glyph.tools.report_fix import ReportFixArgs, ReportFixTool
    tool = ReportFixTool()
    res = await tool.run(ReportFixArgs(summary="s", outcome="fixed"))
    assert res["ok"] is False and "files" in res["error"]
    res = await tool.run(ReportFixArgs(summary="s", outcome="fixed", files=["../x", "/etc/passwd", "src/a.js"]))
    assert res["ok"] is False and "../x" in res["error"] and "/etc/passwd" in res["error"]
    res = await tool.run(ReportFixArgs(summary="s", outcome="fixed", files=["src/a.js"]))
    assert res["ok"] is True and res["report"]["files"] == ["src/a.js"]
    assert (await tool.run(ReportFixArgs(summary="s", outcome="no_change", reason="r")))["ok"] is True
