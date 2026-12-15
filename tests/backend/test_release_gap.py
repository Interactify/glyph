"""The release gap: what the other parts shipped since the website last changed.

docs/harness.md Ring 3: "At a release: what was built since the website last changed, and which of it
does the website not mention?" — and law 3: what can be derived is derived (which part is the
website, when the evidence singles one out), what cannot is asked once and remembered.

Every test runs on temporary git repositories with fixed commit dates. The tool gathers; it never
judges and never writes — each test that runs it also checks every repository is untouched.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from glyph import plugins
from glyph.knowledge.project_facts import ProjectFacts
from glyph.plugins import RunFacts
from glyph.tools import release_gap as rg
from glyph.tools.release_gap import NONE_OPTION, ReleaseGapTool, gather_release_gap

D1 = "2026-09-01T10:00:00+00:00"
D2 = "2026-09-02T10:00:00+00:00"
D3 = "2026-09-03T10:00:00+00:00"   # the website's last change
D4 = "2026-09-04T10:00:00+00:00"
D5 = "2026-09-05T10:00:00+00:00"
D6 = "2026-09-06T10:00:00+00:00"


def _git(root: Path, *args: str, date: str | None = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(["git", "-C", str(root), *args], env=env, check=True,
                          capture_output=True, text=True).stdout


def _repo(root: Path) -> Path:
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    return root


def _commit(root: Path, rel: str, body: str, msg: str, date: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg, date=date)


def _merge(root: Path, branch: str, rel: str, msg: str, date: str) -> None:
    _git(root, "checkout", "-q", "-b", branch)
    _commit(root, rel, msg, f"{msg} (branch work)", date)
    _git(root, "checkout", "-q", "main")
    _git(root, "merge", "-q", "--no-ff", branch, "-m", f"Merge {branch}: {msg}", date=date)


def _state(root: Path) -> tuple[str, str]:
    return (_git(root, "status", "--porcelain", "--untracked-files=all"),
            _git(root, "rev-parse", "HEAD"))


@pytest.fixture
def three(tmp_path):
    """An API, a worker, and a site (index.html + about.md), committed around the site's last
    change on D3."""
    api = _repo(tmp_path / "repos" / "shop-api")
    _commit(api, "src/server.txt", "serve", "feat: old endpoint", D1)
    _commit(api, "src/export.txt", "pdf", "feat: export orders to PDF", D4)
    _commit(api, "src/wip.txt", "wip", "wip", D5)

    worker = _repo(tmp_path / "repos" / "shop-worker")
    _commit(worker, "job.txt", "job", "initial worker", D1)
    _merge(worker, "old-queue", "old.txt", "old queue", D2)
    _merge(worker, "retries", "retry.txt", "retry failed jobs", D6)

    site = _repo(tmp_path / "repos" / "shop-site")
    _commit(site, "index.html", "<html><body><h1>Welcome to Shop</h1>"
                                "<p>Orders in one place.</p></body></html>", "site", D2)
    _commit(site, "about.md", "# About us\nWe are a small team.\n", "about page", D3)

    parts = [{"name": "shop-api", "root_dir": str(api)},
             {"name": "shop-worker", "root_dir": str(worker)},
             {"name": "shop-site", "root_dir": str(site)}]
    glyph_dir = tmp_path / "glyph-project"
    glyph_dir.mkdir()
    return parts, str(glyph_dir)


@pytest.fixture
def ambiguous(tmp_path):
    """Three parts no evidence singles out: similar content, no site-like name."""
    alpha = _repo(tmp_path / "repos" / "alpha")
    _commit(alpha, "index.html", "<h1>Alpha home</h1>", "home", D1)
    _commit(alpha, "guide.md", "# Guide\nRead me.\n", "guide", D3)
    beta = _repo(tmp_path / "repos" / "beta")
    _commit(beta, "notes.md", "# Notes\n", "notes", D1)
    _commit(beta, "docs.md", "# Docs\n", "docs", D1)
    _commit(beta, "tool.txt", "x", "feat: beta tool", D4)
    gamma = _repo(tmp_path / "repos" / "gamma")
    _commit(gamma, "main.txt", "x", "feat: gamma main", D5)
    parts = [{"name": n, "root_dir": str(tmp_path / "repos" / n)} for n in ("alpha", "beta", "gamma")]
    glyph_dir = tmp_path / "glyph-project"
    glyph_dir.mkdir()
    return parts, str(glyph_dir)


@pytest.fixture(autouse=True)
def _no_gh(monkeypatch):
    """No test reaches a real GitHub: gh is absent unless a test installs a fake one."""
    real = shutil.which
    monkeypatch.setattr(rg.shutil, "which", lambda name, *a, **k: None if name == "gh" else real(name, *a, **k))


class _Asker:
    def __init__(self, answer):
        self.answer = answer
        self.calls: list[tuple[str, list[str]]] = []

    async def __call__(self, question, options=None, multi=False, extra=None):
        self.calls.append((question, list(options or [])))
        return self.answer(options) if callable(self.answer) else self.answer


async def _never(question, options=None, multi=False, extra=None):
    raise AssertionError(f"asked when it should not have: {question}")


def _all_states(parts):
    return {p["name"]: _state(Path(p["root_dir"])) for p in parts}


# ---- 1. which part is the website -----------------------------------------------------------------

async def test_the_website_is_derived_by_evidence_and_not_stored(three):
    """M1: what can be derived is derived on every call; only the person's answers are stored."""
    parts, glyph_dir = three
    before = _all_states(parts)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    assert out["ok"] is True
    assert out["website"]["part"] == "shop-site"
    source = out["website"]["source"]
    assert source.startswith("derived from ") and "pages" in source and "name" in source
    assert ProjectFacts(glyph_dir).get("website_part") is None
    assert _all_states(parts) == before


async def test_ambiguous_parts_are_asked_with_the_best_first_and_recommended(ambiguous):
    parts, glyph_dir = ambiguous
    asker = _Asker(lambda opts: opts[0])
    out = await gather_release_gap(parts, glyph_dir, asker=asker)
    [(question, options)] = asker.calls
    assert "website" in question
    assert options[0] == "alpha (recommended)"
    assert set(options[1:3]) == {"beta", "gamma"} and options[-1] == NONE_OPTION
    assert out["ok"] is True and out["website"]["part"] == "alpha"
    fact = ProjectFacts(glyph_dir).get("website_part")
    assert (fact.value, fact.source) == ("alpha", "asked")
    assert out["website"]["source"] == f"the person said on {fact.at}"


async def test_a_remembered_answer_is_used_without_asking(ambiguous):
    parts, glyph_dir = ambiguous
    ProjectFacts(glyph_dir).set("website_part", "beta", source="asked")
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    assert out["ok"] is True and out["website"]["part"] == "beta"
    assert out["website"]["source"].startswith("the person said on ")


async def test_a_remembered_part_that_was_removed_is_asked_again(ambiguous):
    parts, glyph_dir = ambiguous
    ProjectFacts(glyph_dir).set("website_part", "old-site", source="asked")
    asker = _Asker("gamma")
    out = await gather_release_gap(parts, glyph_dir, asker=asker)
    assert len(asker.calls) == 1
    assert out["website"]["part"] == "gamma"
    assert ProjectFacts(glyph_dir).get("website_part").value == "gamma"


async def test_none_is_remembered_and_answered_without_asking_again(ambiguous):
    parts, glyph_dir = ambiguous
    out = await gather_release_gap(parts, glyph_dir, asker=_Asker(NONE_OPTION))
    fact = ProjectFacts(glyph_dir).get("website_part")
    assert (fact.value, fact.source) == ("", "asked")
    assert out["ok"] is False and out["reason"] == "this project has no website part"
    assert out["source"] == f"the person said on {fact.at}"
    assert "website_part" in out["hint"]
    again = await gather_release_gap(parts, glyph_dir, asker=_never)
    assert again == out


async def test_a_remembered_none_is_asked_again_when_a_part_is_added(ambiguous, tmp_path):
    """I5 / law 3: a new part is contradicting evidence — it may be the website."""
    parts, glyph_dir = ambiguous
    await gather_release_gap(parts, glyph_dir, asker=_Asker(NONE_OPTION))
    # a part removed is not contradicting evidence for "none"
    assert (await gather_release_gap(parts[:2], glyph_dir, asker=_never))["reason"] == \
        "this project has no website part"
    new = _repo(tmp_path / "repos" / "delta")
    _commit(new, "notes.txt", "x", "delta", D2)
    asker = _Asker("delta")
    out = await gather_release_gap(parts + [{"name": "delta", "root_dir": str(new)}], glyph_dir,
                                   asker=asker)
    assert len(asker.calls) == 1 and out["website"]["part"] == "delta"


async def test_a_remembered_part_is_asked_again_when_a_part_is_added(ambiguous, tmp_path):
    parts, glyph_dir = ambiguous
    await gather_release_gap(parts, glyph_dir, asker=_Asker("beta"))
    assert (await gather_release_gap(parts, glyph_dir, asker=_never))["website"]["part"] == "beta"
    new = _repo(tmp_path / "repos" / "delta")
    _commit(new, "notes.txt", "x", "delta", D2)
    asker = _Asker("beta")
    await gather_release_gap(parts + [{"name": "delta", "root_dir": str(new)}], glyph_dir, asker=asker)
    assert len(asker.calls) == 1


async def test_a_typed_answer_matches_a_part_regardless_of_case_and_spaces(ambiguous):
    """M3."""
    parts, glyph_dir = ambiguous
    out = await gather_release_gap(parts, glyph_dir, asker=_Asker("  BETA "))
    assert out["website"]["part"] == "beta"
    assert ProjectFacts(glyph_dir).get("website_part").value == "beta"
    out = await gather_release_gap(parts, glyph_dir, asker=_never, website_part=" Gamma")
    assert out["website"]["part"] == "gamma"


async def test_with_no_one_to_ask_it_says_it_cannot_decide_and_guesses_nothing(ambiguous):
    parts, glyph_dir = ambiguous
    out = await gather_release_gap(parts, glyph_dir, asker=None)
    assert out["ok"] is False and "could not decide" in out["reason"]
    assert [c["part"] for c in out["candidates"]][0] == "alpha"
    assert ProjectFacts(glyph_dir).get("website_part") is None


async def test_an_answer_that_is_not_an_option_is_not_remembered(ambiguous):
    """An unattended run's canned answer, or free text, is not a part: never stored as one."""
    parts, glyph_dir = ambiguous
    out = await gather_release_gap(parts, glyph_dir, asker=_Asker("carry on with your best guess"))
    assert out["ok"] is False and "could not decide" in out["reason"]
    assert ProjectFacts(glyph_dir).get("website_part") is None


async def test_the_person_can_name_the_website_and_it_overwrites_what_was_remembered(three):
    """Law 3: the person's own words are evidence — a wrong remembered answer is corrected."""
    parts, glyph_dir = three
    ProjectFacts(glyph_dir).set("website_part", "shop-site", source="derived:x")
    out = await gather_release_gap(parts, glyph_dir, asker=_never, website_part="shop-api")
    assert out["ok"] is True and out["website"]["part"] == "shop-api"
    fact = ProjectFacts(glyph_dir).get("website_part")
    assert (fact.value, fact.source) == ("shop-api", "asked")
    # remembered from now on, without the argument
    again = await gather_release_gap(parts, glyph_dir, asker=_never)
    assert again["website"]["part"] == "shop-api"


@pytest.mark.parametrize("said", ["none", NONE_OPTION])
async def test_the_person_can_say_there_is_no_website(three, said):
    parts, glyph_dir = three
    out = await gather_release_gap(parts, glyph_dir, asker=_never, website_part=said)
    assert out["ok"] is False and out["reason"] == "this project has no website part"
    assert ProjectFacts(glyph_dir).get("website_part").value == ""


async def test_a_named_part_that_does_not_exist_lists_the_parts_and_stores_nothing(three):
    parts, glyph_dir = three
    out = await gather_release_gap(parts, glyph_dir, asker=_never, website_part="marketing")
    assert out["ok"] is False and "marketing" in out["reason"]
    assert out["parts"] == ["shop-api", "shop-worker", "shop-site"]
    assert ProjectFacts(glyph_dir).get("website_part") is None


async def test_the_tool_takes_the_persons_answer_as_an_argument(three, db):
    parts, glyph_dir = three
    await db.create_project("p1", "P")
    for p in parts:
        await db.create_part("p1", p["name"], p["root_dir"])
    tool = ReleaseGapTool()
    tool.db, tool.project_id, tool.project_dir, tool.asker = db, "p1", glyph_dir, None
    assert "website_part" in json.dumps(tool.json_schema())
    out = await tool.run(tool.args_model(website_part="shop-worker"))
    assert out["website"]["part"] == "shop-worker"
    assert ProjectFacts(glyph_dir).get("website_part").source == "asked"


async def test_in_an_unattended_run_the_website_cannot_be_named(three):
    """I2: an unattended run's clarify says 'decide it yourself' — a model's guess passed as
    website_part must never be stored as what the person said."""
    parts, glyph_dir = three
    out = await gather_release_gap(parts, glyph_dir, asker=_never, website_part="shop-api",
                                   unattended=True)
    assert out["ok"] is False
    assert out["reason"] == ("only the person can name the website; in an unattended run it cannot "
                             "be asked")
    assert ProjectFacts(glyph_dir).get("website_part") is None


def _spa(root: Path) -> None:
    """A single-page front end: code, no pages."""
    for i in range(6):
        _commit(root, f"src/components/View{i}.tsx", f"export const V{i} = () => null\n", f"view {i}", D1)
    _commit(root, "src/main.tsx", "render()\n", "main", D3)


async def test_a_name_alone_never_decides_it_recommends(tmp_path):
    """I3: a product front end called "web" with no pages is not derived as the website."""
    web = _repo(tmp_path / "repos" / "web")
    _spa(web)
    api = _repo(tmp_path / "repos" / "api")
    _commit(api, "src/server.txt", "x", "feat: api", D4)
    parts = [{"name": "api", "root_dir": str(api)}, {"name": "web", "root_dir": str(web)}]
    glyph_dir = tmp_path / "g"
    glyph_dir.mkdir()
    asker = _Asker(NONE_OPTION)
    out = await gather_release_gap(parts, str(glyph_dir), asker=asker)
    [(_q, options)] = asker.calls
    assert options[0] == "web (recommended)" and NONE_OPTION in options
    assert out["reason"] == "this project has no website part"


async def test_a_domain_name_needs_some_content_to_decide(tmp_path):
    """I3: a domain-suffix name decides together with some content share, never alone."""
    code = _repo(tmp_path / "repos" / "shop.com")
    _spa(code)
    api = _repo(tmp_path / "repos" / "api")
    _commit(api, "src/server.txt", "x", "feat: api", D4)
    parts = [{"name": "api", "root_dir": str(api)}, {"name": "shop.com", "root_dir": str(code)}]
    glyph_dir = tmp_path / "g"
    glyph_dir.mkdir()
    out = await gather_release_gap(parts, str(glyph_dir), asker=None)
    assert out["ok"] is False and out["candidates"][0]["part"] == "shop.com"
    _commit(code, "about.md", "# About\n", "about", D3)          # some content: now it decides
    out = await gather_release_gap(parts, str(glyph_dir), asker=_never)
    assert out["ok"] is True and out["website"]["part"] == "shop.com"


# ---- 2 + 3. since when, and what shipped -----------------------------------------------------------

async def test_shipped_items_are_only_those_after_the_website_changed_per_part(three):
    parts, glyph_dir = three
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    assert out["website"]["last_changed"].startswith("2026-09-03T10:00:00")
    shipped = out["shipped"]
    titles = [(s["part"], s["title"]) for s in shipped]
    # newest first; the api has no merges, so its commits (wip included — the model judges)
    assert titles == [("shop-worker", "Merge retries: retry failed jobs"),
                      ("shop-api", "wip"),
                      ("shop-api", "feat: export orders to PDF")]
    assert all(s["date"] > "2026-09-03T10:00:00" for s in shipped)
    assert all(s.get("sha") for s in shipped) and not any(s["part"] == "shop-site" for s in shipped)
    sources = {s["part"]: s for s in out["sources"]}
    assert sources["shop-worker"]["source"] == "merge commits" and sources["shop-worker"]["count"] == 1
    assert sources["shop-api"]["source"] == "commits" and sources["shop-api"]["count"] == 2
    assert out["truncated"] is False


async def test_shipped_items_are_bounded_newest_first_and_say_so(three, monkeypatch):
    parts, glyph_dir = three
    monkeypatch.setattr(rg, "MAX_SHIPPED", 2)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    assert [s["title"] for s in out["shipped"]] == ["Merge retries: retry failed jobs", "wip"]
    assert out["truncated"] is True


def _fake_gh(tmp_path, body: str, code: int = 0) -> tuple[str, Path]:
    log = tmp_path / "gh-args.txt"
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir(exist_ok=True)
    gh.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\ncat <<'EOF'\n{body}\nEOF\nexit {code}\n")
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    return str(gh), log


async def test_merged_pull_requests_come_from_gh_when_the_part_is_on_github(three, tmp_path,
                                                                            monkeypatch):
    parts, glyph_dir = three
    api = Path(parts[0]["root_dir"])
    _git(api, "remote", "add", "origin", "git@github.com:acme/shop-api.git")
    prs = [{"title": "Export orders to PDF", "number": 12, "mergedAt": "2026-09-04T12:00:00Z",
            "url": "https://github.com/acme/shop-api/pull/12"},
           {"title": "Before the site changed", "number": 3, "mergedAt": "2026-09-01T12:00:00Z",
            "url": "https://github.com/acme/shop-api/pull/3"}]
    gh, log = _fake_gh(tmp_path, json.dumps(prs))
    monkeypatch.setattr(rg.shutil, "which", lambda name, *a, **k: gh if name == "gh" else None)
    before = _all_states(parts)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    api_items = [s for s in out["shipped"] if s["part"] == "shop-api"]
    assert api_items == [{"part": "shop-api", "kind": "pull request", "title": "Export orders to PDF",
                          "date": "2026-09-04T12:00:00Z", "number": 12,
                          "url": "https://github.com/acme/shop-api/pull/12"}]
    sources = {s["part"]: s["source"] for s in out["sources"]}
    assert sources["shop-api"] == "GitHub merged pull requests"
    assert sources["shop-worker"] == "merge commits"          # no GitHub remote: gh never asked
    args = log.read_text()
    assert args.count("pr list") == 1
    assert "--repo acme/shop-api" in args and "--state merged" in args
    assert "merged:>2026-09-03T10:00:00" in args
    assert _all_states(parts) == before


async def test_a_failing_gh_falls_back_to_git(three, tmp_path, monkeypatch):
    parts, glyph_dir = three
    _git(Path(parts[0]["root_dir"]), "remote", "add", "origin", "https://github.com/acme/shop-api")
    gh, _log = _fake_gh(tmp_path, "HTTP 401: Bad credentials", code=1)
    monkeypatch.setattr(rg.shutil, "which", lambda name, *a, **k: gh if name == "gh" else None)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    sources = {s["part"]: s["source"] for s in out["sources"]}
    assert sources["shop-api"] == "commits"
    assert [s["title"] for s in out["shipped"] if s["part"] == "shop-api"] == [
        "wip", "feat: export orders to PDF"]


async def test_an_empty_gh_answer_is_not_taken_as_nothing_shipped(three, tmp_path, monkeypatch):
    """gh's search answers `[]` with exit 0 for a repository the account cannot see — measured on a
    real one. Empty is not evidence: fall back to git, and say GitHub listed none."""
    parts, glyph_dir = three
    _git(Path(parts[0]["root_dir"]), "remote", "add", "origin", "git@github.com:acme/shop-api.git")
    gh, _log = _fake_gh(tmp_path, "[]")
    monkeypatch.setattr(rg.shutil, "which", lambda name, *a, **k: gh if name == "gh" else None)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    sources = {s["part"]: s["source"] for s in out["sources"]}
    assert sources["shop-api"] == "commits (GitHub listed no merged pull requests since)"
    assert [s["title"] for s in out["shipped"] if s["part"] == "shop-api"] == [
        "wip", "feat: export orders to PDF"]


async def test_parts_that_are_folders_of_one_repository_are_scoped_to_their_folder(tmp_path,
                                                                                  monkeypatch):
    """I1 (the reviewer's repro): api/ and site/ in ONE repository. Unscoped, the site's "last
    change" was the repository's newest commit and nothing had shipped since."""
    mono = _repo(tmp_path / "mono")
    _commit(mono, "api/server.txt", "x", "api: first", D1)
    _commit(mono, "site/index.html", "<h1>Our site</h1>", "site: launch", D2)
    _commit(mono, "site/about.md", "# About us\n", "site: about", D3)
    _commit(mono, "api/export.txt", "x", "api: export orders", D4)
    _git(mono, "remote", "add", "origin", "git@github.com:acme/mono.git")
    gh, log = _fake_gh(tmp_path, "[]")
    monkeypatch.setattr(rg.shutil, "which", lambda name, *a, **k: gh if name == "gh" else None)
    parts = [{"name": "api", "root_dir": str(mono / "api")},
             {"name": "site", "root_dir": str(mono / "site")}]
    glyph_dir = tmp_path / "g"
    glyph_dir.mkdir()
    before = _state(mono)
    out = await gather_release_gap(parts, str(glyph_dir), asker=_never)
    assert out["website"]["part"] == "site"
    assert out["website"]["last_changed"].startswith("2026-09-03T10:00:00")
    assert [s["title"] for s in out["shipped"]] == ["api: export orders"]
    [src] = out["sources"]
    assert src["source"].startswith("commits") and "folder" in src["source"]
    assert not log.exists()                    # gh cannot scope to a folder: never asked
    assert _state(mono) == before


async def test_shipped_items_come_from_the_default_branch(three, tmp_path):
    """M2: what shipped is what reached the default branch, not a checked-out feature branch."""
    parts, glyph_dir = three
    clone = tmp_path / "repos" / "api-clone"
    subprocess.run(["git", "clone", "-q", parts[0]["root_dir"], str(clone)], check=True)
    _git(clone, "checkout", "-q", "-b", "half-done")
    _commit(clone, "src/half.txt", "x", "half-done work", D6)
    parts = [{"name": "shop-api", "root_dir": str(clone)}] + parts[1:]
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    api = [s["title"] for s in out["shipped"] if s["part"] == "shop-api"]
    assert api == ["wip", "feat: export orders to PDF"]
    sources = {s["part"]: s for s in out["sources"]}
    assert sources["shop-api"]["branch"] == "origin/main"
    assert sources["shop-worker"]["branch"] == "main"       # no origin: its current branch


async def test_the_websites_own_date_comes_from_its_default_branch_too(three, tmp_path):
    """The pivot date and the shipped items are read from the same kind of ref. A website checkout
    sitting on a newer, unpublished branch must not move "last changed" past what is live."""
    parts, glyph_dir = three
    clone = tmp_path / "repos" / "site-clone"
    subprocess.run(["git", "clone", "-q", parts[2]["root_dir"], str(clone)], check=True)
    _git(clone, "checkout", "-q", "-b", "redesign")
    _commit(clone, "draft.md", "# Draft\n\nnot live yet\n", "redesign draft", D6)
    parts = parts[:2] + [{"name": parts[2]["name"], "root_dir": str(clone)}]
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    api = [s["title"] for s in out["shipped"] if s["part"] == "shop-api"]
    assert api == ["wip", "feat: export orders to PDF"]      # as if the site were on its default branch
    assert out["website"]["branch"] == "origin/main"


async def test_the_answer_fits_under_the_loops_cap_at_a_small_window(three):
    """I4: at a small window the loop cuts any result past its per-result cap — so the tool sizes
    its own answer to fit: shipped items first, the website text gets what remains, and the note
    names the files left out."""
    from glyph.agent.loop import result_budget_chars
    parts, glyph_dir = three
    site = Path(parts[2]["root_dir"])
    for n in range(6):
        (site / f"page{n}.md").write_text(_lines(f"Page{n}", 60))
    _git(site, "add", "-A")
    _git(site, "commit", "-q", "-m", "pages", date=D3)
    limit = 12_000
    out = await gather_release_gap(parts, glyph_dir, asker=_never, context_limit=limit)
    assert len(json.dumps(out)) <= result_budget_chars(limit)
    assert len(out["shipped"]) == 3                        # every shipped item survived
    wt = out["website_text"]
    assert wt["truncated"] is True and wt["text"]
    assert "left out" in out["note"] and "page5.md" in out["note"]
    assert ("do not call anything unmentioned unless you have read the page it would be on — "
            "fetch it with files if needed") in out["note"]
    assert out["website"]["root"] == str(site)
    # a normal window: nothing is cut, and the note says nothing about it
    roomy = await gather_release_gap(parts, glyph_dir, asker=_never, context_limit=200_000)
    assert "left out" not in roomy["note"]


# ---- 4. the website's own words --------------------------------------------------------------------

async def test_website_text_is_stripped_deduplicated_and_lists_its_files(three):
    parts, glyph_dir = three
    site = Path(parts[2]["root_dir"])
    (site / "components").mkdir()
    (site / "components" / "Hero.tsx").write_text(
        "import React from 'react'\n"
        "export default function Hero({ count }) {\n"
        "  const n = count + 1;\n"
        "  return (\n"
        "    <section className=\"hero\" onClick={() => go(n)}>\n"
        "      <h2>Ship faster with {n} tools</h2>\n"
        "      <p>Orders in one place.</p>\n"
        "    </section>\n"
        "  )\n"
        "}\n")
    (site / "index.html").write_text(
        "<html><head><style>body { color: red; }</style>"
        "<script>var secret = 1;</script></head>"
        "<body><!-- hidden --><h1>Welcome to Shop</h1><p>Orders in one place.</p></body></html>")
    (site / "node_modules" / "pkg").mkdir(parents=True)
    (site / "node_modules" / "pkg" / "README.md").write_text("# Not the website\n")
    (site / "README.md").write_text("# How to run the dev server\n")
    _git(site, "add", "-A")
    _git(site, "commit", "-q", "-m", "hero", date=D3)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    text = out["website_text"]["text"]
    files = out["website_text"]["files"]
    assert set(files) == {"index.html", "about.md", os.path.join("components", "Hero.tsx")}
    for seen in ("Welcome to Shop", "Orders in one place.", "About us", "We are a small team.",
                 "Ship faster with"):
        assert seen in text
    for gone in ("<h1>", "secret", "color: red", "hidden", "import", "className", "{n}", "const n",
                 "Not the website", "dev server"):
        assert gone not in text
    assert text.count("Orders in one place.") == 1


def _lines(prefix: str, n: int) -> str:
    return "\n".join(f"{prefix} paragraph number {i} about the product." for i in range(n))


async def test_website_text_is_ordered_by_page_role_not_size(three):
    """The budget describes what the website PROMISES: entry pages first, then other pages, then
    everything else, with blog/news/post-like directories last — however large they are."""
    parts, glyph_dir = three
    site = Path(parts[2]["root_dir"])
    files = {
        "blog/huge-post.md": _lines("Blog", 400),
        "news/2026/launch.md": _lines("News", 50),
        "components/Button.tsx": "export function B() {\n  return (\n    <button>Click the button now</button>\n  )\n}\n",
        "features/pricing.html": "<h1>Pricing plans for teams</h1>",
        "app/page.tsx": "export default function Home() {\n  return (\n    <h1>The home page promise</h1>\n  )\n}\n",
        "app/compare/page.tsx": "export default function C() {\n  return (\n    <h1>Compare us to others</h1>\n  )\n}\n",
    }
    for rel, body in files.items():
        (site / rel).parent.mkdir(parents=True, exist_ok=True)
        (site / rel).write_text(body)
    _git(site, "add", "-A")
    _git(site, "commit", "-q", "-m", "pages", date=D3)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    order = out["website_text"]["files"]
    j = os.path.join
    # entry pages (root index, top-level page of an app dir), shallow first
    assert order[:2] == ["index.html", j("app", "page.tsx")]
    # then other pages, shallow first; components ("everything else") after them; posts last
    assert order.index("about.md") < order.index(j("features", "pricing.html"))
    assert order.index(j("app", "compare", "page.tsx")) < order.index(j("components", "Button.tsx"))
    assert order[-2:] == [j("blog", "huge-post.md"), j("news", "2026", "launch.md")]


async def test_no_single_file_eats_the_budget_and_the_whole_is_bounded(three):
    parts, glyph_dir = three
    site = Path(parts[2]["root_dir"])
    for n in range(8):
        (site / f"page{n}.md").write_text(_lines(f"Page{n}", 400))
    _git(site, "add", "-A")
    _git(site, "commit", "-q", "-m", "big", date=D3)
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    wt = out["website_text"]
    assert len(wt["text"]) <= rg.MAX_TEXT_CHARS and wt["truncated"] is True
    for n in range(8):
        own = [ln for ln in wt["text"].splitlines() if ln.startswith(f"Page{n} ")]
        assert sum(len(x) + 1 for x in own) <= rg.MAX_FILE_CHARS
    assert len(wt["files"]) >= 4          # the cap leaves room for several pages


async def test_the_result_carries_the_note_for_the_model(three):
    parts, glyph_dir = three
    out = await gather_release_gap(parts, glyph_dir, asker=_never)
    assert "Judge which shipped items the website does not mention" in out["note"]
    assert "Only draft changes to the website if the person asks" in out["note"]


# ---- the tool, and the plugin ------------------------------------------------------------------------

async def test_the_tool_reads_the_projects_parts(three, db):
    parts, glyph_dir = three
    await db.create_project("p1", "P")
    for p in parts:
        await db.create_part("p1", p["name"], p["root_dir"])
    tool = ReleaseGapTool()
    assert tool.name == "release_gap"
    tool.db, tool.project_id, tool.project_dir, tool.asker = db, "p1", glyph_dir, None
    out = await tool.run(tool.args_model())
    assert out["ok"] is True and out["website"]["part"] == "shop-site"


async def test_the_tool_unwired_says_so():
    out = await ReleaseGapTool().run(ReleaseGapTool.args_model())
    assert out["ok"] is False


def test_the_plugin_is_active_with_two_parts_and_on_request_only():
    by = {p.name: p for p in plugins.PLUGINS}
    plugin = by["release_gap"]
    assert plugin.on_request == ("release_gap",)
    assert "release_gap" in [p.name for p in plugins.active(RunFacts(parts=2))]
    assert "release_gap" not in [p.name for p in plugins.active(RunFacts(parts=1))]
    assert plugin.tools(None, RunFacts(parts=3)) == []


async def test_run_facts_count_the_projects_parts(db, tmp_path):
    from glyph.knowledge.store import KnowledgeStore
    from glyph.plugins.facts import gather_run_facts
    await db.create_project("p1", "P")
    for n in ("a", "b"):
        (tmp_path / n).mkdir()
        await db.create_part("p1", n, str(tmp_path / n))
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    facts = await gather_run_facts(db, store, project_id="p1", session={}, settings={}, engine="")
    assert facts.parts == 2


def test_the_tool_is_registered_but_not_shown_up_front(monkeypatch):
    from glyph import server
    from glyph.agent.engine import SUB_AGENT_CORE, TOP_LEVEL_CORE
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = server.build_registry(None, None)
    assert reg.get("release_gap") is not None
    assert "release_gap" not in TOP_LEVEL_CORE and "release_gap" not in SUB_AGENT_CORE


class _Approvals:
    """Enough of an approval channel for the engine to wire its `clarify` asker."""
    def pending(self, session_id):
        return []


async def _engine_run(db, tmp_path, monkeypatch, *, parts: int, approvals=None):
    """One real top-level run over the real build_registry; returns (registries built, store)."""
    from glyph import server
    from glyph.agent.engine import Engine
    from glyph.agent.llm import AssistantTurn
    from glyph.knowledge.store import KnowledgeStore
    monkeypatch.setattr(server, "mcp_manager", None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    for i in range(parts):
        (tmp_path / f"part{i}").mkdir()
        await db.create_part("p1", f"part{i}", str(tmp_path / f"part{i}"))
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    built = []

    def factory(store=None, disabled=None, *, project_id=None):
        reg = server.build_registry(None, disabled)
        built.append(reg)
        return reg

    class _LLM:
        async def complete(self, messages, tools, **_kw):
            return AssistantTurn(content="done", tool_calls=[])

    eng = Engine(db=db, llm_factory=lambda model=None: _LLM(), registry_factory=factory,
                 store_factory=lambda pid: store, broadcast=lambda _e: None,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False, llm_settings={},
                 approvals=approvals)
    eng.start()
    await eng.enqueue("s1", "p1", "hello")
    await eng.resume()
    await eng.queue_idle()
    return built, store, eng


@pytest.mark.parametrize("approvals", [None, _Approvals()])
async def test_the_engine_wires_the_tool_for_a_top_level_run(db, tmp_path, monkeypatch, approvals):
    built, store, eng = await _engine_run(db, tmp_path, monkeypatch, parts=2, approvals=approvals)
    tool = built[0].get("release_gap")
    assert tool.db is db and tool.project_id == "p1"
    assert tool.project_dir == str(store.project_dir)
    assert (tool.asker is None) == (approvals is None)
    assert tool.context_limit() == eng.context_limit        # the run's window, read when used
    assert tool.unattended() is False
    eng._unattended = {"s1"}
    assert tool.unattended() is True


class _AnsweringApprovals(_Approvals):
    def __init__(self):
        self.requests = []

    async def request(self, cid):
        self.requests.append(cid)
        return "part1"


async def test_the_wired_asker_answers_empty_when_nobody_is_watching(db, tmp_path, monkeypatch):
    """M5: unattended, the tool's asker returns "" without putting a question to anyone, so the tool
    says it could not decide rather than remembering a stand-in reply as the person's."""
    approvals = _AnsweringApprovals()
    built, _store, eng = await _engine_run(db, tmp_path, monkeypatch, parts=2, approvals=approvals)
    tool = built[0].get("release_gap")
    assert await tool.asker("Which is the website?", ["part0", "part1"]) == "part1"
    assert len(approvals.requests) == 1
    eng._unattended = {"s1"}
    assert await tool.asker("Which is the website?", ["part0", "part1"]) == ""
    assert len(approvals.requests) == 1


async def test_with_one_part_the_tool_is_absent_not_just_hidden(db, tmp_path, monkeypatch):
    """Law 8: off means absent — find_tool neither lists nor loads it in a one-repository project."""
    built, _store, _eng = await _engine_run(db, tmp_path, monkeypatch, parts=1)
    assert built and built[0].get("release_gap") is None
    assert "release_gap" not in built[0].get("find_tool").description


def test_gated_off_names_the_absent_tools_of_inactive_plugins():
    assert plugins.gated_off(RunFacts(parts=1)) == {"release_gap", "whole_system"}
    assert plugins.gated_off(RunFacts(parts=2)) == set()
    # only plugins that declare it: an inactive github plugin keeps its tool registered
    assert "github" not in plugins.gated_off(RunFacts())


# ---- on the plugin contract: one declaration answers "active?" and "why not?" --------------------

@pytest.mark.parametrize("parts", [0, 1, 2, 3])
def test_needs_and_why_inactive_agree_and_name_the_count(parts):
    plugin = next(p for p in plugins.declared() if p.name == "release_gap")
    f = RunFacts(parts=parts)
    assert plugin.active_when(f) == (plugin.why_inactive(f) == "")
    assert plugin.active_when(f) == (parts >= 2)
    # the absent-tool gate reads the same declaration
    assert (plugins.gated_off(f) == set()) == (parts >= 2)
    if parts < 2:
        noun = "repository" if parts == 1 else "repositories"
        assert plugin.why_inactive(f) == (f"the project has {parts} {noun}; "
                                          "the release gap needs two")


def test_the_gate_decides_from_early_facts_alone():
    """`absent_when_off` is decided before the registry exists, from `early_facts` (project_id and
    parts) — so the verdict on those two fields must equal the verdict on full facts."""
    plugin = next(p for p in plugins.declared() if p.name == "release_gap")
    full = RunFacts(project_id="p1", parts=2, engine="godot", work_dir="/w",
                    registered=frozenset({"release_gap"}), disabled_tools=frozenset({"x"}))
    early = RunFacts(project_id="p1", parts=2)
    assert plugin.active_when(full) == plugin.active_when(early) is True
