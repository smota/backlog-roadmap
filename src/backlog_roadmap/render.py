from __future__ import annotations

import re

from .model import Board

_CLASSES = {
    "done": "fill:#d4edda,stroke:#2e7d32,color:#000",
    "inprogress": "fill:#cfe2ff,stroke:#1565c0,color:#000",
    "todo": "fill:#fff3cd,stroke:#b8860b,color:#000",
    "blocked": "fill:#f8d7da,stroke:#c62828,color:#000",
    "other": "fill:#e9ecef,stroke:#555,color:#000",
}


def _cls(task) -> str:
    s = re.sub(r"[^a-z]", "", task.status.lower())
    if task.is_done:
        return "done"
    if s in ("inprogress", "doing", "active"):
        return "inprogress"
    if s in ("todo", "todos", "backlog", "open", "tobedone"):
        return "todo"
    if s in ("blocked", "onhold"):
        return "blocked"
    return "other"


def _label(text: str) -> str:
    text = " ".join(text.split())
    for ch, ent in (("#", "#35;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"), ("&", "#amp;")):
        text = text.replace(ch, ent)
    return text


def _closure(board: Board, root: str) -> set[str]:
    """Root plus everything that depends on it or descends from it, and its upstream."""
    adj: dict[str, set[str]] = {t: set() for t in board.tasks}
    for t in board.tasks.values():
        for d in t.dependencies:
            if d in adj:
                adj[d].add(t.id)
                adj[t.id].add(d)
        if t.parent_id in adj:
            adj[t.parent_id].add(t.id)
            adj[t.id].add(t.parent_id)
    seen, todo = {root}, [root]
    while todo:
        for n in adj[todo.pop()]:
            if n not in seen:
                seen.add(n)
                todo.append(n)
    return seen


def select_ids(board: Board, statuses: list[str] | None = None, root: str | None = None) -> set[str]:
    """Task IDs kept by the --root and --status filters. Raises KeyError for an unknown root."""
    keep = set(board.tasks)
    if root:
        r = root.strip().upper()
        if r not in board.tasks:
            raise KeyError(f"unknown root task {root}")
        keep = _closure(board, r)
    if statuses:
        wanted = {s.strip().lower() for s in statuses}
        keep = {t for t in keep if board.tasks[t].status.strip().lower() in wanted}
    return keep


def to_mermaid(
    board: Board, statuses: list[str] | None = None, root: str | None = None
) -> str:
    # index-based node IDs are injective; the task ID goes in the label
    index = {t: f"t{i}" for i, t in enumerate(sorted(board.tasks))}
    _nid = index.__getitem__
    keep = select_ids(board, statuses, root)
    ordered = sorted(
        keep,
        key=lambda t: (
            board.tasks[t].ordinal if board.tasks[t].ordinal is not None else float("inf"),
            t,
        ),
    )
    out = ["flowchart TD"]
    for tid in ordered:
        t = board.tasks[tid]
        status = t.status or "no status"
        flag = f" [{t.source}]" if t.flagged else ""
        title = _label(t.title) or "(untitled)"
        out.append(f'  {_nid(tid)}["{_label(tid)}: {title}<br/>{_label(status)}{flag}"]:::{_cls(t)}')
    for tid in ordered:
        t = board.tasks[tid]
        for d in dict.fromkeys(t.dependencies):
            if d in keep:
                out.append(f"  {_nid(d)} --> {_nid(tid)}")
    for tid in ordered:
        p = board.tasks[tid].parent_id
        if p and p in keep:
            out.append(f"  {_nid(p)} -.-> {_nid(tid)}")
    for name, style in _CLASSES.items():
        out.append(f"  classDef {name} {style}")
    out.append("")
    out.append("%% solid arrow: dependency (dependency --> dependent); dashed: parent -.-> subtask")
    return "\n".join(out)
