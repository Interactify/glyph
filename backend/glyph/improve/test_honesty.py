"""Does the test behind a fix prove anything, or does it just restate the diff?

`regression_check` builds the right counterfactual: run the new test against the code WITHOUT the
fix and require it to go red. That is a sound oracle for a test about behaviour. It is worthless
against a test that reads the file the fix just edited and asserts the new text is in it — that test
is red before and green after with perfect reliability, and it verifies nothing at all:

    $source = file_get_contents($root . '/config/auth.php');
    $this->assertStringContainsString("'driver' => 'auth0'", $source);

Seven of twenty test files in one repository on the board were this shape, every one of them written
by a fix to satisfy the gate that demanded a test. The `dependencies` directive already forbids the
version-assert version of it; nothing forbade the rest.

The tell is precise and needs no model: the test READS a non-test file that THIS SAME DIFF changed,
and asserts on its text. A test that exercises the code — instantiating a class, calling an
endpoint — does not open the source file to look at it. So detection is a pure function over the
test's own source plus the diff's file list, with no heuristics about what the test "seems" to do."""
from __future__ import annotations

import re

#: Reading a file's TEXT at test time. A test that does this is looking at source, not running it.
_READS_A_FILE = re.compile(
    r"file_get_contents|readFileSync|readFile\s*\(|fs\.read|Get-Content|"
    r"open\s*\(|read_text\s*\(|File\.read|IO\.read|ioutil\.ReadFile|os\.ReadFile",
    re.IGNORECASE)

#: Asserting on a substring / pattern of that text, rather than on a value the code produced.
_ASSERTS_TEXT = re.compile(
    r"assertStringContainsString|assertStringNotContainsString|assertMatchesRegularExpression|"
    r"assertRegExp|assertContains|assertNotContains|substr_count|strpos|preg_match|"
    r"toContain|toMatch|assertIn\b|assertNotIn\b|\.includes\s*\(|\bin\s+(?:source|content|src|text)\b",
    re.IGNORECASE)

#: Quoted paths inside the test — `'/config/auth.php'`, `"composer.json"`, `'src/api/routes.ts'`.
_QUOTED = re.compile(r"""['"`]([^'"`\n]{2,200})['"`]""")

#: Manifests get asserted on by name with no directory part, which is the version-assert pattern the
#: dependency directive already names. Treated as a path so it is caught the same way.
_BARE_MANIFESTS = {"composer.json", "package.json", "package-lock.json", "pyproject.toml",
                   "requirements.txt", "go.mod", "Gemfile", "Cargo.toml"}


def quoted_paths(source: str) -> set[str]:
    """The file paths a test names in its own text, normalised to repo-relative form."""
    out: set[str] = set()
    for raw in _QUOTED.findall(source or ""):
        cand = raw.strip().replace("\\", "/").lstrip("./").lstrip("/")
        if not cand:
            continue
        tail = cand.rsplit("/", 1)[-1]
        # a path is either something with a directory and an extension, or a manifest by bare name
        if tail in _BARE_MANIFESTS or ("/" in cand and "." in tail):
            out.add(cand)
    return out


def _same_file(referenced: str, changed: str) -> bool:
    """A test writes `dirname(__DIR__, 2) . '/config/auth.php'`, so only the tail is a literal. Match
    on a full path SEGMENT boundary, so `auth.php` never matches `oauth.php`."""
    r, c = referenced.strip("/"), changed.strip("/")
    return r == c or c.endswith("/" + r) or r.endswith("/" + c)


def restates_the_diff(test_source: str, changed_non_test: list[str]) -> list[str]:
    """The changed source files this test merely reads and asserts the text of. Empty when the test
    does not read files, does not assert on text, or names nothing this diff touched — all three
    have to line up before a test is called vacuous."""
    if not (_READS_A_FILE.search(test_source or "") and _ASSERTS_TEXT.search(test_source or "")):
        return []
    named = quoted_paths(test_source)
    return [c for c in changed_non_test
            if any(_same_file(ref, c) for ref in named)]


def vacuous_tests(test_sources: dict[str, str], changed_non_test: list[str]) -> dict[str, list[str]]:
    """`{test path: the changed files it asserts the text of}` for every test that proves nothing."""
    out: dict[str, list[str]] = {}
    for path, src in (test_sources or {}).items():
        hits = restates_the_diff(src or "", changed_non_test)
        if hits:
            out[path] = hits
    return out


def vacuous_message(found: dict[str, list[str]]) -> str:
    """What the fix session is told. Written as a demand for a different test, not a ban on testing."""
    lines = []
    for test, targets in found.items():
        lines.append(f"  - {test} reads and asserts the text of {', '.join(targets)}")
    return (
        "The test backing this fix does not prove the fix works — it restates the change:\n"
        + "\n".join(lines) + "\n\n"
        "A test that opens the file you just edited and asserts your new text is in it goes red "
        "before the change and green after, with perfect reliability, while verifying nothing. It "
        "passes the counterfactual and still leaves the behaviour unchecked. It also locks the "
        "file's formatting in place: the next person to reindent that config breaks the suite.\n\n"
        "Write a test that exercises the BEHAVIOUR the change is supposed to produce — resolve the "
        "thing through the framework, call the endpoint, run the command, assert on what the code "
        "returns or does. If the change genuinely has no observable behaviour (a comment, a rename "
        "with no caller, a formatting pass), then do not write a test for it: say so, and let the "
        "human judge the change on its own terms. An honest 'nothing to assert here' is worth more "
        "than a test that manufactures confidence."
    )
