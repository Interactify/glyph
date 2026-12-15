"""File-based knowledge store — the durable layer of Glyph's self-improvement.

Two tiers, each a directory:
  <dir>/skills/<slug>/SKILL.md   one reusable procedure (frontmatter + body)
  <dir>/MEMORY.md                durable facts, one per markdown bullet

Everything is plain markdown so the user (or the agent) can read and edit it by
hand — the "real employee" ethos, and the basis for the later skills browser.
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from glyph.knowledge.models import Skill, Tier


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "skill"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        try:
            d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def _skill_md(name: str, description: str, body: str, origin: str, created: str, last_used: str) -> str:
    return (
        f"---\nname: {name}\ndescription: {description}\n"
        f"origin: {origin}\ncreated: {created}\nlast_used: {last_used}\n---\n\n{body}\n"
    )


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """Minimal frontmatter parser: leading --- block of key: value, then body."""
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: dict = {}
    for line in parts[1].strip().splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    return meta, parts[2].lstrip("\n")


#: Most specific first — a project fact outranks one the employee carries everywhere.
_CONTEXT_TIERS = ("project", "employee", "global")
#: How much of the prompt durable memory may take before it starts crowding out the task — the
#: floor, sized for a small window. A larger budget gets `memory_chars(budget)`.
MAX_CONTEXT_CHARS = 1400
#: Durable memory's share of a model's budget (agent/context_budget.py). Measured 2026-10-22: one
#: project's 19 facts (6,950 characters) got 1,400 of a 300k-token budget, so 3 reached the prompt and
#: the person's own rules never did. 2% of 300k is 24,000 characters.
MEMORY_SHARE = 0.02


def memory_chars(budget: int) -> int:
    """The characters durable memory may take in a prompt under `budget` tokens (~4 chars a token),
    never below the small-window floor."""
    return max(MAX_CONTEXT_CHARS, int(int(budget or 0) * 4 * MEMORY_SHARE))


def _norm_fact(text: str) -> str:
    """Normalise a memory fact for duplicate detection: collapse whitespace + casefold."""
    return " ".join(text.split()).casefold()


# Function words carry no signal when comparing two facts. Negations ("not", "never") and
# modals ("must", "always") are deliberately NOT in here — dropping them would let
# "always run the tests" and "never run the tests" collapse into one.
_STOPWORDS = frozenset(
    "a an the this that these those it its is are was were be been being to of in on for "
    "and or with as at by from also any all there their them they you your we our i".split()
)


def _fact_tokens(text: str) -> set[str]:
    """Content words of a fact, keeping the shapes that identify it (paths, versions, flags)."""
    raw = re.split(r"[^a-z0-9._/@+-]+", text.casefold())
    return {t for t in (w.strip("._-/") for w in raw) if t and t not in _STOPWORDS}


def _same_fact(a: str, b: str) -> bool:
    """True when two facts say the same thing — the same lesson in different words.

    Every improve run that hit the same wall saved its own phrasing of it, so exact-match
    dedup let one lesson pile up twenty times over. Two tests:
      overlap   — most of the content words are shared (a re-wording)
      contained — one fact's words are nearly a subset of the other's (a richer retelling)
    The containment test needs enough words on the short side to mean anything, otherwise a
    terse rule would be swallowed by any long fact that happens to mention its words.
    """
    ta, tb = _fact_tokens(a), _fact_tokens(b)
    if not ta or not tb:
        return False
    shared = len(ta & tb)
    if shared / len(ta | tb) >= 0.45:
        return True
    return min(len(ta), len(tb)) >= 5 and shared / min(len(ta), len(tb)) >= 0.6


class KnowledgeStore:
    def __init__(self, global_dir: str, project_dir: str, employee_dir: str | None = None):
        self._dirs: dict[Tier, Path] = {
            "global": Path(global_dir),
            "project": Path(project_dir),
        }
        if employee_dir:
            self._dirs["employee"] = Path(employee_dir)

    @property
    def project_dir(self) -> Path:
        return self._dirs["project"]

    # ---- the project memory switch ------------------------------------------
    # A marker file in Glyph's own project directory rather than a database column: this store is
    # built synchronously at every call site, and a file it reads itself makes each of them honour
    # the switch. Off means Glyph neither uses nor saves this project's facts; they are kept, and
    # the person can still edit them (`by_person`), so turning it back on restores them.
    @property
    def _memory_off_marker(self) -> Path:
        return self._dirs["project"] / "memory.off"

    @property
    def project_memory_enabled(self) -> bool:
        return not self._memory_off_marker.exists()

    def set_project_memory(self, enabled: bool) -> None:
        if enabled:
            self._memory_off_marker.unlink(missing_ok=True)
        else:
            self._memory_off_marker.parent.mkdir(parents=True, exist_ok=True)
            self._memory_off_marker.touch()

    def _refuses(self, tier: Tier, by_person: bool) -> bool:
        """Whether a write to `tier` is refused: the project tier, while its memory is off, unless
        the person is the one writing."""
        return tier == "project" and not by_person and not self.project_memory_enabled

    # ---- skills -----------------------------------------------------------
    def save_skill(self, skill: Skill, *, now: str | None = None) -> None:
        now = now or _now_iso()
        tier = skill.tier if skill.tier in self._dirs else "project"
        skill_dir = self._dirs[tier] / "skills" / _slug(skill.name)
        md = skill_dir / "SKILL.md"
        created = skill.created or now
        if md.is_file():  # re-saving keeps the original creation date
            old, _ = _parse_frontmatter(md.read_text(encoding="utf-8"))
            created = old.get("created") or created
        skill_dir.mkdir(parents=True, exist_ok=True)
        md.write_text(
            _skill_md(skill.name, skill.description, skill.body, skill.origin, created, now),
            encoding="utf-8",
        )

    def list_skills(self) -> list[Skill]:
        skills: list[Skill] = []
        for tier, base in self._dirs.items():
            skills_dir = base / "skills"
            if not skills_dir.is_dir():
                continue
            for md in sorted(skills_dir.glob("*/SKILL.md")):
                meta, body = _parse_frontmatter(md.read_text(encoding="utf-8"))
                skills.append(
                    Skill(
                        name=meta.get("name", md.parent.name),
                        description=meta.get("description", ""),
                        body=body.strip(),
                        tier=tier,
                        origin=meta.get("origin", "user"),
                        created=meta.get("created"),
                        last_used=meta.get("last_used"),
                    )
                )
        from glyph.builtin import builtin_skills
        builtins = builtin_skills()
        # Builtins are canonical and cannot be shadowed by a learned copy of the same name —
        # the curator used to auto-save skills under a builtin's name, which surfaced as a
        # duplicate. Drop learned skills that collide with a builtin (or an earlier learned one).
        builtin_names = {b.name for b in builtins}
        deduped, seen = [], set()
        for s in skills:
            if s.name in builtin_names or s.name in seen:
                continue
            seen.add(s.name)
            deduped.append(s)
        deduped.extend(builtins)
        return deduped

    def delete_skill(self, name: str, tier: Tier) -> None:
        if tier == "builtin":
            return  # built-in skills are non-deletable
        skill_dir = self._dirs[tier] / "skills" / _slug(name)
        if skill_dir.is_dir():
            for f in skill_dir.iterdir():
                f.unlink()
            skill_dir.rmdir()

    def touch_skill(self, name: str, tier: Tier, *, now: str | None = None) -> bool:
        """Update only a skill's last_used timestamp (the 'used' signal). Body untouched."""
        if tier == "builtin":
            return False
        md = self._dirs[tier] / "skills" / _slug(name) / "SKILL.md"
        if not md.is_file():
            return False
        meta, body = _parse_frontmatter(md.read_text(encoding="utf-8"))
        now = now or _now_iso()
        md.write_text(
            _skill_md(meta.get("name", name), meta.get("description", ""), body.strip(),
                      meta.get("origin", "user"), meta.get("created") or now, now),
            encoding="utf-8",
        )
        return True

    def archive_skill(self, name: str, tier: Tier) -> bool:
        """Move a skill out of the active set into skills-arkiv (so it leaves context)."""
        if tier == "builtin":
            return False
        src = self._dirs[tier] / "skills" / _slug(name)
        if not src.is_dir():
            return False
        dst = self._dirs[tier] / "skills-arkiv" / _slug(name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            shutil.rmtree(dst)
        shutil.move(str(src), str(dst))
        return True

    def restore_skill(self, name: str, tier: Tier, *, now: str | None = None) -> bool:
        src = self._dirs[tier] / "skills-arkiv" / _slug(name)
        if not src.is_dir():
            return False
        dst = self._dirs[tier] / "skills" / _slug(name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            shutil.rmtree(dst)
        shutil.move(str(src), str(dst))
        self.touch_skill(name, tier, now=now)
        return True

    def list_archived_skills(self) -> list[Skill]:
        out: list[Skill] = []
        for tier in ("global", "project"):
            base = self._dirs[tier] / "skills-arkiv"
            if not base.is_dir():
                continue
            for md in sorted(base.glob("*/SKILL.md")):
                meta, body = _parse_frontmatter(md.read_text(encoding="utf-8"))
                out.append(Skill(
                    name=meta.get("name", md.parent.name),
                    description=meta.get("description", ""),
                    body=body.strip(), tier=tier,
                    origin=meta.get("origin", "user"),
                    created=meta.get("created"), last_used=meta.get("last_used"),
                ))
        return out

    def archive_stale(self, days: int, *, now: datetime | None = None) -> list[str]:
        """Archive agent-created skills whose last_used (or created) is older than `days`."""
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=days)
        archived: list[str] = []
        for skill in self.list_skills():
            if skill.tier not in ("global", "project") or skill.origin != "agent":
                continue
            ts = _parse_iso(skill.last_used) or _parse_iso(skill.created)
            if ts is None or ts < cutoff:
                if self.archive_skill(skill.name, skill.tier):
                    archived.append(skill.name)
        return archived

    # ---- memory -----------------------------------------------------------
    @staticmethod
    def _richer(a: str, b: str) -> str:
        """Of two wordings of the same fact, the one that carries more."""
        ka, kb = len(_fact_tokens(a)), len(_fact_tokens(b))
        return b if kb > ka else a  # a is the wording already stored; a tie keeps it

    def append_memory(self, fact: str, tier: Tier, *, by_person: bool = False) -> bool:
        """Store a durable fact, folding it into an existing one when it says the same thing.

        Saving is where memory has to stay clean: the same lesson learned again arrives as a
        fresh wording, and nothing downstream can tell it apart from a new fact. So each save
        also collapses near-duplicates already in the file (the richest wording wins, in the
        position the lesson was first recorded). Non-bullet lines are left untouched.
        """
        tier = tier if tier in self._dirs else "project"
        if self._refuses(tier, by_person):
            return False
        path = self._dirs[tier] / "MEMORY.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []

        kept: list[int] = []      # indices of the bullets that survive, in file order
        out: list[str | None] = list(lines)
        for i, line in enumerate(lines):
            if not line.strip().startswith("- "):
                continue
            text = line.strip()[2:].strip()
            for j in kept:
                held = out[j][2:]  # type: ignore[index]
                if _norm_fact(held) == _norm_fact(text) or _same_fact(held, text):
                    out[j] = "- " + self._richer(held, text)
                    out[i] = None  # the later retelling goes
                    break
            else:
                out[i] = "- " + text
                kept.append(i)

        for j in kept:
            held = out[j][2:]  # type: ignore[index]
            if _norm_fact(held) == _norm_fact(fact) or _same_fact(held, fact):
                out[j] = "- " + self._richer(held, fact)
                break
        else:
            out.append(f"- {fact}")

        body = "\n".join(line for line in out if line is not None)
        path.write_text(body + "\n" if body else "", encoding="utf-8")
        return True

    #: How alike a remembered fact must be to the one a correction names, when no fact matches it
    #: exactly: most of the content words shared. `_same_fact`'s 0.45 is for folding re-statements
    #: of one lesson together; a replacement that guesses wrong overwrites a fact that was right.
    REPLACE_SIMILARITY = 0.7

    def replace_memory(self, old: str, new: str, tier: Tier, *, by_person: bool = False) -> bool:
        """Replace the remembered fact that says `old` with `new` — in place, in whichever tier holds
        it (`tier` searched first) — or forget it when `new` is empty. A correction used to be
        appended beside the fact it corrected, and both were carried into every run.

        The exact fact (after normalisation) wins, in any tier. Failing that, a reworded fact is
        replaced only when exactly ONE fact is that alike: two lookalikes (staging and production of
        the same command) are not guessed between. Returns whether a fact was replaced."""
        order = [tier] + [t for t in self._dirs if t != tier] if tier in self._dirs else list(self._dirs)
        order = [t for t in order if not self._refuses(t, by_person)]   # an off project is not searched
        bullets: list[tuple] = []          # (tier, line index, text), in search order
        for t in order:
            path = self._dirs[t] / "MEMORY.md"
            if not path.is_file():
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
                if line.strip().startswith("- "):
                    bullets.append((t, i, line.strip()[2:].strip()))
        hit = next((b for b in bullets if _norm_fact(b[2]) == _norm_fact(old)), None)
        if hit is None:
            want = _fact_tokens(old)

            def alike(text: str) -> bool:
                have = _fact_tokens(text)
                return bool(want and have) and len(want & have) / len(want | have) >= self.REPLACE_SIMILARITY
            near = [b for b in bullets if alike(b[2])]
            if len(near) != 1:
                return False
            hit = near[0]
        t, i, _text = hit
        path = self._dirs[t] / "MEMORY.md"
        lines = path.read_text(encoding="utf-8").splitlines()
        if new.strip():
            lines[i] = f"- {new.strip()}"
        else:
            del lines[i]
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return True

    def delete_memory(self, fact: str, tier: Tier) -> None:
        path = self._dirs[tier] / "MEMORY.md"
        if not path.is_file():
            return
        kept = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() != f"- {fact}"
        ]
        path.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")

    def read_memory(self) -> dict[Tier, list[str]]:
        out: dict[Tier, list[str]] = {t: [] for t in self._dirs}
        for tier, base in self._dirs.items():
            path = base / "MEMORY.md"
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("- "):
                    out[tier].append(line[2:].strip())
        return out

    # ---- context rendering ------------------------------------------------
    def context_facts(self, max_chars: int | None = None) -> tuple[list[str], int]:
        """The durable facts that actually FIT the prompt, and how many there were in all.

        The facts themselves, without the "- " bullet `render_context` writes them with — though the
        bullet is what the budget is measured in, since that is what reaches the prompt.

        Cap the total so an ever-growing memory can't bloat every prompt and crowd out the task
        (reflection appends over time). Which ones give way matters: facts are appended, so cutting
        from the end dropped the NEWEST first — the rule the person gave today lost to forty from
        months ago, which is backwards for rules. Most specific tier first, newest first within it.

        The count is returned because the caller announces it ("Used: N remembered facts"). It used
        to announce every fact in the store: on the real database that read 38 while 5 reached the
        prompt, so the one number the person could see was about something that never happened.
        """
        if max_chars is None:
            max_chars = MAX_CONTEXT_CHARS       # read at call time: the floor is one module setting
        memory = self.read_memory()
        if not self.project_memory_enabled:
            memory.pop("project", None)
        tiers = [(t, f) for t in _CONTEXT_TIERS if t in memory for f in memory[t]]
        if not tiers:
            return [], 0
        facts = [f for _, f in tiers]
        cost = [len(f) + 2 for f in facts]      # the "- " it is rendered with counts too
        # Priority: tier rank, then newest (a later line in MEMORY.md is a later fact).
        order = sorted(range(len(facts)),
                       key=lambda i: (_CONTEXT_TIERS.index(tiers[i][0]), -i))
        keep: set[int] = set()
        total = 0
        for i in order:
            if total + cost[i] > max_chars:
                # Skip this one and keep going, rather than stopping at it: one long fact in the
                # middle of the order used to end the selection, so three facts reached the prompt
                # where four fitted, and nothing below it got a look.
                continue
            keep.add(i)
            total += cost[i]
        if not keep:
            # Every single fact is longer than the whole budget. Admitting one whole would blow the
            # cap it exists to enforce, so the most important one goes in cut to fit.
            return [facts[order[0]][:max_chars - 4].rstrip() + " …"], len(facts)
        return [facts[i] for i in sorted(keep)], len(facts)

    def render_context(self, disabled: set[str] | None = None, max_chars: int | None = None) -> str:
        """The text injected into the employee's system prompt at run start.

        Skills are NOT injected here — they're loaded on demand via the 'skills' tool, so
        the base prompt stays lean (no dumping every procedure into every message). Only the
        small set of durable memory facts goes in by default.
        """
        kept, total = self.context_facts(max_chars)
        if not kept:
            return ""
        lines = [f"- {f}" for f in kept]
        if total > len(kept):
            lines.append(f"- … (+{total - len(kept)} flere fakta udeladt for at spare plads)")
        return "## Things you know (durable facts):\n" + "\n".join(lines)
