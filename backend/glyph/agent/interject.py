"""Speaking to a plan while it runs.

A message sent during a run went to the back of the queue, and the queue is the plan — so the answer
came after the whole thing finished. On a six-day run that is not a delay, it is a different
product: the complaint this whole line of work started from was that Glyph does not feel like
talking to someone, and being unable to say anything for three days is the sharpest form of it.

Concurrency was never the ask. The queue has one worker, and a local model server takes one call at
a time by default (its limiter in glyph/model_servers.py), so it could not answer while it worked. What it
CAN do is answer at the next task boundary — the same seam `should_pause` uses — which turns the
wait into "until this task finishes". Measured on the real run, that is a couple of minutes rather
than three days.

Who answers is the coordinator (agent/coordinator.py), at the next boundary — the conversation's own
model, which may also act on what was said through its plan tools. This module is only the mailbox:
it never drops a message, and a message whose answer failed goes back to the front.
"""
from __future__ import annotations


class Interjection:
    """What the human said, waiting for a turn to answer it.

    A list rather than a slot: two questions asked before the run reaches a boundary are two
    questions, and quietly dropping one is the failure this exists to remove.

    Taking is not answering. A taken message is held as TAKEN until the turn that took it either
    gives it back (`put_back`, the answer failed) or is done with it (`settle`); only then is it
    gone. Each message may carry the id of its row in the database (Engine keeps the mailbox
    there): `on_settled(ids)` is told which rows are answered. What is still waiting or still
    taken when a run ends is the run's to queue (Engine.settle_interjections)."""

    def __init__(self, on_settled=None) -> None:
        self._waiting: list[tuple[str, str | None]] = []
        self._taken: list[tuple[str, str | None]] = []
        self.on_settled = on_settled
        self._arrived = None
        #: Rows answered in this mailbox's life: their deletes may not have landed yet.
        self.answered: set[str] = set()
        #: Counts what the person PUT (not what was given back): a reply that could not be given is
        #: tried again only once something new was said, or at the next boundary.
        self.version = 0

    @property
    def arrived(self):
        """Set while something is waiting: a run waiting on other work wakes for it."""
        import asyncio
        if self._arrived is None:
            self._arrived = asyncio.Event()
            if self._waiting:
                self._arrived.set()
        return self._arrived

    def _flag(self) -> None:
        if self._arrived is not None:
            if self._waiting:
                self._arrived.set()
            else:
                self._arrived.clear()

    def put(self, text: str, id: str | None = None) -> None:
        t = (text or "").strip()
        if t:
            self._waiting.append((t, id))
            self.version += 1
            self._flag()

    def take(self) -> list[str]:
        """Everything waiting, oldest first — held as taken until it is settled or put back."""
        out, self._waiting = self._waiting, []
        self._taken.extend(out)
        self._flag()
        return [t for t, _ in out]

    def put_back(self, text: str) -> None:
        """Return a question to the front of the queue because answering it failed.

        Taking empties the mailbox, and the model call happens after. Without this, a boundary whose
        answer fell over loses the question outright — it is never retried at any later boundary, and
        the person who asked it just never hears back. The message keeps its row when it was taken
        (several taken at once and given back as one text keep the first one's)."""
        t = (text or "").strip()
        if not t:
            return
        mine = [x for x in self._taken if x[0] == t or x[0] in t]
        self._taken = [x for x in self._taken if x not in mine]
        rest = [x[1] for x in mine[1:] if x[1]]
        self._waiting.insert(0, (t, mine[0][1] if mine else None))
        if rest and self.on_settled is not None:
            self.on_settled(rest)          # folded into the first: one row stands for the text
        self._flag()

    def settle(self) -> None:
        """The turn that took messages is done with them: they are answered."""
        ids = [i for _, i in self._taken if i]
        self._taken = []
        self.answered.update(ids)
        if ids and self.on_settled is not None:
            self.on_settled(ids)

    def unsettled(self) -> list[tuple[str, str | None]]:
        """Everything not yet answered — waiting or taken — and empty the mailbox of it."""
        out = self._taken + self._waiting
        self._taken, self._waiting = [], []
        self._flag()
        return out

    async def wait(self, timeout: float | None = None) -> bool:
        """True as soon as something is waiting; False after `timeout`."""
        import asyncio
        if self._waiting:
            return True
        try:
            async with asyncio.timeout(timeout):
                await self.arrived.wait()
        except TimeoutError:
            return False
        return bool(self._waiting)

    def __bool__(self) -> bool:
        return bool(self._waiting)


def pending_question(box: "Interjection | None") -> str | None:
    """Everything said since the last boundary, as one question — or None."""
    if box is None:
        return None
    said = box.take()
    if not said:
        return None
    return "\n".join(said)
