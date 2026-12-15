"""What a change in a repository IS, by its paths (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md §3).

Pure functions over paths — no I/O. The categories once decided whether a fix waited for a go; since
30/11 Fix on beta solves an issue without waiting, and they decide what a fix may not write itself
(a check definition, agent/desk_kinds.py) and how a proof is judged (desk_proof.py). Who may steer the
desk (WRITE_PERMISSIONS) is here too."""
from __future__ import annotations

import fnmatch
import posixpath
from dataclasses import dataclass, field

WRITE_PERMISSIONS = {"admin", "maintain", "write"}

#: Folders whose files are tests, and file-name shapes that are tests in any folder.
TEST_DIRS = {"tests", "test", "__tests__", "spec", "specs"}
TEST_PATTERNS = ("*.test.*", "*.spec.*", "*_test.*", "test_*.py", "*Test.php", "*_spec.rb")

#: Files that decide WHAT a check runs. A fix that edits one could make its own proof pass ("test":
#: "true"), so they count as sensitive and the proof runs with the branch's own copy of them.
CHECK_DEFINITION_FILES = ("package.json", "composer.json", "pyproject.toml", "setup.cfg", "tox.ini",
                          "Makefile", "phpunit.xml", "phpunit.xml.dist")
CHECK_DEFINITION_PATTERNS = ("jest.config.*", "vitest.config.*", "eslint.config.*", ".eslintrc*",
                             "tsconfig*.json", "pytest.ini", "phpstan.neon*", "psalm.xml")

_LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "composer.lock", "poetry.lock",
              "pipfile.lock", "gemfile.lock", "cargo.lock", "go.sum", "uv.lock"}
#: category → words; a path is in the category when one of its folder or file names contains a word.
_WORDS = {
    "auth": ("auth", "login", "logout", "signin", "signup", "session", "permission", "role", "password",
             "oauth", "jwt", "sso", "acl", "policies"),
    "payment": ("payment", "billing", "invoice", "subscription", "stripe", "paypal", "checkout"),
    "migrations": ("migration", "migrate"),
}
_DEPLOY_NAMES = ("deploy", "deployment", "infra", "terraform", "k8s", "helm", "nginx", "dockerfile",
                 "docker-compose", "compose.yml", "compose.yaml", "procfile")
_SCHEMA_FILES = {"schema.prisma", "schema.sql", "structure.sql", "schema.rb"}
_CI = {".github", ".circleci", ".gitlab-ci.yml", "jenkinsfile", ".travis.yml", "azure-pipelines.yml",
       "bitbucket-pipelines.yml"}


def _parts(path: str) -> list[str]:
    return [p for p in (path or "").replace("\\", "/").split("/") if p]


def is_test_file(path: str) -> bool:
    parts = _parts(path)
    if not parts:
        return False
    if any(p.lower() in TEST_DIRS for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatchcase(parts[-1], pat) for pat in TEST_PATTERNS)


def _is_check_definition(base: str) -> bool:
    return base in CHECK_DEFINITION_FILES or any(fnmatch.fnmatchcase(base, p) for p in CHECK_DEFINITION_PATTERNS)


def categories(paths: list[str]) -> set[str]:
    """The sensitive categories `paths` touch: migrations, auth, payment, deploy, ci, lockfile, env,
    check-definition."""
    found: set[str] = set()
    for path in paths or []:
        parts = _parts(path)
        if not parts:
            continue
        base, low = parts[-1], [p.lower() for p in parts]
        lbase = base.lower()
        if lbase in _LOCKFILES:
            found.add("lockfile")
            continue
        if _is_check_definition(base):
            found.add("check-definition")
            continue
        if lbase == ".env" or lbase.startswith(".env.") or lbase.endswith(".env"):
            found.add("env")
        if any(p in _CI for p in low):
            found.add("ci")
        if lbase in _SCHEMA_FILES:
            found.add("migrations")
        if any(p.startswith(_DEPLOY_NAMES) or posixpath.splitext(p)[1] == ".tf" for p in low):
            found.add("deploy")
        for cat, words in _WORDS.items():
            if any(w in p for p in low for w in words):
                found.add(cat)
    return found


@dataclass
class DiffStats:
    files: list[str] = field(default_factory=list)
    lines: int = 0


@dataclass
class Proof:
    ran: bool
    check: str
    failed_before: bool
    passed_after: bool
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.ran and self.failed_before and self.passed_after
