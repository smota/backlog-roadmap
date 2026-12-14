"""Presentation layer shared by the HTML graph and the live server.

Holds task-state classification, summary counts, and the versioned payload
contracts. The fields used by the card graph are documented as JSDoc typedefs in
``web/scripts/typedefs.js``. Payloads never carry local filesystem paths.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal, NotRequired, TypedDict

from .analysis import Analysis
from .model import Board
from .render import select_ids

SCHEMA_VERSION = 1
BodyMode = Literal["inline", "lazy", "none"]

STATE_DONE = "done"
STATE_CYCLE = "cycle"
STATE_BLOCKED = "blocked"
STATE_READY = "ready"
STATE_OTHER = "other"


class BoardSummary(TypedDict):
    """Task counts by presentation state."""

    total: int
    done: int
    ready: int
    blocked: int
    cycle: int


class TaskPayload(TypedDict):
    id: str
    title: str
    status: str
    labels: list[str]
    priority: str | None
    source: str
    state: str
    blocked_by: list[str]
    releases: list[str]
    parent_id: str | None
    dependencies: list[str]
    dependents: list[str]
    body: NotRequired[str]


class ProblemPayload(TypedDict):
    """A malformed-file diagnostic. ``file`` is a base name, never a path."""

    file: str
    message: str


class EdgesPayload(TypedDict):
    dependency: list[list[str]]
    parent: list[list[str]]


class LiveReloadPayload(TypedDict):
    eventsUrl: str
    board: str
    digest: str


class BoardPayload(TypedDict):
    schema_version: int
    body_mode: BodyMode
    summary: BoardSummary
    tasks: list[TaskPayload]
    layers: list[list[str]]
    edges: EdgesPayload
    cycles: list[list[str]]
    problems: list[ProblemPayload]
    live_reload: NotRequired[LiveReloadPayload]


def task_state(board: Board, tid: str, res: Analysis) -> str:
    """Classify one task as done, cycle, blocked, ready, or other (full-board state)."""
    if board.tasks[tid].is_done:
        return STATE_DONE
    if any(tid in c for c in res.cycles):
        return STATE_CYCLE
    if tid in res.downstream_of_cycle:
        return STATE_CYCLE
    if tid in res.blocked:
        return STATE_BLOCKED
    if tid in res.ready:
        return STATE_READY
    return STATE_OTHER


def summarize(states: Iterable[str]) -> BoardSummary:
    counts: BoardSummary = {"total": 0, "done": 0, "ready": 0, "blocked": 0, "cycle": 0}
    for state in states:
        counts["total"] += 1
        if state in counts and state != "total":
            counts[state] += 1  # type: ignore[literal-required]
    return counts


def summary_counts(board: Board, res: Analysis) -> BoardSummary:
    """Counts over the full board."""
    return summarize(task_state(board, tid, res) for tid in board.tasks)


def _base_name(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1] if path else ""


def scrub_problems(board: Board, res: Analysis) -> list[ProblemPayload]:
    """Problems with every known local path reduced to its base name."""
    known = {p["path"] for p in res.problems if p.get("path")}
    known.update(t.path for t in board.tasks.values() if t.path)
    ordered = sorted(known, key=len, reverse=True)
    out: list[ProblemPayload] = []
    for p in res.problems:
        message = p.get("message", "")
        for path in ordered:
            message = message.replace(path, _base_name(path))
        out.append({"file": _base_name(p.get("path", "")), "message": message})
    return out


def build_board_payload(
    board: Board,
    res: Analysis,
    statuses: list[str] | None = None,
    root: str | None = None,
    *,
    body_mode: BodyMode = "inline",
) -> BoardPayload:
    """Card-graph payload limited to the tasks the filters keep.

    ``res`` must come from the full board, so a filtered-out dependency still
    blocks a visible task. No analysis is recomputed here.
    """
    keep = select_ids(board, statuses, root)
    ordered = sorted(
        keep,
        key=lambda t: (board.tasks[t].ordinal is None, board.tasks[t].ordinal or 0, t),
    )
    dependents: dict[str, list[str]] = {}
    for dependency, dependent in res.dep_edges:
        dependents.setdefault(dependency, []).append(dependent)

    tasks: list[TaskPayload] = []
    for tid in ordered:
        t = board.tasks[tid]
        task: TaskPayload = {
            "id": t.id,
            "title": t.title,
            "status": t.status,
            "labels": list(t.labels),
            "priority": t.priority,
            "source": t.source,
            "state": task_state(board, tid, res),
            "blocked_by": list(res.blocked.get(tid, [])),
            "releases": list(t.releases),
            "parent_id": t.parent_id,
            "dependencies": list(t.dependencies),
            "dependents": dependents.get(tid, []),
        }
        if body_mode == "inline":
            task["body"] = t.body
        tasks.append(task)
    layers = [[t for t in layer if t in keep] for layer in res.layers]
    return {
        "schema_version": SCHEMA_VERSION,
        "body_mode": body_mode,
        "summary": summarize(t["state"] for t in tasks),
        "tasks": tasks,
        "layers": [layer for layer in layers if layer],
        "edges": {
            "dependency": [list(e) for e in res.dep_edges if e[0] in keep and e[1] in keep],
            "parent": [list(e) for e in res.parent_edges if e[0] in keep and e[1] in keep],
        },
        "cycles": res.cycles,
        "problems": scrub_problems(board, res),
    }


__all__ = [
    "SCHEMA_VERSION",
    "BodyMode",
    "BoardPayload",
    "BoardSummary",
    "TaskPayload",
    "build_board_payload",
    "scrub_problems",
    "summarize",
    "summary_counts",
    "task_state",
]
