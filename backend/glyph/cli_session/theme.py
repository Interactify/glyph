"""The CLI's colours, from the same theme files as the web app.

A theme is ONE source (spec §1.2): `frontend/src/themes/<id>.json` with a `tokens` block (the web's
CSS custom properties) and an `ansi` block (16 terminal roles). The CLI needs only a handful of
ROLES — text, dim, accent, the tool name, sub-agents, ok/warn/error — and each reads the TOKEN the
web uses for the same job, else Tokyo Night's. Never the `ansi` block: that is the raw palette, and
the web lifted several tokens away from it for contrast (Tokyo Night's --faint #737aa2 → #8188b1,
--danger #f7768e → #dba1c3), so a role read from it would be the colour that failed the check. The
`ansi` block colours only what is genuinely terminal palette: code blocks. A theme file that is
missing, unreadable or names a colour that is not a colour never breaks the terminal: that value
falls back and everything else in the file still counts.

rich downgrades these truecolor values to 256 or 16 colours by itself when the terminal has fewer.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from rich.style import Style
from rich.theme import Theme

DEFAULT_THEME = "tokyo-night"

# role -> the web tokens to try, in order
_ROLES: dict[str, tuple[str, ...]] = {
    "text": ("text",),
    "muted": ("muted",),
    "dim": ("faint",),
    "accent": ("accent",),
    "tool": ("accent-2", "info"),
    "agent": ("purple",),
    "ok": ("success",),
    "warn": ("warn",),
    "error": ("danger",),
    "bg": ("bg",),
    "border": ("border-soft", "border"),
}
_ANSI = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white",
         "brightblack", "brightred", "brightgreen", "brightyellow", "brightblue", "brightmagenta",
         "brightcyan", "brightwhite")

# Tokyo Night — the token values of frontend/src/themes/tokyo-night.json (feat/redesign), the
# fallback for every role. A test holds this table to that file.
TOKYO_NIGHT: dict[str, str] = {
    "text": "#c0caf5",
    "muted": "#a9b1d6",
    "dim": "#8188b1",           # --faint: the palette's #737aa2 lifted to pass AA on --bg
    "accent": "#7aa2f7",
    "tool": "#7dcfff",
    "agent": "#bb9af7",
    "ok": "#9ece6a",
    "warn": "#e0af68",
    "error": "#dba1c3",         # --danger: the palette's #f7768e lifted for contrast
    "bg": "#1a1b26",
    "border": "#3b4261",
}
# ...and its `ansi` block, the raw palette — for code blocks only.
TOKYO_NIGHT_ANSI: dict[str, str] = {
    "black": "#15161e", "red": "#f7768e", "green": "#9ece6a", "yellow": "#e0af68",
    "blue": "#7aa2f7", "magenta": "#bb9af7", "cyan": "#7dcfff", "white": "#a9b1d6",
    "brightblack": "#414868", "brightred": "#f7768e", "brightgreen": "#9ece6a",
    "brightyellow": "#e0af68", "brightblue": "#7aa2f7", "brightmagenta": "#bb9af7",
    "brightcyan": "#7dcfff", "brightwhite": "#c0caf5",
}

_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")  # a theme id names a file — never a path


def default_themes_dir() -> Path:
    """The web app's theme files, read from the repo (backend/glyph/cli_session → repo root)."""
    return Path(__file__).resolve().parents[3] / "frontend" / "src" / "themes"


def theme_ids(themes_dir: Path | None = None) -> list[str]:
    """The themes there are: one per file in the themes folder, and Tokyo Night when it is empty."""
    folder = themes_dir if themes_dir is not None else default_themes_dir()
    try:
        ids = sorted(p.stem for p in folder.glob("*.json"))
    except OSError:
        ids = []
    return ids or [DEFAULT_THEME]


def _norm(key: str) -> str:
    """`--accent-2` and `accent-2` are one token; `brightBlack` and `bright_black` one ANSI role."""
    return key.strip().lstrip("-").lower()


def _colour(v: object) -> str | None:
    """A `#rgb`/`#rrggbb` value as `#rrggbb` (the only hex form rich parses), else None."""
    if not isinstance(v, str) or not _HEX.match(v.strip()):
        return None
    h = v.strip().lower()
    return "#" + "".join(ch * 2 for ch in h[1:]) if len(h) == 4 else h


@dataclass(frozen=True)
class CliTheme:
    id: str
    name: str
    dark: bool
    colors: dict[str, str] = field(default_factory=dict)
    ansi: dict[str, str] = field(default_factory=lambda: dict(TOKYO_NIGHT_ANSI))

    def style(self, role: str, **kw) -> Style:
        return Style(color=self.colors[role], **kw)

    @property
    def rich_theme(self) -> Theme:
        """Styles rich's Markdown reads by name — headings in the sub-agent purple, inline code in
        the warning colour, as on the approved artboard."""
        c = self.colors
        return Theme({
            "markdown.h1": Style(color=c["agent"], bold=True),
            "markdown.h2": Style(color=c["agent"], bold=True),
            "markdown.h3": Style(color=c["agent"], bold=True),
            "markdown.h4": Style(color=c["agent"], bold=True),
            "markdown.h5": Style(color=c["agent"]),
            "markdown.h6": Style(color=c["agent"], italic=True),
            "markdown.code": Style(color=c["warn"]),
            "markdown.link": Style(color=c["accent"]),
            "markdown.link_url": Style(color=c["accent"], underline=True),
            "markdown.item.bullet": Style(color=c["dim"]),
            "markdown.item.number": Style(color=c["dim"]),
            "markdown.block_quote": Style(color=c["muted"]),
            "markdown.hr": Style(color=c["border"]),
            "markdown.table.border": Style(color=c["border"]),
            "markdown.table.header": Style(color=c["accent"], bold=True),
        }, inherit=True)

    @property
    def syntax_theme(self):
        """Code blocks in the theme's terminal palette (its `ansi` block), with no background of
        their own (a rich ANSISyntaxTheme — imported here, as pygments is only needed once there is
        code to show). Comments are the one exception: they are prose to read, so they take the
        dim TEXT colour — the palette's bright black is far below AA on the background."""
        from rich.syntax import ANSISyntaxTheme
        from pygments.token import (Comment, Keyword, Name, Number, Operator, Punctuation,
                                    String, Token)
        a = self.ansi
        return ANSISyntaxTheme({
            Token: Style(color=a["brightwhite"]),
            Comment: Style(color=self.colors["dim"], italic=True),
            Keyword: Style(color=a["magenta"]),
            Name.Builtin: Style(color=a["cyan"]),
            Name.Function: Style(color=a["blue"]),
            Name.Class: Style(color=a["yellow"]),
            String: Style(color=a["green"]),
            Number: Style(color=a["yellow"]),
            Operator: Style(color=a["cyan"]),
            Punctuation: Style(color=a["white"]),
        })


def _fallback() -> CliTheme:
    return CliTheme(DEFAULT_THEME, "Tokyo Night", True, dict(TOKYO_NIGHT), dict(TOKYO_NIGHT_ANSI))


def load_theme(theme_id: str | None = None, *, themes_dir: Path | None = None) -> CliTheme:
    """The theme `theme_id` from `<themes_dir>/<id>.json`, or Tokyo Night when there is none."""
    theme_id = theme_id or DEFAULT_THEME
    if not _ID.match(theme_id):
        return _fallback()
    folder = themes_dir if themes_dir is not None else default_themes_dir()
    try:
        data = json.loads((folder / f"{theme_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _fallback()
    if not isinstance(data, dict):
        return _fallback()
    tokens = {_norm(k): v for k, v in (data.get("tokens") or {}).items()} \
        if isinstance(data.get("tokens"), dict) else {}
    ansi = {_norm(k).replace("_", ""): v for k, v in (data.get("ansi") or {}).items()} \
        if isinstance(data.get("ansi"), dict) else {}
    colors = {role: next((c for c in (_colour(tokens.get(k)) for k in keys) if c), None)
              or TOKYO_NIGHT[role] for role, keys in _ROLES.items()}
    palette = {k: _colour(ansi.get(k)) or TOKYO_NIGHT_ANSI[k] for k in _ANSI}
    return CliTheme(
        id=str(data.get("id") or theme_id),
        name=str(data.get("name") or theme_id),
        dark=bool(data.get("dark", True)),
        colors=colors,
        ansi=palette,
    )
