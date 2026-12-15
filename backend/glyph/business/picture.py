"""Gathering the business picture (knowledge/business_picture.py is the record).

Five legs, each derived from what exists and each recomputed only when its own sources change:

- website — what the website promises: its page headings, each cited at `part/rel:line`. Which
  repository is the website is release gap's rule (the person's remembered answer, else content
  evidence); with one repository, a strong site is both the website and the product.
- product — what the product can do: the README headings of every part that is not the website.
- record — what shipped: merged PRs, else merge commits, else commit subjects, from the last 90 days.
- said — what the person said: remembered answers (project_facts.json) and the quotes behind the
  requirement ledgers.
- web — what the web says: a few deterministic queries (`web_queries`) through the search layer,
  read by the same pass. Searched again weekly or when the website changes. A search no provider
  could run reads `unavailable` with each provider's reason — never "the web had nothing".

The reading pass (`business/extract.py`) is one bounded model call over the sources of the legs that
were recomputed; code keeps a proposed claim only when its quote is really in its source. When it
fails, the deterministic claims (headings, README headings, shipped titles) stay and the legs it fed
read `failed` with the reason.

A change is detected by fingerprints (`inputs_of`) that cost a few `git` queries and a file hash —
never a model call. `ensure_picture` recomputes only the legs whose fingerprint changed, under a
per-project lock so two readers never compute twice.

Read-only toward every repository: each git call is a query with optional locks off. The picture
lives in the project's Glyph dir.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

from glyph.business.extract import KIND_LEG, LabeledText, extract_claims, file_source
from glyph.agent.offclock import bounded
from glyph.knowledge.business_picture import (LEGS, Claim, Leg, Picture, PictureStore, Source,
                                              MAX_QUOTE)
from glyph.knowledge.project_facts import ProjectFacts
from glyph.knowledge.excerpt import MIN_QUOTE, long_enough, visible
from glyph.knowledge.requirements import LedgerStore, normalise
from glyph.tools import release_gap as rg

#: How far back the record reads what shipped.
RECORD_DAYS = 90
MAX_PROMISES = 60
MAX_CAPABILITIES = 60
MAX_SHIPPED = rg.MAX_SHIPPED
#: The web leg is searched again after this long, or when the website changes. The fingerprint
#: carries the ISO week of retrieval, which turns over at most every 7 days.
WEB_TTL_DAYS = 7
#: A leg that failed or could not reach the web is tried again after this long, even with no change.
RETRY_S = 3600
#: At most this many web queries per reading, and this many results for each.
MAX_QUERIES = 3
WEB_RESULTS = 8
#: The newest shipped titles the reading pass sees (capabilities stated in what shipped).
READ_SHIPPED = 40
EXTRACT_TIMEOUT = 600.0
#: The legs the reading pass (a model) feeds; a leg computed with the model is marked with READ.
READ_LEGS = ("website", "product", "web")
READ = "#read"
#: Facts that are Glyph's own bookkeeping, not something the person said.
_INTERNAL_FACT = re.compile(r"^_|\.")

_MD_EXTS = frozenset({".md", ".mdx", ".markdown"})
_MD_HEADING = re.compile(r"^ {0,3}(#{1,3})\s+(.+?)\s*#*\s*$")
_HTML_HEADING = re.compile(r"<(h[1-3]|title)\b[^>]*>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
def quote_at_line(root: str, rel: str, line: int, quote: str, *, span: int = 5) -> bool:
    """Is `quote` (at least MIN_QUOTE characters) written starting on line `line` of `root/rel` —
    on that line, or running on over the next few (`span`), as a reader sees them? Not "anywhere in
    the file": the cited line is what the person would open."""
    q = normalise(quote)
    if len(q) < MIN_QUOTE or line < 1:
        return False
    try:
        path = Path(root, rel).resolve()
        if not str(path).startswith(str(Path(root).resolve())):
            return False
        with open(path, "rb") as fh:
            lines = fh.read(rg.MAX_READ_BYTES).decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    if line > len(lines):
        return False
    seen = [normalise(visible(x)) for x in lines[line - 1:line - 1 + span]]
    raw = normalise(lines[line - 1])
    if q in seen[0] or q in raw:
        return True
    # Running on: the quote must START within the cited line.
    joined = " ".join([seen[0]] + [x for x in seen[1:] if x])
    at = joined.find(q)
    return 0 <= at < len(seen[0])


def headings(text: str, ext: str) -> list[tuple[int, str]]:
    """(line, heading text) of the h1–h3 / `<title>` / markdown `#`–`###` headings in a page file.
    A heading whose text is an expression (`{t('hero')}`) is not text and is skipped; a heading
    that spans lines is cited at its first line with words."""
    out: list[tuple[int, str]] = []
    if ext in _MD_EXTS:
        fenced = False
        for i, raw in enumerate(text.splitlines(), 1):
            if raw.lstrip().startswith(("```", "~~~")):
                fenced = not fenced
                continue
            m = None if fenced else _MD_HEADING.match(raw)
            if m:
                words = visible(m.group(2))
                if words and "{" not in words:
                    out.append((i, words[:MAX_QUOTE]))
    for m in _HTML_HEADING.finditer(text):
        inner = m.group(2)
        start_line = text.count("\n", 0, m.start(2)) + 1
        for off, piece in enumerate(inner.split("\n")):
            words = visible(piece)
            if words:
                if "{" not in piece and "}" not in piece:
                    out.append((start_line + off, words[:MAX_QUOTE]))
                break
    out.sort()
    return out


# ---- the context a picture is gathered from -------------------------------------------------------

@dataclass
class Context:
    project_id: str
    parts: list[dict]
    project_dir: str
    now: datetime
    website: dict = field(default_factory=dict)      # {"part", "root", "source"} or {}
    website_why: str = ""                           # why there is none
    shas: dict = field(default_factory=dict)         # part name -> last commit on its default ref
    llm: object = None                               # the extraction client, or None
    providers: Optional[list] = None                 # the search providers, or None (not wired)
    project_name: str = ""
    picture: Optional[Picture] = None                # the picture being built (legs in LEGS order)


@dataclass
class LegResult:
    status: str
    why: str = ""
    claims: list = field(default_factory=list)
    dropped: int = 0
    texts: list = field(default_factory=list)       # sources for the reading pass (LabeledText)


Gatherer = Callable[[Context], Awaitable[LegResult]]


def _norm_parts(parts) -> list[dict]:
    return [{"name": str(p.get("name") or ""), "root_dir": str(p.get("root_dir") or "")}
            for p in parts or [] if p.get("name") and p.get("root_dir")]


async def picture_parts(db, project_id: str) -> list[dict]:
    """The project's repositories — its parts; with none, its own root dir as one part named after
    the project, so a single-repository project is first-class."""
    parts = _norm_parts(await db.list_parts(project_id))
    if parts:
        return parts
    proj = await db.get_project(project_id) or {}
    root = (proj.get("root_dir") or "").strip()
    return [{"name": proj.get("name") or project_id, "root_dir": root}] if root else []


async def _last_sha(root: str) -> str:
    ref, _branch = await rg.default_ref(root)
    out = await rg._git(root, "log", "-1", "--format=%H", ref, "--", ".")
    return (out or "").strip() or "none"


async def _resolve_site(parts: list[dict], facts: ProjectFacts) -> tuple[dict, str]:
    """({"part", "root", "source"}, "") or ({}, why) — never asks (Task 4 asks at the point of use)."""
    if not parts:
        return {}, "the project has no repository"
    site = await rg.resolve_website(parts, facts, None)
    if "none" in site:
        return {}, f"{site['none']['reason']} ({site['none']['source']})"
    if "undecided" in site:
        cands = site["undecided"]
        if len(parts) == 1:
            c = cands[0]
            return {}, f"{c['part']} does not read as a website: {c['evidence']}"
        detail = "; ".join(f"{c['part']}: {c['evidence']}" for c in cands)
        return {}, f"no repository stands out as the website — {detail}"
    root = next(p["root_dir"] for p in parts if p["name"] == site["part"])
    source = site["source"]
    if source.startswith("derived from "):
        source = "derived: " + source[len("derived from "):]
    if len(parts) == 1:
        source += "; the website and the product are one repository"
    return {"part": site["part"], "root": root, "source": source}, ""


async def build_context(project_id: str, parts, project_dir: str, *, now=None) -> Context:
    parts = _norm_parts(parts)
    now = now or datetime.now(timezone.utc)
    ctx = Context(project_id=project_id, parts=parts, project_dir=project_dir, now=now)
    ctx.website, ctx.website_why = await _resolve_site(parts, ProjectFacts(project_dir))
    for p in parts:
        ctx.shas[p["name"]] = await _last_sha(p["root_dir"])
    return ctx


def _said_files(project_dir: str) -> list[Path]:
    base = Path(project_dir)
    files = [base / "project_facts.json"]
    req = base / "requirements"
    if req.is_dir():
        files += sorted(req.glob("*.json"))
    return files


def inputs_of(ctx: Context) -> dict[str, str]:
    """Each leg's fingerprint: what it was computed from. Cheap — the shas are already read."""
    joined = ",".join(f"{p['name']}@{ctx.shas.get(p['name'], 'none')}" for p in ctx.parts)
    if ctx.website:
        site = f"{ctx.website['part']}@{ctx.shas.get(ctx.website['part'], 'none')}|{ctx.website['source']}"
    else:
        site = f"none:{ctx.website_why}|{joined}"
    h = hashlib.sha1()
    for f in _said_files(ctx.project_dir):
        h.update(f.name.encode())
        try:
            h.update(f.read_bytes())
        except OSError:
            h.update(b"<absent>")
    year, week, _ = ctx.now.isocalendar()
    return {
        "website": site,
        "product": f"site={ctx.website.get('part', '')}|{joined}",
        "record": joined,
        "said": h.hexdigest(),
        "web": f"{site}|{year}-W{week:02d}",
    }


# ---- the legs -------------------------------------------------------------------------------------

def _read(root: str, rel: str) -> str:
    try:
        with open(os.path.join(root, rel), "rb") as fh:
            return fh.read(rg.MAX_READ_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""


def _short(n: int, what: str) -> str:
    """Said when headings or titles were too short to stand as a claim (MIN_QUOTE characters)."""
    return (f"{n} {what}{'' if n == 1 else 's'} under {MIN_QUOTE} characters left out — too short "
            "to stand as a claim" if n else "")


def _page_headings(part: str, root: str) -> tuple[list[Claim], int, list[LabeledText], int]:
    """(promise claims in page-role order, deduplicated; pages read; the pages as sources for
    the reading pass, bounded like release gap's website text; headings too short to be a claim)."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    claims: list[Claim] = []
    seen: set[str] = set()
    pages = rg.page_texts(root)
    texts: list[LabeledText] = []
    short = 0
    budget = rg.MAX_TEXT_CHARS
    for rel, lines in pages:
        body = "\n".join(lines)[:rg.MAX_FILE_CHARS]
        if budget > 0 and body:
            texts.append(file_source("page", part, root, rel, body[:budget], today))
            budget -= len(body)
        for line, words in headings(_read(root, rel), os.path.splitext(rel)[1].lower()):
            key = normalise(words)
            if key in seen:
                continue
            seen.add(key)
            if not long_enough(words):
                short += 1
                continue
            claims.append(Claim.make("promise", [Source("page", f"{part}/{rel}:{line}", words, today)]))
    return claims, len(pages), texts, short


async def gather_website(ctx: Context) -> LegResult:
    if not ctx.website:
        return LegResult("none", ctx.website_why or "no website")
    part, root = ctx.website["part"], ctx.website["root"]
    claims, pages, texts, short = await asyncio.to_thread(_page_headings, part, root)
    if not claims and not (ctx.llm is not None and texts):
        return LegResult("none", _join(f"{part}'s {pages} page files have no headings to read",
                                       _short(short, "heading")))
    why = _short(short, "heading")
    if len(claims) > MAX_PROMISES:
        why = _join(f"the first {MAX_PROMISES} of {len(claims)} headings, entry pages first", why)
        claims = claims[:MAX_PROMISES]
    return LegResult("ok", why, claims, texts=texts)


_README = re.compile(r"^readme(\.(md|markdown|mdx|txt))?$", re.IGNORECASE)


def _readme_claims(part: str, root: str) -> tuple[list[Claim], list[LabeledText], int]:
    try:
        names = sorted(n for n in os.listdir(root) if _README.match(n))
    except OSError:
        return [], [], 0
    short = 0
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out: list[Claim] = []
    texts: list[LabeledText] = []
    for name in names:
        body = _read(root, name)
        for line, words in headings(body, ".md"):
            if not long_enough(words):
                short += 1
                continue
            out.append(Claim.make("capability", [Source("readme", f"{part}/{name}:{line}", words, today)]))
        if body.strip():
            texts.append(file_source("readme", part, root, name, body[:rg.MAX_FILE_CHARS], today))
    return out, texts, short


def _product_parts(ctx: Context) -> list[dict]:
    if ctx.website and len(ctx.parts) == 1:
        return list(ctx.parts)
    return [p for p in ctx.parts if p["name"] != ctx.website.get("part")]


async def gather_product(ctx: Context) -> LegResult:
    parts = _product_parts(ctx)
    if not parts:
        return LegResult("none", "every repository is the website; there is no separate product")
    claims: list[Claim] = []
    texts: list[LabeledText] = []
    short = 0
    for p in parts:
        got, read, n = await asyncio.to_thread(_readme_claims, p["name"], p["root_dir"])
        claims += got
        texts += read
        short += n
    if ctx.llm is not None:
        texts += await _shipped_texts(ctx, parts)
    if not claims and not (ctx.llm is not None and texts):
        names = ", ".join(p["name"] for p in parts)
        return LegResult("none", _join(f"no README with headings in: {names}",
                                       _short(short, "README heading")))
    why = _short(short, "README heading")
    if len(claims) > MAX_CAPABILITIES:
        why = _join(f"the first {MAX_CAPABILITIES} of {len(claims)} README headings", why)
        claims = claims[:MAX_CAPABILITIES]
    return LegResult("ok", why, claims, texts=texts)


async def _shipped_texts(ctx: Context, parts: list[dict]) -> list[LabeledText]:
    """The newest shipped titles of the product's parts, as sources a capability may quote."""
    since = (ctx.now - timedelta(days=RECORD_DAYS)).isoformat()
    items: list[dict] = []
    for p in parts:
        got, _source, _branch = await rg.shipped_since(p, since)
        items += got
    items.sort(key=lambda s: rg._when(s["date"]), reverse=True)
    out = []
    for c in (_shipped_claim(i) for i in items[:READ_SHIPPED]):
        if c is not None:
            s = c.sources[0]
            out.append(LabeledText(kind=s.kind, ref=s.ref, text=s.quote, at=s.at))
    return out


def _shipped_claim(item: dict) -> Optional[Claim]:
    """The item's own title as a claim — None when there is none, or it is too short to stand as one."""
    title = " ".join((item.get("title") or "").split())
    if not long_enough(title):
        return None
    at = (item.get("date") or "")[:10]
    if item.get("kind") == "pull request":
        ref = item.get("url") or f"{item['part']}#{item.get('number')}"
        src = Source("pr", ref, title[:MAX_QUOTE], at)
    else:
        src = Source("commit", f"{item['part']}@{(item.get('sha') or '')[:7]}", title[:MAX_QUOTE], at)
    return Claim.make("shipped", [src])


async def gather_record(ctx: Context) -> LegResult:
    if not ctx.parts:
        return LegResult("none", "the project has no repository")
    since = (ctx.now - timedelta(days=RECORD_DAYS)).isoformat()
    items: list[dict] = []
    notes: list[str] = []
    unreadable = 0
    for p in ctx.parts:
        got, source, _branch = await rg.shipped_since(p, since)
        if source.startswith("unreadable"):
            unreadable += 1
            notes.append(f"{p['name']}: {source}")
            continue
        items += got
        if not got:
            notes.append(f"{p['name']}: nothing in the last {RECORD_DAYS} days ({source})")
    if unreadable == len(ctx.parts):
        return LegResult("failed", "; ".join(notes))
    items.sort(key=lambda s: rg._when(s["date"]), reverse=True)
    claims = [c for c in (_shipped_claim(i) for i in items) if c is not None]
    if len(claims) < len(items):
        notes.append(_short(len(items) - len(claims), "title"))
    if len(claims) > MAX_SHIPPED:
        notes.insert(0, f"the newest {MAX_SHIPPED} of {len(claims)} shipped items")
        claims = claims[:MAX_SHIPPED]
    if not claims:
        return LegResult("none", "; ".join(notes) or f"nothing shipped in the last {RECORD_DAYS} days")
    return LegResult("ok", "; ".join(notes), claims)


def _said_claims(project_dir: str) -> list[Claim]:
    out: list[Claim] = []
    facts = ProjectFacts(project_dir)
    for key, d in sorted(facts._load().items()):
        if _INTERNAL_FACT.search(key) or not isinstance(d, dict):
            continue
        fact = facts._fact_from_dict(key, d)
        if fact is None or not fact.value.strip() or fact.source.startswith("derived:"):
            continue
        # The person's own words, kept whatever their length (they are an answer, not a claim
        # derived from a source) — and marked when evidence contradicts them.
        out.append(Claim.make("answer", [Source("fact", key, fact.value[:MAX_QUOTE], fact.at)],
                              contested=fact.contested))
    req = Path(project_dir) / "requirements"
    if req.is_dir():
        store = LedgerStore(project_dir)
        for f in sorted(req.glob("*.json")):
            at = datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d")
            for r in store.load(f.stem).requirements:
                quote = (r.quote or "").strip()
                if r.status != "active" or not quote:
                    continue
                out.append(Claim.make("requirement",
                                      [Source("requirement", f"{f.stem}#{r.id}", quote[:MAX_QUOTE], at)]))
    return out


async def gather_said(ctx: Context) -> LegResult:
    claims = await asyncio.to_thread(_said_claims, ctx.project_dir)
    if not claims:
        return LegResult("none", "nothing said yet: no remembered answer and no requirement quote")
    return LegResult("ok", "", claims)


_TITLE = re.compile(r"<title\b[^>]*>(.*?)</title\s*>", re.IGNORECASE | re.DOTALL)
_SEPARATOR = re.compile(r"\s+[|\-–—·:]\s+|\s*[|·]\s*")


def _site_name(pic: Picture) -> str:
    """The website's `<title>` up to its first separator, else its first h1 — read from the files
    its promise claims cite, entry pages first."""
    root = pic.website.get("root") or ""
    promises = pic.claims_of("website")
    files: list[str] = []
    for c in promises:
        rel = c.sources[0].ref.split("/", 1)[-1].rsplit(":", 1)[0]
        if rel not in files:
            files.append(rel)
    for rel in files[:5]:
        m = _TITLE.search(_read(root, rel)) if root else None
        if m:
            name = _SEPARATOR.split(visible(m.group(1)))[0].strip()
            if name:
                return name
    for rel in files[:5]:
        body = _read(root, rel) if root else ""
        m = re.search(r"<h1\b[^>]*>(.*?)</h1\s*>", body, re.IGNORECASE | re.DOTALL)
        if m and visible(m.group(1)) and "{" not in m.group(1):
            return visible(m.group(1))
        m = re.search(r"^ {0,3}#\s+(.+)$", body, re.MULTILINE) if rel.endswith((".md", ".mdx")) else None
        if m and visible(m.group(1)):
            return visible(m.group(1))
    return ""


def web_queries(pic: Picture, *, project_name: str = "") -> list[str]:
    """At most three queries, derived in code from the site — never from a model: the product's
    name, "<name> alternatives", and the first promise heading that is not the name itself."""
    name = _site_name(pic) if pic.website else ""
    name = name or (project_name or "").strip()
    out: list[str] = []
    if name:
        out += [name, f"{name} alternatives"]
    for c in pic.claims_of("website"):
        heading = c.sources[0].quote.strip()
        if heading and normalise(heading) not in {normalise(q) for q in out} \
                and normalise(name) not in normalise(heading):
            out.append(heading)
            break
    return out[:MAX_QUERIES]


async def gather_web(ctx: Context) -> LegResult:
    if ctx.providers is None:
        return LegResult("not_run", "web search is not wired for this reading")
    if ctx.llm is None:
        return LegResult("not_run", "no model was available to read search results, so the web "
                                    "was not searched")
    if not ctx.providers:
        return LegResult("unavailable", "no web search is configured — choose a search provider in "
                                        "Settings")
    from glyph.search import search
    queries = web_queries(ctx.picture or Picture(project_id=ctx.project_id),
                          project_name=ctx.project_name)
    if not queries:
        return LegResult("none", "nothing to search for: no website title, heading or project name")
    today = ctx.now.strftime("%Y-%m-%d")
    refused: dict[str, str] = {}
    answered: list[str] = []
    empty: list[str] = []
    hits: dict[str, dict] = {}
    for q in queries:
        reasons: dict = {}
        results, used, unavailable = await search(q, WEB_RESULTS, 1, ctx.providers, reasons=reasons)
        for name in unavailable:
            refused.setdefault(name, str(reasons.get(name) or "did not answer"))
        if not used:
            continue
        answered.append(q)
        if not results:
            empty.append(q)
        for r in results:
            if r.get("url") and r["url"] not in hits:
                hits[r["url"]] = r
    if not answered:
        # NOT an empty web: nobody could search it. Name who refused and why.
        return LegResult("unavailable", "; ".join(f"{n}: {r}" for n, r in refused.items())
                         or "no search provider answered")
    notes = []
    if empty:
        notes.append("the web had nothing for: " + "; ".join(empty))
    if refused:
        notes.append("not answered by " + "; ".join(f"{n}: {r}" for n, r in refused.items()))
    texts = [LabeledText(kind="web", ref=url, text=f"{r.get('title', '')}\n{r.get('content', '')}".strip(),
                         at=today) for url, r in hits.items()]
    if hits:
        notes.insert(0, f"{len(hits)} results for: " + "; ".join(q for q in answered if q not in empty))
    return LegResult("ok", "; ".join(notes), [], texts=texts)


DEFAULT: dict[str, Gatherer] = {"website": gather_website, "product": gather_product,
                                "record": gather_record, "said": gather_said, "web": gather_web}


# ---- ensure ---------------------------------------------------------------------------------------

_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def _lock(project_id: str) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), project_id)
    lock = _LOCKS.get(key)
    if lock is None:
        lock = _LOCKS[key] = asyncio.Lock()
    return lock


def _can_read(ctx: Context, leg: str) -> bool:
    """Could this reading feed `leg` from a model (and, for the web, a search)?"""
    if leg == "web":
        return ctx.llm is not None and ctx.providers is not None
    return leg in READ_LEGS and ctx.llm is not None


def _age_s(stamp: str, now: datetime) -> float:
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return float("inf")
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (now - then).total_seconds()


def _stale(stored: Optional[Picture], fps: dict[str, str], ctx: Context) -> list[str]:
    """The legs to recompute. A leg is fresh when its sources are unchanged — and, for a leg a
    model reads, when it was read (a picture computed without a model is refreshed once one is
    there; a caller without one is served the read picture as it is). A leg that failed (any leg)
    or could not reach the web is tried again after RETRY_S."""
    if stored is None:
        return list(LEGS)
    out = []
    for leg in LEGS:
        have = stored.legs.get(leg)
        if have is None:
            out.append(leg)
            continue
        fp = fps[leg]
        fresh = have.inputs == fp + READ or (have.inputs == fp and not _can_read(ctx, leg))
        if leg == "web" and not _can_read(ctx, leg) and have.inputs.endswith(READ):
            # A reader that cannot search keeps the web as it was last searched — it could only
            # replace it with "not run" and wipe the week's claims.
            fresh = True
        retry = (have.status == "failed" or (have.status == "unavailable" and _can_read(ctx, leg)))
        if fresh and retry and _age_s(have.computed_at, ctx.now) >= RETRY_S:
            fresh = False
        if not fresh:
            out.append(leg)
    return out


async def is_stale(project_id: str, parts, project_dir: str, *, now=None,
                   llm_for_extraction=None, providers=None) -> bool:
    """Would reading the picture now (with these means) recompute anything?"""
    ctx = await build_context(project_id, parts, project_dir, now=now)
    ctx.llm, ctx.providers = llm_for_extraction, providers
    return bool(_stale(PictureStore(project_dir).load(), inputs_of(ctx), ctx))


async def ensure_picture(project_id: str, parts, project_dir: str, *,
                         gatherers: dict[str, Gatherer] | None = None, now=None,
                         llm_for_extraction=None, providers=None, project_name: str = "",
                         extract_timeout: float = EXTRACT_TIMEOUT) -> Picture:
    """The stored picture, with every leg whose sources changed recomputed, saved and returned.

    `llm_for_extraction` is a client of its own with thinking off (None: no reading pass — the
    deterministic claims only); `providers` the search layer's providers (None: the web is not
    searched). Neither is ever called for a leg whose sources did not change."""
    gatherers = gatherers or DEFAULT
    async with _lock(project_id):
        store = PictureStore(project_dir)
        stored = store.load()
        ctx = await build_context(project_id, parts, project_dir, now=now)
        ctx.llm, ctx.providers, ctx.project_name = llm_for_extraction, providers, project_name
        fps = inputs_of(ctx)
        todo = _stale(stored, fps, ctx)
        pic = stored or Picture(project_id=project_id)
        pic.project_id = project_id
        pic.website = dict(ctx.website)
        pic.open_questions = ProjectFacts(project_dir).open_questions()
        ctx.picture = pic
        if not todo:
            return pic
        stamp = ctx.now.replace(microsecond=0).isoformat()
        texts: list[LabeledText] = []
        for leg in todo:
            res = await gatherers[leg](ctx)
            pic.claims = [c for c in pic.claims if c.leg != leg] + list(res.claims)
            mark = READ if _can_read(ctx, leg) else ""
            pic.legs[leg] = Leg(status=res.status, why=res.why, inputs=fps[leg] + mark,
                                computed_at=stamp)
            pic.dropped[leg] = int(res.dropped)
            texts += list(res.texts)
        if ctx.llm is not None and texts:
            await _read_pass(pic, ctx, texts, extract_timeout)
        pic.legs = {k: pic.legs[k] for k in LEGS if k in pic.legs}
        store.save(pic)
        return pic


def _join(*parts: str) -> str:
    return "; ".join(p for p in parts if p)


async def _read_pass(pic: Picture, ctx: Context, texts: list[LabeledText], timeout: float) -> None:
    """One bounded reading of the recomputed legs' sources; the claims whose quotes check out are
    added to their legs, the rest counted. A failure marks the legs it fed `failed`, with the reason,
    and keeps every deterministic claim."""
    fed = sorted({KIND_LEG.get(t.kind, "website") for t in texts})
    ex = await extract_claims(ctx.llm, texts, timeout=timeout)
    if ex.failed:
        for leg in fed:
            have = pic.legs.get(leg)
            if have is None:
                continue
            kept = len(pic.claims_of(leg))
            what = (f"{sum(1 for t in texts if t.kind == 'web')} search results were not read"
                    if leg == "web" else f"{kept} claims from headings and titles kept")
            pic.legs[leg] = Leg("failed", _join(ex.failed, what, have.why), have.inputs,
                                have.computed_at)
        return
    known = {c.id for c in pic.claims}
    for c in ex.claims:
        if c.id not in known:
            known.add(c.id)
            pic.claims.append(c)
    for leg, n in ex.dropped.items():
        pic.dropped[leg] = pic.dropped.get(leg, 0) + int(n)
    for leg, n in (ex.omitted or {}).items():
        have = pic.legs.get(leg)
        if have is not None and n:
            have.why = _join(have.why, f"{n} sources did not fit the reading and were not read")


async def ensure_bounded(project_id: str, parts, project_dir: str, *, timeout: float = 900.0,
                         **kw) -> Picture:
    """`ensure_picture` under a wall-clock bound, for callers outside a run (the server). Whatever
    goes wrong lands on the picture as `failed` legs with the reason — never as an exception: the
    stored claims stay, and each leg that was due is marked with what happened."""
    try:
        async with bounded(timeout):         # not counting a wait at the video gate
            return await ensure_picture(project_id, parts, project_dir, **kw)
    except (asyncio.TimeoutError, TimeoutError):
        reason = f"reading the picture timed out after {timeout:.0f}s"
    except Exception as exc:                                  # noqa: BLE001 — a bug must not 500 a read
        reason = f"reading the picture failed ({type(exc).__name__}: {str(exc)[:200]})"
    store = PictureStore(project_dir)
    pic = store.load() or Picture(project_id=project_id)
    now = kw.get("now") or datetime.now(timezone.utc)
    stamp = now.replace(microsecond=0).isoformat()
    due: list[str] = list(LEGS)
    fps: dict[str, str] = {}
    try:
        async with asyncio.timeout(60):
            ctx = await build_context(project_id, parts, project_dir, now=now)
        ctx.llm, ctx.providers = kw.get("llm_for_extraction"), kw.get("providers")
        fps = inputs_of(ctx)
        due = _stale(pic if pic.legs else None, fps, ctx)
        marks = {leg: (READ if _can_read(ctx, leg) else "") for leg in LEGS}
    except Exception:                                         # noqa: BLE001
        marks = {leg: "" for leg in LEGS}
    for leg in due:
        have = pic.legs.get(leg)
        inputs = (fps[leg] + marks[leg]) if leg in fps else (have.inputs if have else "")
        pic.legs[leg] = Leg("failed", _join(reason, "the claims shown are from the last reading"
                                             if pic.claims_of(leg) else ""), inputs, stamp)
    pic.legs = {k: pic.legs[k] for k in LEGS if k in pic.legs}
    try:
        store.save(pic)
    except OSError:
        pass
    return pic
