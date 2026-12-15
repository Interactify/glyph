from glyph.devenv.readme import find_dev_section, render_section, readme_action

_RAN = [{"name": "db", "state": "ready", "start": "docker compose up -d db", "reason": "compose reports healthy"},
        {"name": "dev", "state": "ready", "start": "npm run dev", "reason": "saw 'ready in'"}]


def test_a_repo_with_no_instructions_gets_one_written():
    res = readme_action("# My app\n\nSome prose.\n", _RAN, "My app")
    assert res["action"] == "write"
    assert "docker compose up -d db" in res["text"] and "npm run dev" in res["text"]


def test_the_text_only_describes_what_actually_ran():
    """A guide written from the plan rather than a successful run is a guess, and a guess in
    documentation gets believed."""
    partly = [{"name": "db", "state": "ready", "start": "docker compose up -d db", "reason": "healthy"},
              {"name": "dev", "state": "timeout", "start": "npm run dev", "reason": "waiting for 'ready in'"}]
    text = render_section(partly, "My app")
    assert "docker compose up -d db" in text
    assert "npm run dev" not in text


def test_existing_instructions_are_not_replaced(tmp_path):
    readme = "# My app\n\n## Development\n\nRun `make up`.\n"
    res = readme_action(readme, _RAN, "My app")
    assert res["action"] == "propose"          # a correction to consider, never an overwrite
    assert "make up" in res["why"]


def test_a_repo_whose_instructions_match_reality_needs_nothing():
    readme = "# My app\n\n## Development\n\nRun `docker compose up -d db`, then `npm run dev`.\n"
    assert readme_action(readme, _RAN, "My app")["action"] == "none"


def test_find_dev_section_recognises_the_usual_headings():
    for h in ("## Development", "## Getting started", "## Running locally", "## Setup"):
        assert find_dev_section(f"# t\n\n{h}\n\nstuff\n") != ""
    assert find_dev_section("# t\n\n## Licence\n\nMIT\n") == ""


def test_nothing_ran_means_nothing_to_document():
    """Zero ready services must never produce a written stub with a lead-in sentence and no steps —
    that would be documentation describing a run that never happened."""
    res = readme_action("# My app\n", [], "My app")
    assert res["action"] == "none"
    assert res["text"] == ""


def test_every_service_timing_out_also_means_nothing_to_document():
    all_timeout = [{"name": "db", "state": "timeout", "start": "docker compose up -d db", "reason": "no healthcheck"},
                   {"name": "dev", "state": "timeout", "start": "npm run dev", "reason": "waiting for 'ready in'"}]
    res = readme_action("# My app\n", all_timeout, "My app")
    assert res["action"] == "none"
    assert res["text"] == ""


def test_one_ready_one_timed_out_still_writes_only_the_ready_one():
    """The boundary pinned from both sides: some-ready still writes, and only names what came up."""
    mixed = [{"name": "db", "state": "ready", "start": "docker compose up -d db", "reason": "healthy"},
             {"name": "dev", "state": "timeout", "start": "npm run dev", "reason": "waiting for 'ready in'"}]
    res = readme_action("# My app\n", mixed, "My app")
    assert res["action"] == "write"
    assert "docker compose up -d db" in res["text"]
    assert "npm run dev" not in res["text"]


def test_existing_docs_plus_an_all_timed_out_run_is_none_not_propose():
    """With nothing ready, there is nothing to compare the existing README against — proposing a
    correction here would be inventing one out of a run that never succeeded."""
    readme = "# My app\n\n## Development\n\nRun `make up`.\n"
    all_timeout = [{"name": "db", "state": "timeout", "start": "docker compose up -d db", "reason": "no healthcheck"}]
    res = readme_action(readme, all_timeout, "My app")
    assert res["action"] == "none"
    assert "nothing" in res["why"].lower()


def test_a_repeat_call_after_a_successful_write_does_not_keep_appending():
    """The written section documents its own existence: a second call over the same file must see it
    and stand down, never bolt on a second `## Development` heading."""
    original = "# My app\n\nSome prose.\n"
    first = readme_action(original, _RAN, "My app")
    assert first["action"] == "write"

    written = original.rstrip() + "\n\n" + first["text"]
    assert written.count("## Development") == 1

    second = readme_action(written, _RAN, "My app")
    assert second["action"] == "none"

    # and the original prose must have survived the append
    assert "Some prose." in written
