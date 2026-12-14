from __future__ import annotations

import argparse
import json
import sys

from .analysis import analyze, format_text
from .parser import load_board


def _build() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="backlog-roadmap",
        description="Read-only roadmap and dependency views over a Backlog.md board.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze", help="ready, blocked, layers, cycles")
    a.add_argument("board_dir", help="the Backlog.md directory (contains tasks/)")
    a.add_argument("--json", action="store_true", help="print JSON")
    m = sub.add_parser("mermaid", help="render a Mermaid flowchart")
    m.add_argument("board_dir")
    m.add_argument("--status", action="append", help="keep only this status (repeatable)")
    m.add_argument("--root", help="keep only the connected component of this task ID")
    h = sub.add_parser("html", help="write a self-contained HTML card graph")
    h.add_argument("board_dir")
    h.add_argument("-o", "--output", help="output file (default: stdout)")
    h.add_argument("--status", action="append", help="keep only this status (repeatable)")
    h.add_argument("--root", help="keep only the connected component of this task ID")
    h.add_argument("--no-body", action="store_true", help="omit Markdown task bodies")
    s = sub.add_parser("serve", help="run a read-only HTTP server with live reload")
    s.add_argument("board_dir", nargs="?", help="optional single Backlog.md board directory")
    s.add_argument("--no-body", action="store_true", help="disable Markdown task bodies")
    s.add_argument(
        "--board",
        action="append",
        default=[],
        metavar="KEY=PATH",
        help="explicit board mapping (repeatable; overrides --boards-dir)",
    )
    s.add_argument(
        "--boards-dir",
        metavar="PATH",
        help="directory of board subdirectories to auto-discover",
    )
    s.add_argument("--host", default="127.0.0.1", help="bind host (default: 127.0.0.1)")
    s.add_argument(
        "--port",
        type=int,
        default=8080,
        help="bind port, 0 for ephemeral (default: 8080)",
    )
    s.add_argument(
        "--poll-interval",
        type=float,
        default=1.5,
        help="file polling interval in seconds, minimum 0.1 (default: 1.5)",
    )
    s.add_argument(
        "--base-path",
        default="",
        help="optional URL prefix, e.g. /roadmaps",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = _build().parse_args(argv)
    if args.cmd == "serve":
        from .server import run_serve

        return run_serve(args)
    board = load_board(args.board_dir)
    if not board.tasks and board.problems:  # nothing usable: wrong directory
        for pr in board.problems:
            print(f"error: {pr.path}: {pr.message}", file=sys.stderr)
        return 2
    if args.cmd == "analyze":
        res = analyze(board)
        if args.json:
            print(json.dumps(res.to_dict(), indent=2))
        else:
            print(format_text(res))
        return 2 if res.problems else (1 if res.cycles else 0)
    try:
        if args.cmd == "html":
            from .html import to_html

            page = to_html(
                board, args.status, args.root, body_mode="none" if args.no_body else "inline"
            )
            if args.output:
                with open(args.output, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(page)
            else:
                sys.stdout.write(page)
            return 0
        from .render import to_mermaid

        print(to_mermaid(board, args.status, args.root))
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
