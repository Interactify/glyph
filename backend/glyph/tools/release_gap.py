"""`release_gap` — what the other parts shipped since the website last changed.

docs/harness.md Ring 3: "At a release: what was built since the website last changed, and which of it
does the website not mention?" This tool GATHERS the facts that question needs, deterministically,
and leaves the judging to the model:

1. which part is the website — the person's remembered answer while no evidence contradicts it (the
   part still exists, no part was added since); else derived, on every call, when content evidence
   singles one part out (a name never decides alone); else asked once through the run's `clarify`
   asker and remembered with the parts it was given against (law 3, `knowledge/project_facts.py`);
2. when it last changed — its last commit on its current branch;
3. what every other part shipped since — merged pull requests when the GitHub CLI can list them,
   else first-parent merge commits, else commit subjects; newest first, bounded;
4. what the website says — its page/content files, stripped to visible-ish text, bounded.

Read-only: every git call is a query run with optional locks off; nothing is written to any
repository. The one write is the remembered answer, in the project's own Glyph dir. No chat-model
call happens here.
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
import shutil
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from glyph.knowledge.project_facts import ProjectFacts, ask_once
from glyph.procgroup import group_pgid, reap_group
from glyph.tools.base import Tool

FACT_KEY = "website_part"
#: The project's part names when the person answered — a part added since is contradicting evidence.
PARTS_KEY = "website_part.parts"
NONE_OPTION = "none of them — there is no website"
NO_WEBSITE = "this project has no website part"
CORRECTION_HINT = ("if the person names the website part (or says there is none), pass website_part "
                   "with their words")
UNATTENDED_REFUSAL = ("only the person can name the website; in an unattended run it cannot be asked")
CUT_ADVICE = ("do not call anything unmentioned unless you have read the page it would be on — fetch "
              "it with files if needed")
NOTE = ("Judge which shipped items the website does not mention. Name each with its source "
        "(PR/commit). Do not claim a feature exists beyond what the items say. Only draft changes to "
        "the website if the person asks.")

#: At most this many shipped items in one answer, newest first (the plan's bound).
MAX_SHIPPED = 200
#: ~6,000 tokens of website text in the context bill's chars/4 estimate.
MAX_TEXT_CHARS = 24_000
#: ~1,500 tokens from any one file, so no single page (a long post) eats the budget.
MAX_FILE_CHARS = 6_000
GH_TIMEOUT = 20.0
GIT_TIMEOUT = 20.0
#: A walk stops counting after this many files — a scoring sample, not an inventory.
MAX_WALK_FILES = 20_000
#: A page file larger than this is read only up to it.
MAX_READ_BYTES = 256 * 1024

#: Files a website's words live in (page templates, components, content).
PAGE_EXTS = frozenset({".html", ".htm", ".md", ".mdx", ".astro", ".vue", ".svelte", ".tsx", ".jsx",
                       ".php", ".twig", ".erb"})
#: Files that are content wherever they are.
CONTENT_EXTS = frozenset({".html", ".htm", ".md", ".mdx"})
#: Directories whose page files are pages/routes/content in most site layouts.
PAGE_DIRS = frozenset({"pages", "routes", "content", "posts", "blog", "views", "templates", "layouts"})
SKIP_DIRS = frozenset({"node_modules", ".git", "dist", "build", "vendor", ".next", "out"})
#: Media and binaries: not counted either way when judging what a part mostly is.
ASSET_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".ico", ".bmp",
                        ".tif", ".tiff", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp4", ".webm",
                        ".mov", ".mp3", ".wav", ".ogg", ".pdf", ".zip", ".gz", ".map", ".lock"})
#: A repository's own paperwork is in every repository — it says nothing about being a website.
_PAPERWORK = re.compile(r"^(readme|changelog|license|licence|contributing|code_of_conduct|security)\b",
                        re.IGNORECASE)
_SITE_WORDS = frozenset({"site", "website", "web", "www", "landing", "marketing", "homepage"})
_DOMAIN_SUFFIX = re.compile(r"\.(com|net|org|io|dev|app|co|ai|site|online|info|biz|eu|uk|de|dk|se|"
                            r"no|fi|fr|nl|es|it|us|ca|au)$", re.IGNORECASE)
#: Where a site keeps its posts — dated writing, not what the product promises. Read LAST.
POST_DIRS = frozenset({"blog", "blogs", "news", "posts", "post", "articles", "article", "changelog",
                       "changelogs", "docs", "doc", "documentation", "updates", "press", "insights",
                       "stories"})
#: Where a site keeps its building blocks rather than its pages.
PART_DIRS = frozenset({"components", "component", "ui", "lib", "utils", "hooks", "partials",
                       "includes", "shared", "common", "widgets"})
#: Directories that hold a site's pages; a page file directly inside one is a top-level page.
_ROOT_DIRS = frozenset({"src", "app", "pages", "routes", "content", "site", "public", "views",
                        "templates", "www", "web"})
#: The stems of an entry page — index.html, app/page.tsx, home.md, landing.vue, …
_ENTRY_STEM = re.compile(r"^(index|page|home|landing|default)([-_.].*)?$", re.IGNORECASE)
_BLOCK_STEM = re.compile(r"^(layout|header|footer|nav|navbar|sidebar)([-_.].*)?$", re.IGNORECASE)

#: A name never decides alone: derivation needs this share of pages/content — or a domain-suffix
#: name together with SOME content. A name-only candidate is recommended in the question instead.
CONTENT_SHARE = 0.30
#: Room left under the loop's per-result cap for the envelope it wraps a result in.
_ENVELOPE = 300
#: How many file names the note lists when the website text was cut.
_LIST_FILES = 15


# ---- subprocesses ----------------------------------------------------------------------------------

async def _run(argv: list[str], cwd: str, timeout: float) -> tuple[Optional[int], str]:
    """One read-only command: (exit code, stdout), or (None, why) when it could not run or timed out.
    Its own process group, reaped on every way out (docs/harness.md law 7)."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
           "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd or None, env=env, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL,
            start_new_session=True)
    except OSError as e:
        return None, str(e)
    pgid = group_pgid(proc)
    try:
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate()
        return proc.returncode, (out or b"").decode("utf-8", "replace")
    except asyncio.TimeoutError:
        return None, f"timed out after {timeout:.0f}s"
    finally:
        reap_group(pgid)


async def _git(root: str, *args: str) -> Optional[str]:
    code, out = await _run(["git", "-C", root, *args], root, GIT_TIMEOUT)
    return out if code == 0 else None


# ---- 1. which part is the website ------------------------------------------------------------------

def _walk(root: str):
    """(relative path, extension) of the files under `root`, skipping build output, dependencies
    and hidden directories; bounded."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for f in sorted(filenames):
            if f.startswith("."):
                continue
            yield os.path.relpath(os.path.join(dirpath, f), root), os.path.splitext(f)[1].lower()
            n += 1
            if n >= MAX_WALK_FILES:
                return


def _site_like_name(name: str) -> str:
    """Why `name` reads as a website's, or ""."""
    if _DOMAIN_SUFFIX.search(name.strip()):
        return f"a domain suffix ({name})"
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]
    hit = next((w for w in words if w in _SITE_WORDS), "")
    return f"the word '{hit}'" if hit else ""


def score_part(name: str, root: str) -> dict:
    """How much `root` looks like a website: {"score", "share", "named", "domain", "evidence"} —
    its share of page/content files (0..1), plus 1 for a site-like name (used to ORDER candidates;
    whether that decides is `_derive`'s rule)."""
    total = content = 0
    for rel, ext in _walk(root):
        if ext in ASSET_EXTS or _PAPERWORK.match(os.path.basename(rel)):
            continue
        total += 1
        dirs = set(rel.replace("\\", "/").split("/")[:-1])
        if ext in CONTENT_EXTS or (ext in PAGE_EXTS and dirs & PAGE_DIRS):
            content += 1
    share = content / total if total else 0.0
    named = _site_like_name(name)
    evidence = f"{round(share * 100)}% of its files are pages or content ({content} of {total})"
    if named:
        evidence += f"; its name suggests a site: {named}"
    return {"score": round(share + (1.0 if named else 0.0), 3), "share": share, "named": bool(named),
            "domain": bool(_DOMAIN_SUFFIX.search(name.strip())), "evidence": evidence}


def _score_all(parts: list[dict]) -> list[dict]:
    scored = [{"part": p["name"], **score_part(p["name"], p["root_dir"])} for p in parts]
    scored.sort(key=lambda c: -c["score"])            # stable: ties keep the project's part order
    return scored


def _strong(c: dict) -> bool:
    """Content evidence: enough pages — or a domain-suffix name WITH some content. Never a name alone."""
    return c["share"] >= CONTENT_SHARE or (c["domain"] and c["share"] > 0)


def _derive(scored: list[dict]) -> Optional[dict]:
    """The one part the evidence singles out — content evidence, and a score >= 2x the next — or None."""
    if not scored:
        return None
    top = scored[0]
    nxt = scored[1]["score"] if len(scored) > 1 else 0.0
    if _strong(top) and top["score"] >= 2 * nxt:
        return top
    return None


def _match(answer: str, names: list[str]) -> Optional[str]:
    """The part `answer` names — exact, else trimmed and case-insensitive, the "(recommended)" marker
    ignored; "" for no website; None when it names nothing."""
    a = re.sub(r"\s*\(recommended\)\s*$", "", (answer or "").strip(), flags=re.IGNORECASE).strip()
    if a in names:
        return a
    low = a.lower()
    if low in ("none", NONE_OPTION.lower()):
        return ""
    return next((n for n in names if n.strip().lower() == low), None)


def _remember(facts: ProjectFacts, value: str, names: list[str]):
    """Store the person's answer, with the parts it was given against."""
    fact = facts.set(FACT_KEY, value, source="asked")
    facts.set(PARTS_KEY, json.dumps(sorted(names)), source="asked")
    return fact


def _contradicted(facts: ProjectFacts, value: str, names: list[str]) -> bool:
    """Does the code now contradict a remembered answer? The named part is gone, or a part was added
    since it was given (the new one may be the website). A part removed contradicts nothing."""
    if value and value not in names:
        return True
    basis = facts.get(PARTS_KEY)
    try:
        before = set(json.loads(basis.value)) if basis is not None else None
    except (ValueError, TypeError):
        before = None
    return before is not None and bool(set(names) - before)


def _no_website(fact, facts: ProjectFacts) -> dict:
    return {"ok": False, "reason": NO_WEBSITE, "source": facts.describe(fact), "hint": CORRECTION_HINT}


async def _website(parts: list[dict], facts: ProjectFacts, asker) -> dict:
    """{"part", "source"} | {"none": result} | {"undecided": candidates}."""
    names = [p["name"] for p in parts]
    remembered = facts.get(FACT_KEY)
    # Only the person's answers are remembered; a derived one is derived again (M1).
    if (remembered is not None and remembered.source == "asked" and remembered.contested is None
            and not _contradicted(facts, remembered.value, names)):
        if remembered.value == "":
            return {"none": _no_website(remembered, facts)}
        return {"part": remembered.value, "source": facts.describe(remembered)}

    scored = await asyncio.to_thread(_score_all, parts)
    winner = _derive(scored)
    if winner is not None:
        return {"part": winner["part"], "source": f"derived from {winner['evidence']}"}

    options = [c["part"] for c in scored] + [NONE_OPTION]
    fact = await ask_once(
        facts, FACT_KEY,
        "Which of this project's repositories is the website? (I compare what the others shipped "
        "since the website last changed.)",
        options, asker=asker, recommended=scored[0]["part"] if scored else None,
        still_true=lambda v: False)          # decided above: nothing remembered holds
    if fact is None:
        return {"undecided": scored}
    value = _match(fact.value, names)
    if value is None:
        # Not a part (free text, a stand-in reply): never remembered as the person's answer.
        facts.forget(FACT_KEY)
        return {"undecided": scored}
    fact = _remember(facts, value, names)
    if value == "":
        return {"none": _no_website(fact, facts)}
    return {"part": value, "source": facts.describe(fact)}


# ---- 3. what shipped ---------------------------------------------------------------------------------

_GITHUB = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.IGNORECASE)


def _when(stamp: str) -> datetime:
    try:
        d = datetime.fromisoformat(stamp.strip())
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


async def _from_gh(name: str, root: str, since: str) -> Optional[list[dict]]:
    """Merged pull requests since `since`, or None when gh cannot say (absent, not GitHub, failed)."""
    gh = shutil.which("gh")
    if not gh:
        return None
    url = (await _git(root, "remote", "get-url", "origin") or "").strip()
    m = _GITHUB.search(url)
    if not m:
        return None
    code, out = await _run([gh, "pr", "list", "--repo", f"{m.group(1)}/{m.group(2)}",
                            "--state", "merged", "--search", f"merged:>{since}",
                            "--json", "title,number,mergedAt,url", "--limit", str(MAX_SHIPPED + 1)],
                           root, GH_TIMEOUT)
    if code != 0:
        return None
    try:
        rows = json.loads(out)
    except json.JSONDecodeError:
        return None
    if not isinstance(rows, list):
        return None
    return [{"part": name, "kind": "pull request", "title": str(r.get("title") or ""),
             "date": str(r.get("mergedAt") or ""), "number": r.get("number"),
             "url": str(r.get("url") or "")}
            for r in rows if isinstance(r, dict)]


async def _from_git(name: str, root: str, ref: str, since: str, *,
                    merges: bool) -> Optional[list[dict]]:
    """Commits on `ref` since `since` that touch the part's own folder (`-- .`): a part may be one
    folder of a larger repository, and the rest of it is not what this part shipped."""
    args = ["log", ref, f"--since={since}", "--format=%H%x1f%cI%x1f%s"]
    if merges:
        args[1:1] = ["--first-parent", "--merges"]
    out = await _git(root, *args, "--", ".")
    if out is None:
        return None
    items = []
    for line in out.splitlines():
        sha, _, rest = line.partition("\x1f")
        date, _, title = rest.partition("\x1f")
        if sha:
            items.append({"part": name, "kind": "merge" if merges else "commit", "title": title,
                          "date": date, "sha": sha[:12]})
    return items


async def _default_ref(root: str) -> tuple[str, str]:
    """(ref to read, branch name to report): the remote's default branch when `origin/HEAD`
    resolves — what shipped is what reached it — else the checked-out branch."""
    remote = (await _git(root, "rev-parse", "--abbrev-ref", "origin/HEAD") or "").strip()
    if remote and remote != "origin/HEAD":
        return remote, remote
    return "HEAD", (await _git(root, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()


async def _shipped(part: dict, since: str) -> tuple[list[dict], str, str]:
    """(items strictly after `since`, which source they came from, the branch read)."""
    name, root = part["name"], part["root_dir"]
    cutoff = _when(since)
    after = lambda rows: [r for r in rows if _when(r["date"]) > cutoff]   # noqa: E731
    prefix = await _git(root, "rev-parse", "--show-prefix")
    if prefix is None:
        return [], "unreadable: not a git repository, or git failed", ""
    ref, branch = await _default_ref(root)
    note = ""
    prs = None
    if prefix.strip():
        # gh lists a repository's pull requests, not a folder's — they would be the whole repo's.
        note = " (GitHub pull requests not used: this part is a folder inside a repository)"
    else:
        prs = await _from_gh(name, root, since)
        if prs is not None and after(prs):
            return after(prs), "GitHub merged pull requests", branch
        # An empty gh answer is not evidence that nothing shipped: its search answers `[]`, exit 0,
        # for a repository the account cannot see (measured). So git is asked anyway, and says so.
        if prs is not None:
            note = " (GitHub listed no merged pull requests since)"
    merged = await _from_git(name, root, ref, since, merges=True)
    if merged is None:
        return [], "unreadable: not a git repository, or git failed", branch
    if after(merged):
        return after(merged), "merge commits" + note, branch
    plain = await _from_git(name, root, ref, since, merges=False) or []
    return after(plain), "commits" + note, branch


# ---- 4. what the website says -----------------------------------------------------------------------

_BLOCKS = [re.compile(p, re.DOTALL | re.IGNORECASE) for p in (
    r"<!--.*?-->", r"\{/\*.*?\*/\}", r"/\*.*?\*/", r"<script\b.*?</script\s*>", r"<style\b.*?</style\s*>",
    r"<\?.*?\?>", r"<%.*?%>")]
_BRACES = re.compile(r"\{[^{}\n]*\}")
_TAG = re.compile(r"<[A-Za-z/!][^<>]*>", re.DOTALL)
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_CODE_START = re.compile(r"^(import|export|from|const|let|var|function|return|require|module|class|"
                         r"interface|type|namespace|use|if|else|for|while|switch|case|async|await)\b")
_CODE_END = ("{", "(", "[", ";", "=>", "=", "&&", "||")


def strip_to_text(source: str) -> list[str]:
    """A page file's visible-ish lines: markup, `{...}` expressions, scripts/styles and code-shaped
    lines removed. Simple and general on purpose — the model reads the result, not a renderer."""
    text = source
    for rx in _BLOCKS:
        text = rx.sub("\n", text)
    for _ in range(4):
        text = _BRACES.sub(" ", text)
    text = _TAG.sub("\n", text)
    text = _MD_LINK.sub(r"\1", text)
    lines = []
    for raw in html.unescape(text).splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line or _CODE_START.match(line) or line.endswith(_CODE_END):
            continue
        if line.startswith(("}", ")", "]", "//", "*", "#!")) or "=>" in line or "===" in line:
            continue
        if re.match(r"^[\w.$\[\]]+\s*=", line):
            continue
        letters = sum(c.isalpha() or c.isspace() for c in line)
        if sum(c.isalpha() for c in line) < 2 or letters < 0.6 * len(line):
            continue
        lines.append(line)
    return lines


def page_role(rel: str) -> int:
    """Where a page file stands in what the website promises: 0 an entry page (the root index, the
    top-level page of a pages/app directory, home), 1 another page, 2 a building block
    (components, layouts), 3 anything under a blog/news/post-like directory."""
    segs = rel.replace("\\", "/").split("/")
    dirs = [d.lower() for d in segs[:-1]]
    stem = os.path.splitext(segs[-1])[0]
    if set(dirs) & POST_DIRS:
        return 3
    if set(dirs) & PART_DIRS or _BLOCK_STEM.match(stem):
        return 2
    inner = list(dirs)
    while inner and inner[0] in _ROOT_DIRS:
        inner.pop(0)
    if not inner and _ENTRY_STEM.match(stem):
        return 0
    return 1


def page_texts(root: str) -> list[tuple[str, list[str]]]:
    """(relative path, visible-ish lines) of the website's page files, in reading order: page role
    (entry pages first, posts last), then shallow paths first, then larger files."""
    pages = []
    for rel, ext in _walk(root):
        if ext not in PAGE_EXTS or _PAPERWORK.match(os.path.basename(rel)):
            continue
        try:
            with open(os.path.join(root, rel), "rb") as fh:
                body = fh.read(MAX_READ_BYTES).decode("utf-8", "replace")
        except OSError:
            continue
        lines = strip_to_text(body)
        if lines:
            depth = rel.replace("\\", "/").count("/")
            pages.append(((page_role(rel), depth, -sum(len(x) + 1 for x in lines), rel), rel, lines))
    pages.sort(key=lambda p: p[0])
    return [(rel, lines) for _k, rel, lines in pages]


def assemble_text(pages: list[tuple[str, list[str]]], max_chars: int = MAX_TEXT_CHARS) -> dict:
    """The website's words from `pages` in order, deduplicated; at most MAX_FILE_CHARS from one file
    and `max_chars` in all. Says which files were cut short and which were left out."""
    max_chars = min(max_chars, MAX_TEXT_CHARS)
    seen: set[str] = set()
    out: list[str] = []
    files: list[str] = []
    cut_short: list[str] = []
    left_out: list[str] = []
    used = 0
    full = False
    for rel, lines in pages:
        if full:
            left_out.append(rel)
            continue
        own = 0
        whole = True
        for line in lines:
            if line in seen:
                continue
            if used + len(line) + 1 > max_chars:
                full = True
                whole = False
                break
            if own + len(line) + 1 > MAX_FILE_CHARS:
                whole = False
                break
            seen.add(line)
            out.append(line)
            used += len(line) + 1
            own += len(line) + 1
        if own:
            files.append(rel)
            if not whole:
                cut_short.append(rel)
        elif not whole:
            left_out.append(rel)
    text = "\n".join(out)
    return {"files": files, "text": text, "chars": len(text),
            "truncated": bool(cut_short or left_out), "cut_short": cut_short, "left_out": left_out}


def website_text(root: str) -> dict:
    """The website's words at the full budget (see `assemble_text`)."""
    return assemble_text(page_texts(root))


def _names(paths: list[str]) -> str:
    shown = ", ".join(paths[:_LIST_FILES])
    return shown + (f" and {len(paths) - _LIST_FILES} more" if len(paths) > _LIST_FILES else "")


def _note(shipped_total: int, shipped_shown: int, wt: dict) -> str:
    note = NOTE
    if shipped_shown < shipped_total:
        note += (f" Only the newest {shipped_shown} of {shipped_total} shipped items are listed; "
                 "say so rather than treating the rest as unshipped.")
    if wt["truncated"]:
        parts = []
        if wt["left_out"]:
            parts.append(f"left out {_names(wt['left_out'])}")
        if wt["cut_short"]:
            parts.append(f"cut short {_names(wt['cut_short'])}")
        note += (f" The website text was cut to fit this answer ({'; '.join(parts)} — paths under "
                 f"website.root): {CUT_ADVICE}.")
    return note


def _fit(result: dict, pages: list, shipped: list[dict], budget: int) -> dict:
    """Size `result` to `budget` characters of JSON (the loop's per-result cap): shipped items first
    — they are the list to check — then the website text gets what remains."""
    size = lambda r: len(json.dumps(r))                              # noqa: E731
    empty = assemble_text(pages, 0)
    shown = list(shipped)
    while True:
        result.update(shipped=shown, website_text=empty,
                      note=_note(len(shipped), len(shown), empty))
        if size(result) <= budget or not shown:
            break
        over = size(result) - budget
        drop = max(1, over // max(1, len(json.dumps(shown[-1]))))
        shown = shown[:-drop]
    result["truncated"] = result["truncated"] or len(shown) < len(shipped)
    room = budget - size(result)
    for _ in range(8):
        wt = assemble_text(pages, max(0, room))
        result.update(website_text=wt, note=_note(len(shipped), len(shown), wt))
        over = size(result) - budget
        if over <= 0:
            return result
        room -= over + 20
    result.update(website_text=empty, note=_note(len(shipped), len(shown), empty))
    return result


# ---- the whole gathering ----------------------------------------------------------------------------

async def gather_release_gap(parts: list[dict], project_dir: str, *, asker=None,
                             website_part: str | None = None, unattended: bool = False,
                             context_limit: int = 0) -> dict:
    """Everything the release-gap question needs, for `parts` ([{name, root_dir}]).

    `project_dir` is the project's Glyph dir (where the person's answer lives); `asker` the run's
    clarify asker, or None when there is no one to ask. `website_part` is the person's own answer,
    said in the conversation — it overwrites what was remembered (their words are evidence, law 3),
    and is refused in an `unattended` run, where nobody said it. `context_limit` is the run's window:
    the answer is sized to fit under the loop's per-result cap for it."""
    from glyph.agent.loop import result_budget_chars
    parts = [{"name": str(p.get("name") or ""), "root_dir": str(p.get("root_dir") or "")}
             for p in parts if p.get("name") and p.get("root_dir")]
    if len(parts) < 2:
        return {"ok": False, "reason": "the release gap needs at least two parts: a website and "
                                       "something it describes"}
    names = [p["name"] for p in parts]
    facts = ProjectFacts(project_dir)
    said = (website_part or "").strip()
    if said:
        if unattended:
            return {"ok": False, "reason": UNATTENDED_REFUSAL}
        value = _match(said, names)
        if value is None:
            return {"ok": False, "reason": f"{said!r} is not one of this project's parts — name one "
                                           "of `parts`, or 'none' if there is no website",
                    "parts": names}
        _remember(facts, value, names)
    site = await _website(parts, facts, asker)
    if "none" in site:
        return site["none"]
    if "undecided" in site:
        return {"ok": False,
                "reason": "could not decide which part is the website — the evidence does not single "
                          "one out and there was no answer to ask for; ask the person which part it is",
                "candidates": site["undecided"]}
    web = next(p for p in parts if p["name"] == site["part"])
    # The pivot date is read from the same kind of ref as the shipped items: what is published,
    # not a newer branch the checkout happens to sit on — else "last changed" moves past what is live.
    ref, branch = await _default_ref(web["root_dir"])
    since = (await _git(web["root_dir"], "log", "-1", "--format=%cI", ref, "--", ".") or "").strip()
    if not since:
        return {"ok": False, "reason": f"could not read when {web['name']} last changed "
                                       "(not a git repository, or it has no commits)"}

    shipped: list[dict] = []
    sources: list[dict] = []
    for p in parts:
        if p is web:
            continue
        items, source, part_branch = await _shipped(p, since)
        shipped += items
        sources.append({"part": p["name"], "source": source, "branch": part_branch,
                        "count": len(items)})
    shipped.sort(key=lambda s: _when(s["date"]), reverse=True)
    capped = shipped[:MAX_SHIPPED]
    pages = await asyncio.to_thread(page_texts, web["root_dir"])
    result = {
        "ok": True,
        "website": {"part": web["name"], "source": site["source"], "last_changed": since,
                    "branch": branch, "root": web["root_dir"]},
        "shipped": capped,
        "truncated": len(shipped) > MAX_SHIPPED,
        "sources": sources,
        "website_text": {},
        "note": NOTE,
    }
    result = _fit(result, pages, capped, result_budget_chars(context_limit) - _ENVELOPE)
    if len(shipped) > MAX_SHIPPED:
        result["note"] += f" At most {MAX_SHIPPED} items are ever listed."
    return result


class ReleaseGapArgs(BaseModel):
    website_part: Optional[str] = Field(
        default=None,
        description="The part the person says is the website; pass it only when the person names "
                    "it (or 'none' when they say there is no website). It replaces what was "
                    "remembered.")


class ReleaseGapTool(Tool):
    name = "release_gap"
    description = ("What shipped since the website last changed: finds which of the project's "
                   "repositories is the website, when it last changed, the pull requests or commits "
                   "the other repositories shipped since, and the website's own text — so you can say "
                   "which of it the website does not mention yet. Read-only.")
    args_model = ReleaseGapArgs
    # It may ask the person which repository is the website — a question has no deadline. Every
    # command inside it has its own timeout.
    waits_for_human = True

    def __init__(self):
        self.db = None               # wired per run by the engine
        self.project_id = ""
        self.project_dir = ""        # the project's Glyph dir: where the remembered answer lives
        self.asker = None            # the run's clarify asker; None when no one can be asked
        self.unattended = None       # () -> bool: is nobody watching this run?
        self.context_limit = None    # () -> int: the run's window, read when the tool runs

    async def run(self, args: ReleaseGapArgs) -> dict[str, Any]:
        if self.db is None or not self.project_id or not self.project_dir:
            return {"ok": False, "error": "release_gap is not available in this context"}
        parts = await self.db.list_parts(self.project_id)
        try:
            limit = int(self.context_limit()) if self.context_limit else 0
        except Exception:                                   # noqa: BLE001 — unknown: the loop's default
            limit = 0
        return await gather_release_gap(
            parts, self.project_dir, asker=self.asker, website_part=args.website_part,
            unattended=bool(self.unattended and self.unattended()), context_limit=limit)


# ---- public names for the business picture (glyph.business.picture) -----------------------------
# The same functions, under names another module may depend on; the private names stay, and so does
# every behaviour.
default_ref = _default_ref
shipped_since = _shipped
resolve_website = _website
