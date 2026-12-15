"""A rejection is remembered by its meaning, not its wording.

A proposal's identity is an exact hash of its fields (tools/propose_improvements.py `_pid`), so an
idea the person dismissed came back the next night as "Memoise price computation" instead of "Cache
the pricing lookups" — a new id, a new card, the same question asked again. This compares what an
item SAYS with every dismissed proposal of the project.

Meaning is the cosine of local embeddings (the multilingual model `documents/embed.py` loads —
never a chat model). When the embedder is unavailable — not downloaded yet, offline,
missing package, too slow — the comparison falls back to word overlap, the same crude signature
`ProposalStore.replace_area` already de-duplicates titles with, and the result says which method
decided. Layer-pure: nothing here reaches the engine or the network."""
from __future__ import annotations

import asyncio
import hashlib
import weakref
from typing import Callable

import numpy as np

from glyph.knowledge.improve import Proposal, ProposalStore, _title_sig

#: Cosine at or above this reads as "the same idea". The plan's figure — NOT yet measured against
#: the real model on real rejected pairs; a caller can pass its own `threshold`.
MEANING_THRESHOLD = 0.82
#: Jaccard over content words — the threshold `_sig_similar` uses for near-duplicate titles.
WORDS_THRESHOLD = 0.6

Embed = Callable[[list[str]], list]


def proposal_text(title: str, planned_change: str, area: str = "") -> str:
    """The text a proposal is compared by: what it is called and what it would change, and where.
    The rationale is left out on purpose — it argues FOR the idea and would drift a rewording's
    meaning towards whatever case the model makes this time."""
    head = f"{area.strip()}: {title.strip()}" if (area or "").strip() else (title or "").strip()
    change = (planned_change or "").strip()
    return f"{head}\n{change}" if change else head


def _text_of(p: Proposal) -> str:
    return proposal_text(p.title or "", p.planned_change or "", p.area or "")


def _key(p: Proposal, text: str) -> tuple[str, str]:
    return (p.id, hashlib.sha1(text.encode("utf-8")).hexdigest())


def _unit(v) -> np.ndarray:
    a = np.asarray(v, dtype=np.float32).ravel()
    n = float(np.linalg.norm(a))
    return a / n if n > 0 else a


def _by_meaning(text: str, dismissed: list[Proposal], embed: Embed,
                cache: dict | None) -> list[tuple[Proposal, float]]:
    """Cosine of `text` against each dismissed proposal. Raises whatever `embed` raises."""
    texts = [_text_of(p) for p in dismissed]
    keys = [_key(p, t) for p, t in zip(dismissed, texts)]
    store = cache if cache is not None else {}
    missing = [i for i, k in enumerate(keys) if k not in store]
    vecs = embed([text] + [texts[i] for i in missing])
    if len(vecs) != 1 + len(missing):
        raise ValueError(f"embedder returned {len(vecs)} vectors for {1 + len(missing)} texts")
    for i, v in zip(missing, vecs[1:]):
        store[keys[i]] = _unit(v)
    if cache is not None:
        # Keep only what is still dismissed: a proposal un-dismissed or re-titled is not a
        # rejection any more, and nothing else would ever evict it.
        for stale in set(cache) - set(keys):
            cache.pop(stale, None)
    q = _unit(vecs[0])
    return [(p, float(np.dot(q, store[k]))) for p, k in zip(dismissed, keys)]


def _by_words(text: str, dismissed: list[Proposal]) -> list[tuple[Proposal, float]]:
    a = _title_sig(text)
    out = []
    for p in dismissed:
        b = _title_sig(_text_of(p))
        union = len(a | b)
        out.append((p, len(a & b) / union if union else 0.0))
    return out


def similar_rejection(text: str, dismissed: list[Proposal], *, embed: Embed | None = None,
                      threshold: float = MEANING_THRESHOLD,
                      fallback_threshold: float = WORDS_THRESHOLD,
                      cache: dict | None = None) -> tuple[Proposal, float, str] | None:
    """The dismissed proposal `text` most resembles, if it resembles one closely enough:
    `(proposal, score, method)` with method "meaning" (cosine of embeddings) or "words" (Jaccard
    over content words). None when nothing matches.

    `embed` is a callable `list[str] -> list[vector]`; None, or one that raises, means "words".
    `cache` (optional, caller-owned) keeps the dismissed proposals' vectors between calls, keyed
    by proposal id + text hash — pass one cache per project AND embedder."""
    if not dismissed:
        return None
    scored: list[tuple[Proposal, float]] | None = None
    method = "meaning"
    limit = threshold
    if embed is not None:
        try:
            scored = _by_meaning(text, dismissed, embed, cache)
        except Exception:
            scored = None
    if scored is None:
        scored, method, limit = _by_words(text, dismissed), "words", fallback_threshold
    best, score = max(scored, key=lambda ps: ps[1])
    return (best, score, method) if score >= limit else None


def refusal(p: Proposal) -> str:
    """What the model is told when an item matches a rejection — the date and the person's reason
    when they are known, so it knows what new evidence would have to answer."""
    when = f" on {p.dismissed_at[:10]}" if (p.dismissed_at or "")[:10] else ""
    reason = (p.dismissed_reason or "").strip().rstrip(".").strip()
    why = f": {reason}" if reason else ""
    return (f'the person rejected a proposal like this{when} ("{p.title}"){why}. Do not propose it '
            f"again unless you have new evidence that answers that reason — then say what changed "
            f"in the rationale.")


#: Vectors of dismissed proposals, per embedder and per project, kept between calls: recomputing a
#: few dozen short texts is cheap, but not on every item of every call. Weakly keyed on the
#: embedder, so a replaced (or a test's fake) embedder takes its vectors with it.
_EMBED_CACHES: "weakref.WeakKeyDictionary[object, dict[str, dict]]" = weakref.WeakKeyDictionary()


def _embed_cache(embedder, project_key: str) -> dict | None:
    try:
        per_project = _EMBED_CACHES.setdefault(embedder, {})
    except TypeError:          # not weak-referenceable: go without a cache rather than fail
        return None
    return per_project.setdefault(project_key, {})


async def _similar(texts: list[str], dismissed: list[Proposal], embedder, project_key: str,
                   timeout: float) -> list[tuple[Proposal, float, str] | None]:
    if not texts:
        return []
    embed = getattr(embedder, "embed", None) if embedder is not None else None
    if embed is not None:
        cache = _embed_cache(embedder, project_key)

        def _all() -> list:
            return [similar_rejection(t, dismissed, embed=embed, cache=cache) for t in texts]
        try:
            async with asyncio.timeout(timeout):
                return await asyncio.to_thread(_all)
        except Exception:    # too slow, or anything the thread raised: fall back, never fail
            pass
    return [similar_rejection(t, dismissed, embed=None) for t in texts]


async def match_dismissed(project_dir: str, texts: list[str], ids: list[str], embedder,
                          timeout: float) -> list[tuple[Proposal, float, str] | None]:
    """For each item (its text and its id), the dismissed proposal of the project it restates:
    `(proposal, score, method)` or None. The same id IS the same proposal — refused as such
    ("id", 1.0) before any comparison, since a reworded planned_change under the same title can
    fall below the similarity threshold. Otherwise by meaning when the embedder answers within
    `timeout` seconds, by word overlap when it cannot. Shared by every write path that proposes
    (propose_improvements, file_ideas), so a rejection means the same wherever an idea comes from."""
    dismissed = [p for p in ProposalStore(project_dir).load() if p.status == "dismissed"]
    if not dismissed or not texts:
        return [None] * len(texts)
    by_id = {p.id: p for p in dismissed}
    out: list[tuple[Proposal, float, str] | None] = [
        (by_id[i], 1.0, "id") if i in by_id else None for i in ids]
    todo = [n for n, m in enumerate(out) if m is None]
    for n, match in zip(todo, await _similar([texts[n] for n in todo], dismissed, embedder,
                                             project_dir, timeout)):
        out[n] = match
    return out
