"""What a terminal SHOWS after a stream of output — for the inline CLI's render tests.

rich's recorded text keeps every frame a Live region ever drew: a streamed answer refreshed ten
times appears ten times in `export_text()`, although the terminal erased nine of them. The only
honest assertion is on the screen, so this replays the raw output the way a terminal does — the
handful of controls rich emits (CR, LF, cursor up/down, erase line, SGR colour) — and keeps the
colour of every cell so a test can ask what colour a glyph was drawn in.
"""
from __future__ import annotations

import re

_CSI = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])")
_OSC = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)", re.S)


class Screen:
    def __init__(self, raw: str) -> None:
        self.rows: list[list[tuple[str, str | None, bool]]] = [[]]
        self.row = 0
        self.col = 0
        self._fg: str | None = None
        self._bold = False
        self._feed(_OSC.sub("", raw))

    # ---- the terminal -------------------------------------------------
    def _line(self) -> list:
        while len(self.rows) <= self.row:
            self.rows.append([])
        return self.rows[self.row]

    def _put(self, ch: str) -> None:
        line = self._line()
        while len(line) < self.col:
            line.append((" ", None, False))
        cell = (ch, self._fg, self._bold)
        if self.col < len(line):
            line[self.col] = cell
        else:
            line.append(cell)
        self.col += 1

    def _sgr(self, params: str) -> None:
        nums = [int(p) if p else 0 for p in params.split(";")] if params else [0]
        i = 0
        while i < len(nums):
            n = nums[i]
            if n == 0:
                self._fg, self._bold = None, False
            elif n == 1:
                self._bold = True
            elif n == 22:
                self._bold = False
            elif n == 39:
                self._fg = None
            elif n in (38, 48) and i + 1 < len(nums) and nums[i + 1] == 2:
                if n == 38:
                    r, g, b = nums[i + 2:i + 5]
                    self._fg = f"#{r:02x}{g:02x}{b:02x}"
                i += 4
            elif n in (38, 48) and i + 1 < len(nums) and nums[i + 1] == 5:
                i += 2
            i += 1

    def _feed(self, raw: str) -> None:
        pos = 0
        while pos < len(raw):
            m = _CSI.match(raw, pos)
            if m:
                params, cmd = m.group(1), m.group(2)
                n = int(params) if params.isdigit() else 1
                if cmd == "m":
                    self._sgr(params)
                elif cmd == "A":
                    self.row = max(0, self.row - n)
                elif cmd == "B":
                    self.row += n
                elif cmd == "G":
                    self.col = n - 1
                elif cmd == "K":
                    line = self._line()
                    mode = int(params) if params.isdigit() else 0
                    if mode == 2:
                        line.clear()
                    elif mode == 0:
                        del line[self.col:]
                # ?25l / ?25h (cursor visibility) and the rest change nothing on screen
                pos = m.end()
                continue
            ch = raw[pos]
            pos += 1
            if ch == "\n":
                self.row += 1
                self.col = 0
                self._line()
            elif ch == "\r":
                self.col = 0
            elif ch == "\x1b":
                continue
            else:
                self._put(ch)

    # ---- what a test asks ----------------------------------------------
    @property
    def lines(self) -> list[str]:
        out = ["".join(c for c, _, _ in row).rstrip() for row in self.rows]
        while out and not out[-1]:
            out.pop()
        return out

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def _cell(self, needle: str) -> tuple[str, str | None, bool]:
        for row in reversed(self.rows):
            s = "".join(c for c, _, _ in row)
            i = s.rfind(needle)
            if i >= 0:
                return row[i]
        raise AssertionError(f"{needle!r} is not on screen:\n{self.text}")

    def fg(self, needle: str) -> str | None:
        """The colour the first character of the LAST occurrence of `needle` was drawn in."""
        return self._cell(needle)[1]

    def is_bold(self, needle: str) -> bool:
        return self._cell(needle)[2]
