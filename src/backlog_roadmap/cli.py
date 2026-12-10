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
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = _build().parse_args(argv)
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

            page = to_html(board, args.status, args.root)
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
