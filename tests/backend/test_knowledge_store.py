import pytest

from glyph.knowledge.models import Skill
from glyph.knowledge.store import KnowledgeStore


@pytest.fixture
def store(tmp_path):
    return KnowledgeStore(
        global_dir=str(tmp_path / "global"),
        project_dir=str(tmp_path / "proj"),
    )


def test_save_and_list_skill(store):
    store.save_skill(
        Skill(name="Upload to server", description="How to deploy",
              body="run rsync -az dist/ user@host:/var/www", tier="project")
    )
    skills = [s for s in store.list_skills() if s.tier != "builtin"]
    assert len(skills) == 1
    s = skills[0]
    assert s.name == "Upload to server"
    assert s.tier == "project"
    assert "rsync" in s.body


def test_builtin_named_learned_skill_does_not_duplicate(store):
    # A learned skill saved under a builtin's exact name must not appear twice. Builtins are
    # canonical, so the learned shadow copy is dropped (this is the duplicate the curator created
    # by auto-saving "Building a website" etc. into a project).
    builtin_name = next(s.name for s in store.list_skills() if s.tier == "builtin")
    store.save_skill(Skill(name=builtin_name, description="dup", body="learned copy", tier="project"))
    matches = [s for s in store.list_skills() if s.name == builtin_name]
    assert len(matches) == 1
    assert matches[0].tier == "builtin"  # the canonical builtin wins


def test_skills_separated_by_tier(store):
    store.save_skill(Skill(name="Use gh", description="github cli", body="gh ...", tier="global"))
    store.save_skill(Skill(name="Deploy", description="deploy", body="rsync ...", tier="project"))
    tiers = {s.name: s.tier for s in store.list_skills() if s.tier != "builtin"}
    assert tiers == {"Use gh": "global", "Deploy": "project"}


def test_memory_roundtrip(store):
    store.append_memory("The server is at example.com", "global")
    store.append_memory("Deploy key in ~/.ssh/id_deploy", "project")
    mem = store.read_memory()
    assert "The server is at example.com" in mem["global"]
    assert any("Deploy key" in f for f in mem["project"])


def test_render_context_caps_growing_memory(store):
    # Each fact is about a different subject — facts that only differ by a number are folded
    # together on save now, and would never reach the cap.
    for i, subject in enumerate(
        "deploy backup cache queue router login upload search invoice printer".split() * 10
    ):
        store.append_memory(f"The {subject} step {i} is handled by service-{i} on port {8000 + i}",
                            "project")
    ctx = store.render_context()
    assert "udeladt" in ctx          # capped with a marker
    assert len(ctx) < 2200           # bounded, doesn't bloat the prompt unboundedly


def test_render_context_has_memory_but_not_skills(store):
    # Skills are loaded on demand via the 'skills' tool — never dumped into the base prompt.
    store.save_skill(Skill(name="Deploy", description="how to deploy",
                           body="rsync x y", tier="project"))
    store.append_memory("Server at example.com", "global")
    ctx = store.render_context()
    assert "example.com" in ctx          # durable memory is still injected
    assert "Deploy" not in ctx           # skill name/body are not
    assert "rsync x y" not in ctx


def test_empty_store_renders_empty_context(store):
    builtins = {s.name for s in store.list_skills() if s.tier == "builtin"}
    assert store.render_context(disabled=builtins).strip() == ""


def test_delete_memory_removes_one_fact(store):
    store.append_memory("keep this", "global")
    store.append_memory("remove this", "global")
    store.delete_memory("remove this", "global")
    mem = store.read_memory()["global"]
    assert "keep this" in mem
    assert "remove this" not in mem


def test_delete_skill(store):
    store.save_skill(Skill(name="Temp", description="d", body="b", tier="global"))
    store.delete_skill("Temp", "global")
    assert [s for s in store.list_skills() if s.tier != "builtin"] == []


def test_builtin_skills_are_listed_but_not_injected(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    skills = store.list_skills()
    assert any(s.tier == "builtin" for s in skills)   # discoverable via the skills tool
    assert "[builtin]" not in store.render_context()  # but not dumped into the prompt


def test_builtin_skill_cannot_be_deleted(tmp_path):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    name = next(s.name for s in store.list_skills() if s.tier == "builtin")
    store.delete_skill(name, "builtin")  # no-op, must not raise
    assert any(s.name == name for s in store.list_skills())


def test_append_memory_dedups_identical_and_variants(tmp_path):
    from glyph.knowledge.store import KnowledgeStore
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    store.append_memory("Brug npm install", "project")
    store.append_memory("Brug npm install", "project")          # exact duplicate
    store.append_memory("brug   npm    install", "project")     # whitespace + case variant
    facts = store.read_memory()["project"]
    assert facts == ["Brug npm install"]                        # stored exactly once
    store.append_memory("Kør tests før commit", "project")      # genuinely new
    assert len(store.read_memory()["project"]) == 2


def test_norm_fact_normalizes_whitespace_and_case():
    from glyph.knowledge.store import _norm_fact
    assert _norm_fact("  Brug   NPM install ") == _norm_fact("brug npm install")


# ---- near-duplicate memory ------------------------------------------------
# The Acme project's MEMORY.md grew to 87 bullets where ~20 were re-wordings of the
# same "npm install needs --legacy-peer-deps" lesson: every improve run phrased it slightly
# differently, so the exact-match guard never fired. The duplicates sat at the top and pushed
# the genuinely useful facts past render_context's char cap, so they were never delivered.

LEGACY_PEER_DEPS = [
    "The acme-api project requires `npm install --legacy-peer-deps` because "
    "react-autosize-textarea@7.1.0 declares a peer dependency on react@^16 but the project "
    "uses a newer React.",
    "acme-api project requires `--legacy-peer-deps` for npm install due to a "
    "pre-existing peer dependency conflict (react-autosize-textarea@7.1.0 wants react ^16, "
    "project uses react 18).",
    "This project's npm install requires --legacy-peer-deps due to a pre-existing peer "
    "dependency conflict (react-autosize-textarea@7.1.0 requires react ^16 but project uses "
    "react 18).",
]


def test_append_memory_drops_a_reworded_duplicate(store):
    for fact in LEGACY_PEER_DEPS:
        store.append_memory(fact, "project")
    assert len(store.read_memory()["project"]) == 1


def test_append_memory_upgrades_to_the_richer_wording(store):
    thin = ("Pre-existing PHP test failure: Tests\\Feature\\ExampleTest::testBasicTest expects "
            "200 but gets 404.")
    rich = ("Pre-existing PHP test failure: Tests\\Feature\\ExampleTest::testBasicTest expects "
            "200 but gets 404 because the '/' route is commented out in routes/web.php.")
    store.append_memory(thin, "project")
    store.append_memory(rich, "project")
    assert store.read_memory()["project"] == [rich]


def test_append_memory_keeps_the_first_position_when_a_fact_is_upgraded(store):
    store.append_memory("First fact about the socket relay", "project")
    store.append_memory(LEGACY_PEER_DEPS[0], "project")
    store.append_memory("Last fact about the render worker", "project")
    store.append_memory(LEGACY_PEER_DEPS[1] + " There is no .npmrc, so pass it every time.",
                        "project")
    facts = store.read_memory()["project"]
    assert len(facts) == 3
    assert facts[0] == "First fact about the socket relay"
    assert facts[2] == "Last fact about the render worker"
    assert ".npmrc" in facts[1]  # upgraded in place, not appended at the end


def test_append_memory_keeps_facts_about_different_things(store):
    store.append_memory(LEGACY_PEER_DEPS[0], "project")
    store.append_memory(
        "The acme-api project has a pre-existing PHP Feature test failure "
        "(Tests\\Feature\\ExampleTest::testBasicTest expects 200 but gets 404).", "project")
    store.append_memory(
        "acme-api audit regression tests live at tests/audit-<pkg>.test.js and read "
        "package-lock.json to assert the resolved version is outside the vulnerable range.",
        "project")
    store.append_memory(
        "acme-render-v2 audit regression tests live at test/<pkg>-audit-test.js, one "
        "per advisory, and assert the override is present in package.json.", "project")
    assert len(store.read_memory()["project"]) == 4


def test_append_memory_collapses_duplicates_already_in_the_file(store):
    path = store.project_dir / "MEMORY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"- {f}\n" for f in LEGACY_PEER_DEPS)
                    + "- The socket relay is acme-socket-redis.\n", encoding="utf-8")
    store.append_memory("node-sass cannot build on Node 22 — use --ignore-scripts.", "project")
    facts = store.read_memory()["project"]
    assert len(facts) == 3
    assert "socket relay" in facts[1]
    assert "node-sass" in facts[2]


def test_append_memory_does_not_collapse_a_short_distinct_fact(store):
    store.append_memory("Reply in English.", "global")
    store.append_memory("Never run git commit.", "global")
    assert len(store.read_memory()["global"]) == 2


# Wordings taken verbatim from the Acme memory that motivated this: the two below say
# the same thing, and the pair in the next test look alike but are about two different repos.
def test_append_memory_folds_a_terse_retelling_into_a_fuller_one(store):
    full = ("The acme-api project requires `npm install --legacy-peer-deps` due to a "
            "pre-existing peer dependency conflict between react-autosize-textarea@7.1.0 and "
            "react@18. This is not caused by any recent change.")
    terse = ("This project requires `--legacy-peer-deps` for npm install due to a pre-existing "
             "peer-dep conflict (react-autosize-textarea vs react 18).")
    store.append_memory(full, "project")
    store.append_memory(terse, "project")
    assert store.read_memory()["project"] == [full]


def test_append_memory_keeps_the_same_convention_in_two_different_repos(store):
    store.append_memory(
        "acme-render-v2 has a convention of per-package audit regression tests at "
        "test/<pkg>-audit-test.js (e.g. adm-zip-audit-test.js, make-fetch-happen-audit-test.js). "
        "New overrides should get a matching test.", "project")
    store.append_memory(
        "The acme-api project has a pattern of per-package audit regression tests in "
        "tests/ named `audit-<package>.test.js` (e.g. audit-nanoid.test.js, audit-lodash.test.js, "
        "audit-node-forge.test.js). New audit fixes should add a matching test.", "project")
    assert len(store.read_memory()["project"]) == 2
