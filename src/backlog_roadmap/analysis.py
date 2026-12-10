from __future__ import annotations

from dataclasses import dataclass, field

from .model import Board


@dataclass
class Analysis:
    task_count: int
    ready: list[str]
    blocked: dict[str, list[str]]
    layers: list[list[str]]
    roots: list[str]
    leaves: list[str]
    cycles: list[list[str]]
    unknown_dependencies: dict[str, list[str]]
    unknown_parents: dict[str, str]
    downstream_of_cycle: list[str]
    dep_edges: list[tuple[str, str]]  # (dependency, dependent)
    parent_edges: list[tuple[str, str]]  # (parent, child)
    problems: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "task_count": self.task_count,
            "ready": self.ready,
            "blocked": self.blocked,
            "layers": self.layers,
            "roots": self.roots,
            "leaves": self.leaves,
            "cycles": self.cycles,
            "unknown_dependencies": self.unknown_dependencies,
            "unknown_parents": self.unknown_parents,
            "downstream_of_cycle": self.downstream_of_cycle,
            "edges": {
                "dependency": [list(e) for e in self.dep_edges],
                "parent": [list(e) for e in self.parent_edges],
            },
            "problems": self.problems,
        }


def _key(board: Board, tid: str):
    t = board.tasks[tid]
    return (t.ordinal if t.ordinal is not None else float("inf"), tid)


def _find_cycles(nodes: list[str], deps: dict[str, list[str]]) -> list[list[str]]:
    """Strongly connected components of size > 1 (or self loops), via Tarjan."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on: set[str] = set()
    out: list[list[str]] = []
    counter = [0]

    def visit(v: str) -> None:
        # iterative Tarjan to avoid recursion limits
        work = [(v, iter(deps.get(v, [])))]
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        while work:
            node, it = work[-1]
            advanced = False
            for w in it:
                if w not in index:
                    index[w] = low[w] = counter[0]
                    counter[0] += 1
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(deps.get(w, []))))
                    advanced = True
                    break
                if w in on:
                    low[node] = min(low[node], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == node:
                        break
                if len(comp) > 1 or node in deps.get(node, []):
                    out.append(sorted(comp))

    for n in nodes:
        if n not in index:
            visit(n)
    return sorted(out)


def analyze(board: Board) -> Analysis:
    tasks = board.tasks
    ids = sorted(tasks, key=lambda t: _key(board, t))
    unknown_deps: dict[str, list[str]] = {}
    deps: dict[str, list[str]] = {}
    dep_edges: list[tuple[str, str]] = []
    for tid in ids:
        known = []
        for d in dict.fromkeys(tasks[tid].dependencies):
            if d in tasks:
                known.append(d)
                dep_edges.append((d, tid))
            else:
                unknown_deps.setdefault(tid, []).append(d)
        deps[tid] = known

    parent_edges: list[tuple[str, str]] = []
    unknown_parents: dict[str, str] = {}
    has_parent: set[str] = set()
    has_child: set[str] = set()
    for tid in ids:
        p = tasks[tid].parent_id
        if p is None:
            continue
        if p in tasks:
            parent_edges.append((p, tid))
            has_parent.add(tid)
            has_child.add(p)
        else:
            unknown_parents[tid] = p

    ready, blocked = [], {}
    for tid in ids:
        t = tasks[tid]
        if t.is_done:
            continue
        # unknown dependencies cannot be verified done, so they block
        waiting = [d for d in deps[tid] if not tasks[d].is_done] + unknown_deps.get(tid, [])
        if waiting:
            blocked[tid] = waiting
        else:
            ready.append(tid)

    cycles = _find_cycles(ids, deps)
    in_cycle = {n for c in cycles for n in c}
    # tasks that transitively depend on a cycle can never be scheduled
    rev: dict[str, list[str]] = {}
    for d, t in dep_edges:
        rev.setdefault(d, []).append(t)
    tainted = set(in_cycle)
    todo = list(in_cycle)
    while todo:
        for n in rev.get(todo.pop(), []):
            if n not in tainted:
                tainted.add(n)
                todo.append(n)
    downstream = [n for n in ids if n in tainted and n not in in_cycle]

    # layers: longest dependency chain depth; cycle members are excluded
    depth: dict[str, int] = {}

    def depth_of(n: str) -> int:
        stack = [n]
        while stack:
            cur = stack[-1]
            if cur in depth:
                stack.pop()
                continue
            pending = [d for d in deps[cur] if d not in depth and d not in tainted]
            if pending:
                stack.extend(pending)
                continue
            depth[cur] = 1 + max((depth[d] for d in deps[cur] if d in depth), default=-1)
            stack.pop()
        return depth[n]

    for n in ids:
        if n not in tainted:
            depth_of(n)
    layers: list[list[str]] = []
    for n in ids:
        if n in depth:
            while len(layers) <= depth[n]:
                layers.append([])
            layers[depth[n]].append(n)

    dependents = {d for d, _ in dep_edges}
    has_dep = {t for _, t in dep_edges}
    # roots: nothing upstream (no deps, no parent); leaves: nothing downstream
    roots = [t for t in ids if t not in has_dep and t not in has_parent]
    leaves = [t for t in ids if t not in dependents and t not in has_child]

    return Analysis(
        task_count=len(tasks),
        ready=ready,
        blocked=blocked,
        layers=layers,
        roots=roots,
        leaves=leaves,
        cycles=cycles,
        unknown_dependencies=unknown_deps,
        unknown_parents=unknown_parents,
        downstream_of_cycle=downstream,
        dep_edges=dep_edges,
        parent_edges=parent_edges,
        problems=[{"path": p.path, "message": p.message} for p in board.problems],
    )


def format_text(a: Analysis) -> str:
    lines = [
        f"tasks: {a.task_count}",
        f"ready: {len(a.ready)}  blocked: {len(a.blocked)}  cycles: {len(a.cycles)}",
    ]
    lines.append("ready: " + (", ".join(a.ready) or "-"))
    for t, w in a.blocked.items():
        lines.append(f"blocked: {t} <- {', '.join(w)}")
    for i, layer in enumerate(a.layers):
        lines.append(f"layer {i}: {', '.join(layer)}")
    lines.append("roots: " + (", ".join(a.roots) or "-"))
    lines.append("leaves: " + (", ".join(a.leaves) or "-"))
    for c in a.cycles:
        lines.append("CYCLE: " + " -> ".join(c + [c[0]]))
    if a.downstream_of_cycle:
        lines.append("BLOCKED BY CYCLE: " + ", ".join(a.downstream_of_cycle))
    for t, d in a.unknown_dependencies.items():
        lines.append(f"UNKNOWN DEPENDENCY: {t} -> {', '.join(d)}")
    for t, p in a.unknown_parents.items():
        lines.append(f"UNKNOWN PARENT: {t} -> {p}")
    for p in a.problems:
        lines.append(f"MALFORMED: {p['path']}: {p['message']}")
    return "\n".join(lines)
