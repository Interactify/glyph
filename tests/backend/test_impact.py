"""Who reads the thing that is about to change.

Three sources in cost order — the map (free), an anchored search (cheap), and a model's claims
(verified before they count). Every one of them returns a place you can point at.

Mostly fake `run_command`: precise, fast, deterministic. The one real-git test at the bottom exists
because a fake can assert whatever shape it is told to return, and `git grep`'s actual output format
is the thing most likely to be wrong."""
import subprocess

from glyph.improve.impact import (
    find_impact,
    scan_age,
    sites_from_scan,
    sites_from_search,
    verify_claimed,
)


def _scan(*sides):
    """One edge carrying the given ends, in the shape integration_scan writes."""
    producers = [s for s in sides if s["role"] == "produces"]
    consumers = [s for s in sides if s["role"] == "consumes"]
    return {"edges": [{"kind": "http", "method": "GET", "canonical": "/api/jobs",
                       "state": "matched", "confidence": "high",
                       "producers": producers, "consumers": consumers}]}


def _side(part, role, file, line, canonical="/api/jobs"):
    return {"part": part, "role": role, "kind": "http", "canonical": canonical,
            "method": "GET", "file": file, "line": line, "fields": [], "parsed": True}


def test_the_map_answers_with_both_ends_of_a_seam():
    scan = _scan(_side("api", "produces", "routes/api.php", 44),
                 _side("site", "consumes", "src/lib/api.ts", 12))
    sites = sites_from_scan("/api/jobs", scan)
    assert [(s.part, s.file, s.line, s.how, s.role) for s in sites] == [
        ("api", "routes/api.php", 44, "map", "produces"),
        ("site", "src/lib/api.ts", 12, "map", "consumes"),
    ]


def test_an_unrelated_subject_gets_nothing_from_the_map():
    scan = _scan(_side("api", "produces", "routes/api.php", 44))
    assert sites_from_scan("/api/somethingelse", scan) == []


def test_a_subject_matches_a_canonical_case_insensitively_and_without_its_slash():
    """A route is written `/api/jobs` in one place and `api/jobs` in another, and a framework's own
    casing is not the caller's. Matching has to survive both without becoming a substring match,
    which would make `/api/job` find `/api/jobs`."""
    scan = _scan(_side("api", "produces", "routes/api.php", 44))
    assert len(sites_from_scan("API/Jobs", scan)) == 1
    assert sites_from_scan("/api/job", scan) == []


def test_a_malformed_edge_is_skipped_rather_than_raising():
    """The scan is a file on disk that a person may have edited. A bad row costs that row."""
    scan = {"edges": [{"producers": "not a list"}, None,
                      {"canonical": "/api/jobs", "producers": "not a list either",
                       "consumers": [{"part": "site"}]}]}
    sites = sites_from_scan("/api/jobs", scan)
    assert [(s.part, s.file, s.line) for s in sites] == [("site", "", 0)]


def _rc(answers: dict):
    """A fake run_command: maps cwd -> stdout. Returns "" for anything unasked, which is what the
    real one does for a directory that is not a repository."""
    async def run_command(argv, cwd):
        return answers.get(cwd, "")
    return run_command


async def test_a_part_with_commits_since_the_scan_is_stale(tmp_path):
    scan = tmp_path / "integrations_scan.json"
    scan.write_text("{}")
    age = await scan_age(str(scan), {"api": "/r/api", "site": "/r/site"},
                         run_command=_rc({"/r/api": "12", "/r/site": "0"}))
    assert age.moved == {"api": 12, "site": 0}
    assert age.stale_parts == ["api"]
    assert age.scanned_at > 0


async def test_no_scan_on_disk_is_age_zero_and_every_part_unknown(tmp_path):
    """Not "fresh". There is no map, so there is nothing for the caller to trust, and `stale_parts`
    must not read as "all good"."""
    age = await scan_age(str(tmp_path / "missing.json"), {"api": "/r/api"}, run_command=_rc({}))
    assert age.scanned_at == 0.0
    assert age.moved == {}
    assert age.stale_parts == []


async def test_a_repository_that_cannot_be_counted_is_absent_not_zero(tmp_path):
    """Unknown is never "unchanged". A part git could not answer for is left out of `moved`, so a
    caller can tell "no commits" from "could not tell"."""
    scan = tmp_path / "integrations_scan.json"
    scan.write_text("{}")
    age = await scan_age(str(scan), {"api": "/r/api"}, run_command=_rc({"/r/api": "fatal: not a git repository"}))
    assert age.moved == {}
    assert age.stale_parts == []


def _grep_rc(per_root: dict):
    """A fake `git grep -n` result per repository root, in git's own `path:line:text` format."""
    async def run_command(argv, cwd):
        return per_root.get(cwd, "")
    return run_command


async def test_the_search_finds_readers_in_every_repository_it_is_given():
    rc = _grep_rc({
        "/r/site": "src/lib/api.ts:12:  const res = await fetch('/api/jobs')\n",
        "/r/worker": "src/poll.js:30:  axios.get(base + '/api/jobs')\n",
    })
    sites = (await sites_from_search(
        "/api/jobs", {"site": "/r/site", "worker": "/r/worker"}, run_command=rc)).sites
    assert {(s.part, s.file, s.line, s.how) for s in sites} == {
        ("site", "src/lib/api.ts", 12, "search"),
        ("worker", "src/poll.js", 30, "search"),
    }
    assert all("api/jobs" in s.text for s in sites)


async def test_a_subject_that_matches_too_much_in_one_repository_is_dropped_there_only():
    """contract_drift's measured rule: an anchor matching more than 60 lines in a repository is a
    common word THERE. Dropping it only for that repository is the point — the same subject can be
    distinctive in its neighbour, where the co-occurrence still means something."""
    noisy = "".join(f"src/f{i}.js:{i}:  value\n" for i in range(70))
    rc = _grep_rc({"/r/noisy": noisy, "/r/quiet": "src/one.js:3:  value\n"})
    found = await sites_from_search("value", {"noisy": "/r/noisy", "quiet": "/r/quiet"}, run_command=rc)
    assert [s.part for s in found.sites] == ["quiet"]
    # ...and the repository it was dropped in was not searched: it was looked at and given up on.
    assert found.searched == ["quiet"]


async def test_a_hit_in_a_file_that_is_not_source_is_ignored():
    """A lock file, a minified bundle or a vendored dependency mentioning the name proves nothing
    about who READS it. Same exclusion list contract_drift measured against a real rename."""
    rc = _grep_rc({"/r/site": "package-lock.json:900:  \"/api/jobs\"\n"
                              "node_modules/x/i.js:2:  '/api/jobs'\n"
                              "src/real.ts:8:  get('/api/jobs')\n"})
    sites = (await sites_from_search("/api/jobs", {"site": "/r/site"}, run_command=rc)).sites
    assert [s.file for s in sites] == ["src/real.ts"]


async def test_the_search_stops_at_the_cap():
    many = "".join(f"src/f{i}.ts:{i}:  get('/api/jobs')\n" for i in range(1, 30))
    rc = _grep_rc({"/r/site": many})
    found = await sites_from_search("/api/jobs", {"site": "/r/site"}, run_command=rc, cap=5)
    assert len(found.sites) == 5
    assert found.capped is True       # a capped answer and a complete one must not read alike


async def test_a_repository_that_cannot_be_searched_contributes_nothing():
    rc = _grep_rc({"/r/site": "fatal: not a git repository"})
    found = await sites_from_search("/api/jobs", {"site": "/r/site"}, run_command=rc)
    # Nothing found AND nothing measured: git talking is not git answering.
    assert found.sites == [] and found.searched == []


def test_a_claimed_site_is_kept_when_the_line_really_contains_the_subject(tmp_path):
    root = tmp_path / "site"; (root / "src").mkdir(parents=True)
    (root / "src" / "api.ts").write_text("one\ntwo\nconst u = '/api/jobs'\n")
    kept, dropped = verify_claimed(
        [{"part": "site", "file": "src/api.ts", "line": 3}], {"site": str(root)}, "/api/jobs")
    assert [(s.part, s.line, s.how) for s in kept] == [("site", 3, "claimed")]
    assert "api/jobs" in kept[0].text and dropped == []


def test_a_claim_whose_line_does_not_contain_the_subject_is_dropped(tmp_path):
    """The whole point. A model that names a plausible file cannot produce a line number whose text
    contains the name, so the claim falls on the floor instead of becoming work."""
    root = tmp_path / "site"; (root / "src").mkdir(parents=True)
    (root / "src" / "api.ts").write_text("one\ntwo\nthree\n")
    kept, dropped = verify_claimed(
        [{"part": "site", "file": "src/api.ts", "line": 3}], {"site": str(root)}, "/api/jobs")
    assert kept == []
    assert dropped == [{"part": "site", "file": "src/api.ts", "line": 3,
                        "why": "the subject is not on that line"}]


def test_a_claim_about_a_file_that_does_not_exist_is_dropped(tmp_path):
    root = tmp_path / "site"; root.mkdir()
    kept, dropped = verify_claimed(
        [{"part": "site", "file": "src/invented.ts", "line": 3}], {"site": str(root)}, "/api/jobs")
    assert kept == [] and dropped[0]["why"] == "no such file"


def test_a_claim_about_a_repository_that_is_not_part_of_this_project_is_dropped(tmp_path):
    kept, dropped = verify_claimed(
        [{"part": "elsewhere", "file": "a.ts", "line": 1}], {"site": str(tmp_path)}, "/api/jobs")
    assert kept == [] and dropped[0]["why"] == "not a part of this project"


def test_a_claim_that_escapes_its_repository_is_dropped(tmp_path):
    """`../` in a claimed path is how a verified-looking site ends up outside the project."""
    root = tmp_path / "site"; root.mkdir()
    (tmp_path / "secret.txt").write_text("/api/jobs\n")
    kept, dropped = verify_claimed(
        [{"part": "site", "file": "../secret.txt", "line": 1}], {"site": str(root)}, "/api/jobs")
    assert kept == [] and dropped[0]["why"] == "outside the repository"


def test_a_claim_that_escapes_into_a_sibling_whose_name_shares_a_prefix_is_dropped(tmp_path):
    """A bare `startswith(base)` would accept this: `/r/app-old` starts with the string `/r/app`.
    The check has to compare against `base + os.sep`, not `base` alone, or a sibling repository
    whose name happens to extend this one's name would pass as "inside"."""
    root = tmp_path / "app"; root.mkdir()
    sibling = tmp_path / "app-old"; sibling.mkdir()
    (sibling / "secret.txt").write_text("/api/jobs\n")
    kept, dropped = verify_claimed(
        [{"part": "site", "file": "../app-old/secret.txt", "line": 1}],
        {"site": str(root)}, "/api/jobs")
    assert kept == [] and dropped[0]["why"] == "outside the repository"


def test_a_claim_cannot_be_verified_against_an_empty_subject(tmp_path):
    """`"" in anything` is True, so a lost subject would turn the one function whose job is to doubt
    into one that confirms whatever it is handed — including a line about something else entirely."""
    root = tmp_path / "site"; (root / "src").mkdir(parents=True)
    (root / "src" / "api.ts").write_text("totally unrelated line\n")
    claim = [{"part": "site", "file": "src/api.ts", "line": 1}]
    for subject in ("", "   ", "/", "///"):
        kept, dropped = verify_claimed(claim, {"site": str(root)}, subject)
        assert kept == [], f"{subject!r} verified a claim it could not check"
        assert dropped == [{"part": "site", "file": "src/api.ts", "line": 1,
                            "why": "no subject to look for"}]


async def test_a_map_site_that_still_holds_survives_and_gains_its_line(tmp_path):
    """The map carries no text of its own. Confirming it produces one — the proof, not a promise."""
    root = tmp_path / "api"; root.mkdir()
    (root / "routes.php").write_text("a\nb\nc\nRoute::get('/api/jobs', …)\n")
    scan = _scan(_side("api", "produces", "routes.php", 4))
    res = await find_impact("/api/jobs", {"api": str(root)}, scan=scan,
                            scan_path=str(tmp_path / "none.json"), run_command=_grep_rc({}))
    assert [(s.part, s.file, s.line, s.how) for s in res.sites] == [
        ("api", "routes.php", 4, "map")]
    assert "api/jobs" in res.sites[0].text
    assert res.dropped == []


async def test_a_map_site_whose_line_has_changed_does_not_stand(tmp_path):
    """A 23-day-old map with 159 commits under it is the measured case. The line it recorded has
    moved, and the grep hit that just proved itself is the answer — not the older one."""
    root = tmp_path / "api"; root.mkdir()
    # The route is still there, three lines further down than the map remembers.
    (root / "routes.php").write_text("a\nb\nc\nd\ne\nf\nRoute::get('/api/jobs', …)\n")
    scan = _scan(_side("api", "produces", "routes.php", 4))
    rc = _grep_rc({str(root): "routes.php:7:Route::get('/api/jobs', …)\n"})
    res = await find_impact("/api/jobs", {"api": str(root)}, scan=scan,
                            scan_path=str(tmp_path / "none.json"), run_command=rc)
    assert [(s.file, s.line, s.how) for s in res.sites] == [("routes.php", 7, "search")]
    assert res.dropped == [{"part": "api", "file": "routes.php", "line": 4,
                            "why": "the map recorded it, but the subject is not on that line"}]


async def test_searched_names_only_the_repositories_the_search_reached(tmp_path):
    """`sites=[], searched=['zzz']` reads as "we looked in zzz and found nothing". When the cap ends
    the search before zzz, nobody looked — and recording that as a measurement is the substitution
    §3.1 forbids."""
    first, second = tmp_path / "aaa", tmp_path / "zzz"
    for r in (first, second):
        (r / "src").mkdir(parents=True)
    hits = "".join(f"src/f{i}.ts:{i}:  get('/api/jobs')\n" for i in range(1, 6))
    rc = _grep_rc({str(first): hits, str(second): "src/other.ts:1:  get('/api/jobs')\n"})
    res = await find_impact("/api/jobs", {"aaa": str(first), "zzz": str(second)},
                            scan={"edges": []}, scan_path=str(tmp_path / "none.json"),
                            run_command=rc, cap=3)
    assert res.searched == ["aaa"]
    assert res.capped is True
    assert "zzz" not in res.searched


async def test_the_answer_merges_all_three_sources_without_duplicating_a_place(tmp_path):
    """The map and the search routinely find the SAME line. One place is one site, and the cheapest
    source that found it is the one recorded."""
    root = tmp_path / "site"; (root / "src").mkdir(parents=True)
    (root / "src" / "api.ts").write_text("x\nconst u = '/api/jobs'\n")
    scan = _scan(_side("site", "consumes", "src/api.ts", 2))
    rc = _grep_rc({str(root): "src/api.ts:2:  const u = '/api/jobs'\n"})
    res = await find_impact("/api/jobs", {"site": str(root)}, scan=scan,
                            scan_path=str(tmp_path / "none.json"), run_command=rc)
    assert len(res.sites) == 1
    assert res.sites[0].how == "map"          # the cheapest source that found it
    assert res.parts == ["site"]


async def test_the_search_runs_even_when_the_map_answered(tmp_path):
    """The map is a starting point, never the answer — §2.1. A repository the map knows nothing
    about is exactly the one a contract change breaks silently."""
    root_a, root_b = tmp_path / "api", tmp_path / "worker"
    for r in (root_a, root_b):
        (r / "src").mkdir(parents=True)
    # The map's site has to still hold, or it is dropped rather than trusted — see the two tests
    # below. The point here is the SEARCH running next door regardless.
    (root_a / "routes.php").write_text("a\nb\nc\nRoute::get('/api/jobs')\n")
    (root_b / "src" / "poll.js").write_text("axios.get('/api/jobs')\n")
    scan = _scan(_side("api", "produces", "routes.php", 4))
    rc = _grep_rc({str(root_b): "src/poll.js:1:  axios.get('/api/jobs')\n"})
    res = await find_impact("/api/jobs", {"api": str(root_a), "worker": str(root_b)},
                            scan=scan, scan_path=str(tmp_path / "none.json"), run_command=rc)
    assert res.parts == ["api", "worker"]


async def test_the_result_carries_the_maps_age_and_the_dropped_claims(tmp_path):
    scanfile = tmp_path / "integrations_scan.json"; scanfile.write_text("{}")
    root = tmp_path / "site"; root.mkdir()
    rc = _grep_rc({str(root): "12"})     # the same fake answers rev-list and grep; only age reads it
    res = await find_impact("/api/jobs", {"site": str(root)}, scan={"edges": []},
                            scan_path=str(scanfile), run_command=rc,
                            claims=[{"part": "site", "file": "gone.ts", "line": 1}])
    assert res.age.scanned_at > 0
    assert res.dropped and res.dropped[0]["why"] == "no such file"


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def test_the_search_reads_real_git_grep_output(tmp_path):
    """Everything above fakes `run_command`. This one runs the actual binary, because git's output
    format — `path:line:text`, relative to the repository top level — is what a fake cannot check."""
    root = tmp_path / "repo"; (root / "src").mkdir(parents=True)
    (root / "src" / "api.ts").write_text("const u = '/api/jobs'\n")
    _git(root, "init", "-q", ".")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")

    async def real(argv, cwd):
        # This test's whole point is to run the real git binary, not a fake one.
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)  # noqa: ASYNC221
        return p.stdout

    found = await sites_from_search("/api/jobs", {"repo": str(root)}, run_command=real)
    assert [(s.part, s.file, s.line) for s in found.sites] == [("repo", "src/api.ts", 1)]
    assert "api/jobs" in found.sites[0].text
    assert found.searched == ["repo"]
