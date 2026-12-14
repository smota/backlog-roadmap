from __future__ import annotations

from dataclasses import dataclass, field

DONE_STATUSES = {"done", "completed", "complete", "closed"}


@dataclass
class Task:
    id: str
    title: str = ""
    status: str = ""
    dependencies: list[str] = field(default_factory=list)
    parent_id: str | None = None
    labels: list[str] = field(default_factory=list)
    priority: str | None = None
    ordinal: float | None = None
    source: str = "tasks"  # tasks | completed | archive
    path: str = ""
    body: str = ""
    releases: list[str] = field(default_factory=list)

    @property
    def is_done(self) -> bool:
        return self.status.strip().lower() in DONE_STATUSES or self.source in (
            "completed",
            "archive",
        )

    @property
    def flagged(self) -> bool:
        return self.source != "tasks"


@dataclass
class Problem:
    path: str
    message: str


@dataclass
class Board:
    tasks: dict[str, Task] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)
