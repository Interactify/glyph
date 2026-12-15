"""A run may not end without handing the session its status back.

Three times in one week a tail that an early `return` can skip has cost something: the
`_plan_sessions` mark outliving its plan, the project lead's settings, and — the one a user hit —
declining to start a freshly written plan, which returned from inside `_run` and left the row
reading `running` for ever. The Run plan button was then dead, with no way back from inside the app.

`_finish_run` sits AFTER `_run`'s try/finally, so `finally` does not protect it. This asserts the
invariant directly on the syntax tree: every `return` that belongs to `_run` ITSELF (not to one of
the many closures defined inside it) must be preceded by the tail, or by an explicit status write.
"""
import ast
import inspect
from pathlib import Path


def _run_node():
    src = Path(inspect.getfile(_import_engine())).read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name == "_run":
            return node, src
    raise AssertionError("Engine._run not found")


def _import_engine():
    from glyph.agent import engine
    return engine


def test_every_exit_from_a_run_settles_the_session():
    run, src = _run_node()

    nested = set()
    for n in ast.walk(run):
        if n is not run and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for c in ast.walk(n):
                nested.add(id(c))

    own_returns = sorted(n.lineno for n in ast.walk(run)
                         if isinstance(n, ast.Return) and id(n) not in nested)
    assert own_returns, "the shape of this test assumes _run has returns; it no longer does"

    lines = src.splitlines()
    for ln in own_returns:
        window = "\n".join(lines[max(0, ln - 12):ln])
        settled = ("_finish_run(" in window
                   or "set_session_status(" in window)
        assert settled, (
            f"engine.py:{ln} returns from _run without settling the session first. "
            "_finish_run is after the try/finally, so returning here leaves the row saying "
            "`running`: the Run plan button stays disabled and nothing inside the app can "
            "clear it. Fall through to the tail instead of returning.")
