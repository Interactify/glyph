"""The capabilities Glyph ships, declared once each (the contract: plugins/contract.py).

Each declaration MOVED an existing rule here verbatim from `Engine._run` — the evidence it checked,
the tools it exposed, the words it added — so a run composed from these says and shows what it did
before (tests/backend/test_plugins.py drives the real engine to prove it). A capability with code of its
own lives in a package (glyph/plugins/<name>/, plugins/packages.py) that holds its declaration too;
this tuple imports that `PLUGIN` at the capability's index, so the order never moves.

Each plugin's evidence is `needs`: named checks, in the order they are judged, each carrying its
own why-not text. `active_when` (contract.py) is "every check passes"; `why_inactive` is the first
one that fails — so a listing's reason can never say something the activation rule itself did not
just decide (the bug this replaced: two probe cases — a project's OWN skill switched off reading as
"no skill exists", and images on-and-installed-but-switched-off reading as "not installed" — came
from a reason worded by hand from the combined condition, not from what actually failed).
"""
from __future__ import annotations

from glyph.agent.engine_detect import engine_role_hint
from glyph.plugins.computer import PLUGIN as computer_plugin
from glyph.plugins.contract import Plugin, RunFacts
from glyph.plugins.godot import PLUGIN as godot_plugin
from glyph.plugins.images import PLUGIN as images_plugin
from glyph.plugins.video import PLUGIN as video_plugin


def _other_engine_words(f: RunFacts) -> list[tuple[str, str]]:
    if f.engine == "godot":            # Godot's hint is the godot plugin's
        return []
    return [("engine_hint", engine_role_hint(f.engine, f.engine_backend, f.work_dir,
                                             fennara_installed=f.fennara_installed))]


def _code_search_words(f: RunFacts) -> list[tuple[str, str]]:
    # Moved out of the kernel's own working-dir note (Engine.build_workdir_note): that note is not
    # a plugin, but the sentence it carried CITES `code_search` — a tool a plain run with every
    # plugin off must not pay for. With every plugin removed (the honest law-8 test), the kernel
    # note used to still cite it, so `code_search`'s schema rode in for free. It fires whenever the
    # `code` plugin is active — exactly when build_workdir_note's own text used to include it.
    return [("code_search_hint", "In large projects, use `code_search` to quickly find relevant "
                                 "code rather than listing whole directories.")]


def _why_release_gap_inactive(f: RunFacts) -> str:
    n = f.parts
    return (f"the project has {n} {'repository' if n == 1 else 'repositories'}; "
            "the release gap needs two")


def _why_whole_system_inactive(f: RunFacts) -> str:
    n = f.parts
    return (f"the project has {n} {'repository' if n == 1 else 'repositories'}; "
            "starting the whole system needs two")


def _skills_words(f: RunFacts) -> list[tuple[str, str]]:
    # Only where the run can use the tool the hint names (a project may switch `skills` off).
    if "skills" not in f.registered:
        return []
    return [("skills_hint", "You have reusable skills (procedures) available, but they are "
                            "NOT loaded. Use the `skills` tool (action=list) to check whether a relevant "
                            "procedure exists before a larger task, and action=load to fetch it.")]


def _why_no_room(f: RunFacts) -> str:
    n = f.spare_slots
    return (f"the model server has room for {n} sub-agent{'' if n == 1 else 's'} at once right now; "
            "running parts at the same time needs 2")


def _delegation_words(f: RunFacts) -> list[tuple[str, str]]:
    # Code-made and short. It says what code knows — the room — and never that the task IS large:
    # the size rule is evidence for offering, not a judgement a model should be handed as fact.
    # It names no tool in backticks, so `cited_tools` exposes nothing and the price is the
    # `delegate` schema plus these words.
    return [("delegation_hint",
             "Independent parts can run at once as background sub-agents (room for "
             f"{f.spare_slots}) — start each with delegate, then end your reply to wait for "
             "their reports.")]


PLUGINS: tuple[Plugin, ...] = (
    godot_plugin,
    Plugin(
        name="engine_gateway",
        purpose="Reach a game engine's own tools through the MCP gateway (mcp_search/mcp_call), "
                "and say which engine the project targets.",
        avoid_when="No game engine was detected — the gateway schemas would be paid for on every "
                   "turn of a run that never touches an engine.",
        needs=(("no game engine detected", lambda f: bool(f.engine)),),
        # The engine hint (engine_detect's role hints) sends the model to the MCP gateway.
        tools=lambda reg, f: ["mcp_search", "mcp_call"],
        contributors=_other_engine_words,
        slot="after_role",
    ),
    Plugin(
        name="code",
        purpose="Find relevant code in the working directory quickly (code_search) instead of "
                "listing whole trees.",
        avoid_when="The session has no working directory — there is no code to search.",
        # The working-dir note tells every such run to use it.
        needs=(("no working directory is set for this session", lambda f: bool(f.work_dir)),),
        tools=lambda reg, f: ["code_search"],
        contributors=_code_search_words,
        slot="after_workdir",      # right after the workdir/no_workdir note the engine itself adds
    ),
    Plugin(
        name="skills",
        purpose="Load a procedure the project or person wrote (not Glyph's built-in ones) before a "
                "larger task.",
        avoid_when="Only Glyph's built-in skills exist — they are always there, so counting them "
                   "made every run pay for the schema and the hint; they stay one find_tool away.",
        needs=(
            # A project can have a skill of its own that is switched off — a DIFFERENT reason than
            # having none at all, and the probe that proved the two must not share a reason.
            ("no skill beyond Glyph's built-ins exists for this project",
             lambda f: f.user_skills or f.user_skill_disabled),
            ("the project's own skill is switched off", lambda f: not f.user_skill_disabled),
        ),
        tools=lambda reg, f: ["skills"],
        contributors=_skills_words,
        slot="after_research_note",
    ),
    Plugin(
        name="github",
        purpose="Work with GitHub as the Glyph bot: clone, push, pull requests, issues.",
        avoid_when="No GitHub credential is configured — every call would fail.",
        # The bot token is what the github tool's RepoManager authenticates with (the same check
        # as /api/github/status). The tool is one find_tool away; a GitHub-dispatched RUN KIND
        # still exposes it through the engine's run-kind rule.
        needs=(("no GitHub credential is configured", lambda f: f.github_credential),),
        tools=lambda reg, f: [],
        on_request=("github",),
    ),
    images_plugin,
    video_plugin,
    Plugin(
        name="browser",
        purpose="Open and drive web pages in a headless browser.",
        avoid_when="The work never leaves the machine — the browser is fetched on request only.",
        needs=(
            ("the browser tool is switched off for this project", lambda f: "browser" not in f.disabled_tools),
            ("the browser tool is not available for this run", lambda f: "browser" in f.registered),
        ),
        tools=lambda reg, f: [],
        on_request=("browser",),
    ),
    Plugin(
        name="release_gap",
        purpose="At a release: find which repository is the website, when it last changed, and what "
                "the other repositories shipped since — so the model can say what the website does "
                "not mention yet.",
        avoid_when="The project has one repository — there is no website apart from the product to "
                   "compare against.",
        # A website among the parts needs at least two parts; the tool decides (or asks) which one.
        # Reads only `parts` — `absent_when_off` is decided from `early_facts`, before the registry.
        needs=((_why_release_gap_inactive, lambda f: f.parts >= 2),),
        tools=lambda reg, f: [],
        on_request=("release_gap",),
        absent_when_off=True,
    ),
    Plugin(
        name="business_picture",
        purpose="What the website promises, what the product does and shipped, what the person "
                "said, what the web says, each with its source.",
        avoid_when="The project has no repository — there is nothing to derive the picture from.",
        # One repository is enough: a single-repository website is its own website and product.
        # Reads only `parts` and `has_root` — `absent_when_off` is decided from `early_facts`.
        needs=(("the project has no repository", lambda f: f.parts >= 1 or f.has_root),),
        tools=lambda reg, f: [],
        on_request=("business_picture",),
        absent_when_off=True,
    ),
    Plugin(
        name="product_check",
        purpose="Run what an Improve button ran — scan, site audit, UX walk, design review, user "
                "test — when the person asks for it in words or a rhythm runs it.",
        avoid_when="The project has no repository — there is nothing to check.",
        # Reads only `parts` and `has_root` — `absent_when_off` is decided from `early_facts`.
        needs=(("the project has no repository to check", lambda f: f.parts >= 1 or f.has_root),),
        tools=lambda reg, f: [],
        on_request=("product_check",),
        absent_when_off=True,
    ),
    Plugin(
        name="whole_system",
        purpose="Start every repository of the project together for a test, run the tests that "
                "cross their seams, and check the order a cross-repository change can land in.",
        avoid_when="The project has one repository — preview starts it.",
        # Reads only `parts` — `absent_when_off` is decided from `early_facts`, before the registry.
        needs=((_why_whole_system_inactive, lambda f: f.parts >= 2),),
        tools=lambda reg, f: [],
        on_request=("whole_system",),
        absent_when_off=True,
    ),
    Plugin(
        name="memory",
        purpose="Save a rule the person gives ('remember…', 'always…', 'never…') so every later task "
                "follows it.",
        avoid_when="The message gives no standing rule — the schema would ride in every turn of a run "
                   "that never saves one; `remember` stays one find_tool away.",
        # Not merely on demand: `remember` sat in the kernel core because a rule the run had to go
        # and find first was a rule a small model never saved. The person's own words are the
        # evidence (facts.asks_for_rule); the persona's "save it as a rule" is the fallback.
        needs=(("shown only with a message that asks Glyph to keep a rule", lambda f: f.asks_rule),),
        tools=lambda reg, f: ["remember"],
        top_level_only=True,
    ),
    Plugin(
        name="delegation",
        purpose="Hand the independent parts of a larger task to sub-agents that run at the same "
                "time, when the model server has free parallel slots.",
        avoid_when="The server has no room for two sub-agents at once — delegate's schema would "
                   "ride in every turn for work that runs one at a time; it stays one find_tool away.",
        # Its evidence is the room the run's own server has (set after the server is known,
        # engine._run). It used to need a LARGE message too (60 words, a list): a follow-up such as
        # "shall we make a task tree of it?" carries a large job in 85 characters, and on 26/9 the
        # agent then had no delegate at all and did a four-repository job in its own thread. Whether
        # a job splits is the model's call; the offer costs ~400 tokens per turn.
        needs=(
            ("the delegate tool is not available for this run", lambda f: "delegate" in f.registered),
            (_why_no_room, lambda f: f.spare_slots >= 2),
        ),
        tools=lambda reg, f: ["delegate"],
        contributors=_delegation_words,
        slot="after_run_directives",     # after the server is known (engine.py, SERVER_LOAD.place)
        top_level_only=True,
    ),
    computer_plugin,
)
