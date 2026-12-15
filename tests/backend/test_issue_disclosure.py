"""A security finding must never become a PUBLIC issue.

Glyph files an issue for every work item before fixing it. For a `security` or `dependencies` finding
on a public repo that means autonomously publishing "SQL injection at src/db.py:42" — with a permalink
to the vulnerable line — BEFORE a fix exists. That is a disclosure, made by a machine, on someone's
behalf. Responsible practice (and GitHub's own guidance) is a private advisory, which is the owner's
call to make. The work still proceeds; only the announcement is withheld."""
import pytest

from glyph import server


@pytest.mark.parametrize("category", ["security", "dependencies"])
def test_sensitive_categories_are_marked_never_public(category):
    assert category in server._NEVER_PUBLIC


@pytest.mark.parametrize("category", ["bugfix", "ui", "ux", "design", "improvement", "health",
                                      "initiative", "issue", "performance"])
def test_ordinary_categories_are_still_filed(category):
    assert category not in server._NEVER_PUBLIC


class _Mgr:
    def __init__(self, public):
        self._public = public
        self.slug_asked = None

    async def is_public(self, slug):
        self.slug_asked = slug
        return self._public


async def _may(monkeypatch, category, public):
    mgr = _Mgr(public)
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)
    monkeypatch.setattr(server, "_autopilot_log", lambda *a, **k: None)
    return await server._may_file_publicly("p1", "acme/site", category)


async def test_a_security_finding_is_withheld_on_a_public_repo(monkeypatch):
    assert await _may(monkeypatch, "security", True) is False


async def test_a_security_finding_may_be_filed_on_a_private_repo(monkeypatch):
    """A private tracker isn't a disclosure — it's internal tracking."""
    assert await _may(monkeypatch, "security", False) is True


async def test_unknown_visibility_is_treated_as_public(monkeypatch):
    """Fail safe: guessing wrong costs a disclosure."""
    assert await _may(monkeypatch, "security", None) is False


async def test_an_ordinary_finding_never_even_checks_visibility(monkeypatch):
    mgr = _Mgr(True)
    monkeypatch.setattr(server, "_repo_manager", lambda: mgr)
    assert await server._may_file_publicly("p1", "acme/site", "ui") is True
    assert mgr.slug_asked is None            # no wasted gh call on the common path
