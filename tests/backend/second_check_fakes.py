"""Explicit fakes for the second check (phase 6, Task 1).

A model's finding reaches the list only after a second model has checked it, and with no check
wired the write path fails closed. Tests that are about something else — validation, the cap,
rejections, a refill's scoping — say so explicitly by wiring a check that confirms everything."""
from glyph.agent.second_opinion import CheckResult, Verdict

LABEL = "same model, fresh context"


async def confirm_all(proposals) -> CheckResult:
    """A `propose_improvements.checker` that confirms every finding."""
    return CheckResult({p.id: Verdict("confirmed", "", "confirmed by the test's fake check")
                        for p in proposals}, LABEL)


class ConfirmAllEngine:
    """An `app.state.engine` whose `check_findings` confirms every finding; `seen` records calls."""

    def __init__(self, base=None):
        self.seen: list = []
        self._base = base

    def __getattr__(self, name):
        if self._base is None:
            raise AttributeError(name)
        return getattr(self._base, name)

    async def check_findings(self, project_id, proposals, **kw):
        self.seen.append([p.title for p in proposals])
        return await confirm_all(proposals)


async def confirm_all_in(project_id, proposals) -> CheckResult:
    """A `(project_id, proposals)` checker (the user test's, the engine's shape) confirming everything."""
    return await confirm_all(proposals)
