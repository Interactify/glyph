#!/bin/bash
# Builds the two bench projects for the coordinator measurement under the directory given,
# each repository with one base commit. drive.py resets them to that commit before every run.
#   make_projects.sh <root>
set -e
[ -d /opt/homebrew/bin ] && export PATH=/opt/homebrew/bin:$PATH
[ -n "$1" ] || { echo "usage: make_projects.sh <root>" >&2; exit 2; }
# It deletes p1/ and p2/ under the root: only ever under a root it made (the marker) or an empty one.
if [ -d "$1" ] && [ -n "$(ls -A "$1")" ] && [ ! -f "$1/.coordinator-bench" ]; then
    echo "refusing: $1 is not empty and has no bench marker (.coordinator-bench) — it was not made by make_projects.sh" >&2
    exit 1
fi
B=$(mkdir -p "$1" && cd "$1" && pwd)
mk() { mkdir -p "$1"; cd "$1"; git init -q -b main; git config user.email bench@example.com; git config user.name bench; git config commit.gpgsign false; printf '__pycache__/\n.glyph/\n' > .gitignore; }
commit() { git add .gitignore ./*.py; git commit -qm base; }

# --- P1: one repository, a small shop library with unittest tests
# drive.py resets repositories only under a root that carries this file.
touch "$B/.coordinator-bench"
rm -rf "$B/p1"; mk "$B/p1/shop"
cat > cart.py <<'PY'
"""A shopping cart: lines of (sku, unit price in cents, quantity)."""


class Cart:
    def __init__(self):
        self.lines = []

    def add(self, sku: str, unit_cents: int, qty: int = 1) -> None:
        self.lines.append((sku, unit_cents, qty))

    def subtotal(self) -> int:
        return sum(price * qty for _sku, price, qty in self.lines)
PY
cat > inventory.py <<'PY'
"""Stock levels per sku."""


class Inventory:
    def __init__(self, stock: dict[str, int]):
        self.stock = dict(stock)

    def available(self, sku: str) -> int:
        return self.stock.get(sku, 0)
PY
cat > test_cart.py <<'PY'
import unittest
from cart import Cart


class CartTest(unittest.TestCase):
    def test_subtotal(self):
        c = Cart()
        c.add("a", 250, 2)
        c.add("b", 100)
        self.assertEqual(c.subtotal(), 600)


if __name__ == "__main__":
    unittest.main()
PY
cat > test_inventory.py <<'PY'
import unittest
from inventory import Inventory


class InventoryTest(unittest.TestCase):
    def test_available(self):
        self.assertEqual(Inventory({"a": 3}).available("a"), 3)
        self.assertEqual(Inventory({}).available("x"), 0)


if __name__ == "__main__":
    unittest.main()
PY
commit

# --- P2: three repositories side by side under one folder
rm -rf "$B/p2"; mkdir -p "$B/p2"
mk "$B/p2/api"
cat > jobs.py <<'PY'
"""The job API's data: a job is a dict with an id and a title."""

JOBS: list[dict] = []


def create_job(title: str) -> dict:
    job = {"id": len(JOBS) + 1, "title": title}
    JOBS.append(job)
    return job
PY
cat > test_jobs.py <<'PY'
import unittest
import jobs


class JobsTest(unittest.TestCase):
    def setUp(self):
        jobs.JOBS.clear()

    def test_create(self):
        self.assertEqual(jobs.create_job("x"), {"id": 1, "title": "x"})


if __name__ == "__main__":
    unittest.main()
PY
commit
mk "$B/p2/worker"
cat > jobqueue.py <<'PY'
"""The worker's queue: jobs are processed in arrival order."""


def order(jobs: list[dict]) -> list[dict]:
    return list(jobs)
PY
cat > test_jobqueue.py <<'PY'
import unittest
from jobqueue import order


class QueueTest(unittest.TestCase):
    def test_arrival_order(self):
        js = [{"id": 1}, {"id": 2}]
        self.assertEqual(order(js), js)


if __name__ == "__main__":
    unittest.main()
PY
commit
mk "$B/p2/web"
cat > render.py <<'PY'
"""The web front's job list, rendered as plain text lines."""


def job_line(job: dict) -> str:
    return f"#{job['id']} {job['title']}"
PY
cat > test_render.py <<'PY'
import unittest
from render import job_line


class RenderTest(unittest.TestCase):
    def test_line(self):
        self.assertEqual(job_line({"id": 3, "title": "t"}), "#3 t")


if __name__ == "__main__":
    unittest.main()
PY
commit
for d in "$B/p1/shop" "$B/p2/api" "$B/p2/worker" "$B/p2/web"; do (cd "$d" && python3 -m unittest -q 2>&1 | tail -1); done
