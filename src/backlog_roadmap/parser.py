from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .model import Board, Problem, Task

_FM = re.compile(r"\A﻿?---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_ID_FROM_NAME = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*-\d+(?:\.\d+)*)\b")

# (subdirectory relative to the board, source flag)
_LOCATIONS = [("tasks", "tasks"), ("completed", "completed"), ("archive/tasks", "archive")]


def _norm(value: Any) -> str:
    return str(value).strip().upper()


def _as_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str) and "," in value:
        return [p for p in (x.strip() for x in value.split(",")) if p]
    return [value]


def _markdown_body(text: str) -> str:
    lines = text.split("\n")
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[start:end])


def _releases(data: dict[str, Any], labels: list[str]) -> list[str]:
    candidates = []
    for key in ("release", "milestone"):
        value = data.get(key)
        candidates.extend(value if isinstance(value, list) else [value])
    for label in labels:
        label = label.strip()
        if label.casefold().startswith("release:"):
            candidates.append(label[len("release:") :])

    by_name: dict[str, str] = {}
    for value in candidates:
        if isinstance(value, (str, int, float, date)):
            name = str(value).strip()
            if name:
                by_name.setdefault(name.casefold(), name)
    return list(by_name.values())


def parse_task_file(path: Path, source: str = "tasks") -> Task:
    """Parse one task file. Raises ValueError on malformed content."""
    text = path.read_text(encoding="utf-8", errors="replace")
    m = _FM.match(text)
    if not m:
        raise ValueError("no front matter block")
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML: {str(exc).splitlines()[0]}") from exc
    if not isinstance(data, dict):
        raise ValueError("front matter is not a mapping")
    raw_id = data.get("id")
    if raw_id in (None, ""):
        n = _ID_FROM_NAME.match(path.stem)
        if not n:
            raise ValueError("missing id")
        raw_id = n.group(1)
    parent = data.get("parent_task_id", data.get("parentTaskId"))
    ordinal = data.get("ordinal")
    try:
        ordinal = float(ordinal) if ordinal is not None else None
    except (TypeError, ValueError):
        ordinal = None
    priority = data.get("priority")
    labels = [str(x) for x in _as_list(data.get("labels"))]
    return Task(
        id=_norm(raw_id),
        title=str(data.get("title") or "").strip(),
        status=str(data.get("status") or "").strip(),
        dependencies=[_norm(d) for d in _as_list(data.get("dependencies")) if str(d).strip()],
        parent_id=_norm(parent) if parent not in (None, "") else None,
        labels=labels,
        priority=str(priority) if priority not in (None, "") else None,
        ordinal=ordinal,
        source=source,
        path=str(path),
        body=_markdown_body(text[m.end() :]),
        releases=_releases(data, labels),
    )


def load_board(board_dir: str | Path) -> Board:
    """Load a Backlog.md board directory. Never writes."""
    root = Path(board_dir)
    board = Board()
    if not root.is_dir():
        board.problems.append(Problem(str(root), "board directory not found"))
        return board
    if not (root / "tasks").is_dir() and not (root / "completed").is_dir():
        if (root / "backlog").is_dir():
            root = root / "backlog"
        else:
            board.problems.append(
                Problem(str(root), "not a Backlog.md board: no tasks/ or completed/ directory")
            )
            return board
    for sub, source in _LOCATIONS:
        d = root / sub
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.md")):
            try:
                task = parse_task_file(f, source)
            except (ValueError, OSError) as exc:
                board.problems.append(Problem(str(f), str(exc)))
                continue
            prev = board.tasks.get(task.id)
            if prev is not None:
                board.problems.append(
                    Problem(str(f), f"duplicate id {task.id} (kept {prev.path})")
                )
                continue
            board.tasks[task.id] = task
    return board
