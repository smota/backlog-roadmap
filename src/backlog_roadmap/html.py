"""Self-contained HTML card graph. No network, no build step, no dependencies.

Markup, styles, and scripts live in the packaged ``web/`` directory and are
loaded through ``importlib.resources``. Pages are assembled through explicit
``{{slot}}`` placeholders, and the Content-Security-Policy allows only the
SHA-256 hashes of the inline ``<style>`` and ``<script>`` blocks.
"""

from __future__ import annotations

import base64
import hashlib
import html as html_mod
import json
import re
from importlib import resources
from typing import NamedTuple

from .analysis import analyze
from .model import Board
from .presentation import BoardPayload, BodyMode, build_board_payload

_SLOT_RE = re.compile(r"\{\{(\w+)\}\}")


class Page(NamedTuple):
    """An assembled page and the CSP that matches its inline blocks."""

    html: str
    csp: str


def load_asset(*parts: str) -> str:
    """Read a packaged ``web/`` asset as text with normalized newlines."""
    node = resources.files("backlog_roadmap").joinpath("web", *parts)
    return node.read_text(encoding="utf-8").replace("\r\n", "\n")


def fill(template: str, **slots: str) -> str:
    """Replace every ``{{name}}`` slot in one pass; unknown or missing slots raise."""
    found = set(_SLOT_RE.findall(template))
    if found != set(slots):
        raise ValueError(f"template slots {sorted(found)} do not match {sorted(slots)}")
    return _SLOT_RE.sub(lambda m: slots[m.group(1)], template)


def csp_hash(block: str) -> str:
    digest = hashlib.sha256(block.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def build_csp(*, style: str, script: str | None = None, live: bool = False) -> str:
    """CSP from the exact text of the inline blocks. ``connect-src`` only when live."""
    parts = ["default-src 'none'", f"style-src {csp_hash(style)}"]
    if script is not None:
        parts.append(f"script-src {csp_hash(script)}")
    if live:
        parts.append("connect-src 'self'")
    return "; ".join(parts)


def _join(chunks: list[str]) -> str:
    return "\n".join(c.strip("\n") for c in chunks)


def _escape_json(data: BoardPayload) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    # "<" as \u003c keeps task text from closing the script block or opening a comment
    return payload.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def build_payload(
    board: Board,
    statuses: list[str] | None = None,
    root: str | None = None,
    *,
    body_mode: BodyMode = "inline",
) -> BoardPayload:
    """Analysis plus per-task card data, limited to the tasks the filters keep."""
    return build_board_payload(board, analyze(board), statuses, root, body_mode=body_mode)


def render_board_page(
    data: BoardPayload,
    *,
    live: bool = False,
    title: str | None = None,
    index_url: str | None = None,
) -> Page:
    """Assemble a board page from a prepared payload."""
    styles = [load_asset("styles", "board.css")]
    scripts = ['"use strict";']
    if live:
        styles.append(load_asset("styles", "live.css"))
        scripts.append(load_asset("scripts", "live.js"))
    scripts.append(load_asset("scripts", "board.js"))
    style_text = _join(styles)
    script_text = _join(scripts)
    # The template wraps each slot in newlines; the browser hashes that exact text.
    style, script = f"\n{style_text}\n", f"\n{script_text}\n"
    csp = build_csp(style=style, script=script, live=live)
    esc_title = html_mod.escape(title, quote=True) if title else ""
    back = ""
    if index_url is not None:
        back = f'<a class="back" href="{html_mod.escape(index_url, quote=True)}">\u2190 Boards</a>\n'
    page = fill(
        load_asset("board.html"),
        csp=csp,
        title=f"{esc_title} \u2014 Backlog roadmap" if title else "Backlog roadmap",
        style=style_text,
        back_link=back,
        heading=esc_title if title else "Backlog roadmap",
        data=_escape_json(data),
        script=script_text,
    )
    return Page(page, csp)


def render_index_page(body: str) -> Page:
    """Assemble the board index page. ``body`` must already be escaped HTML."""
    style_text = _join([load_asset("styles", "index.css")])
    csp = build_csp(style=f"\n{style_text}\n")
    page = fill(load_asset("index.html"), csp=csp, style=style_text, body=body)
    return Page(page, csp)


def to_html(
    board: Board,
    statuses: list[str] | None = None,
    root: str | None = None,
    *,
    body_mode: BodyMode = "inline",
    live_reload: dict[str, str] | None = None,
    title: str | None = None,
    index_url: str | None = None,
    analysis=None,
) -> str:
    return render_html_page(
        board,
        statuses,
        root,
        body_mode=body_mode,
        live_reload=live_reload,
        title=title,
        index_url=index_url,
        analysis=analysis,
    ).html


def render_html_page(
    board: Board,
    statuses: list[str] | None = None,
    root: str | None = None,
    *,
    body_mode: BodyMode = "inline",
    live_reload: dict[str, str] | None = None,
    title: str | None = None,
    index_url: str | None = None,
    analysis=None,
) -> Page:
    """Render a board page. Pass a cached ``analysis`` to skip recomputing it."""
    res = analysis if analysis is not None else analyze(board)
    data = build_board_payload(board, res, statuses, root, body_mode=body_mode)
    if live_reload is not None:
        data["live_reload"] = dict(live_reload)  # type: ignore[typeddict-item]
    return render_board_page(data, live=live_reload is not None, title=title, index_url=index_url)
