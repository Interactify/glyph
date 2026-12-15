"""A survey on the person's rhythm: what the Scan / Audit / Walk / Design / Review buttons did, run at
night because the person said so in words ("check the site every night, the payment flow first").

The fire makes an unattended `survey` session whose task is built in code, carrying the person's
focus words; the run may not write code; and a rhythm can be set to it by talking.
"""
from __future__ import annotations

import pytest_asyncio

from glyph.agent.engine import REVIEW_BLOCKED, SURVEY_BLOCKED, _run_kind_blocked_tools
from glyph.agent.scheduler import WORK_RUNS, Scheduler
from glyph.business.survey import SURVEY_INSTRUCTION, survey_task
from glyph.knowledge.rhythm import parse_rhythm
from glyph.persistence.db import Database


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    try:
        yield d
    finally:
        await d.close()


class FakeEngine:
    def __init__(self):
        self.enqueued, self.unattended, self.order = [], [], []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.order.append("enqueue")
        self.enqueued.append((session_id, project_id, text))

    async def set_unattended(self, session_id, enabled):
        self.order.append("unattended")
        self.unattended.append((session_id, enabled))


WORDS = "check the site every night at 2"


def test_survey_runs_cannot_write_code():
    assert SURVEY_BLOCKED == REVIEW_BLOCKED - {"propose_improvements", "browser", "product_check"}
    blocked = _run_kind_blocked_tools({"kind": "survey"})
    assert frozenset(SURVEY_BLOCKED) <= blocked
    for writer in ("shell", "python", "delegate", "github", "task_write", "remember", "set_rhythm"):
        assert writer in blocked, writer
    for needed in ("product_check", "propose_improvements", "browser", "files", "code_search"):
        assert needed not in blocked, needed


def test_the_survey_task_carries_the_content_rule_and_what_it_serves():
    s = SURVEY_INSTRUCTION.lower()
    assert "testimonial" in s and "archetypes" in s
    assert "serves" in s and "business_picture" in s


def test_nobody_reads_a_survey_run_so_no_second_opinion():
    from glyph.agent.second_opinion import NEVER_KINDS
    assert "survey" in NEVER_KINDS


