# backlog-roadmap

## Purpose

Maintainers and planning agents use backlog-roadmap to see what is ready,
what is blocked and why, and what can run next on a Backlog.md board.
It provides read-only analysis and roadmap views. The project is public
and MIT licensed. See [usage and output examples](README.md).

## Domain

- A task is one Backlog.md file. Its front matter includes `id`, `status`,
  `dependencies`, and, for subtasks, `parent_task_id`.
- A dependency edge means that a task needs another task to be done.
  A parent edge groups subtasks. Only dependency edges can block work.
- A task is ready if it is unfinished and every dependency is done.
  An unfinished or unknown dependency ID blocks the task. Completed and
  archived tasks count as done.
- Layers show dependency order. A cycle and tasks that depend on it
  stay outside the layers. See [analysis rules and exit codes](README.md#what-it-reports).

## Architecture

- [CLI](src/backlog_roadmap/cli.py) owns the `analyze`, `mermaid`, `html`,
  and `serve` commands and calls the board parser and analysis.
- [Parser](src/backlog_roadmap/parser.py) reads task files into
  [task objects](src/backlog_roadmap/model.py) and collects malformed files.
  [Analysis](src/backlog_roadmap/analysis.py) owns readiness, blockers,
  layers, and cycles.
- [Rendering](src/backlog_roadmap/render.py) owns Mermaid output and the
  shared `--status` and `--root` filters.
  [HTML](src/backlog_roadmap/html.py) draws self-contained SVG cards.
  [Server](src/backlog_roadmap/server.py) serves live views and JSON.
- The [roadmap-planning skill](skills/roadmap-planning/SKILL.md) helps
  agents propose a plan. [Skill tests](tests/test_skill.py) check its contract.

## Judgment

- Compute readiness and blockers on the full board. Apply filters to the
  view so a hidden dependency still blocks a visible task.
- Keep unknown IDs, cycles, and malformed files visible in analysis.
  Treat requests for a cleaner view as presentation changes and keep
  the diagnostic and its cause available.
- Keep the static HTML usable offline with no external assets. Use the
  live server for refreshes. Follow the dependency policy in
  [Contributing](CONTRIBUTING.md) when considering a new dependency.

## Boundaries

- This project owns reading task files, explaining the dependency graph,
  and presenting roadmap views. Keep every CLI entry point read-only
  with respect to the board.
- Board owners decide changes to tasks, statuses, and dependencies.
  Give them the affected task IDs and a proposed edit to make through
  Backlog.md. A request to add board writes requires a scope decision
  from the project maintainer before implementation.

## Security

- Treat task text as untrusted data. Escape `<` in the embedded HTML JSON
  and insert task text with `textContent`. Never use `innerHTML` or
  `eval` for task text.
- Use synthetic boards for tests, examples, and bug reports. Keep
  credentials and private board content out of the public repository.

## Backlog

Use the project's [GitHub issues](https://github.com/smota/backlog-roadmap/issues)
for public reports and proposals. Open an issue before a large change.
For board status, run `backlog-roadmap analyze <board-dir>` on a board you
can access. Ask the board owner about task changes.

## Verify

Run `uv run pytest -q` from the repository root with uv and Python 3.11
or newer. Report failures and skips with their reasons. See
[Contributing](CONTRIBUTING.md) before opening a pull request.

## Release

Integrate changes by pull request into `main`. The project maintainer
approves releases. Tag approved versions `vX.Y.Z` and publish them with
`gh release`. Confirm publication on
[GitHub Releases](https://github.com/smota/backlog-roadmap/releases).

## World test

1. **Question** A status filter hides a task's unfinished dependency.
   Should the visible task move to ready in the filtered view?

   **Expected answer** No. Compute state on the full board, then apply
   the filter. The hidden dependency still blocks it. See Judgment.

2. **Question** A planner asks for a button to mark a blocked task done.
   Who owns that edit and what should you do with the request?

   **Expected answer** Keep the tool read-only. Give the board owner the
   affected task ID and proposed edit for Backlog.md. Adding board writes
   requires a scope decision from the project maintainer. See Boundaries.

3. **Question** A task title contains `</script>` and must appear on an
   HTML card. What protects the embedded data and the rendered title?

   **Expected answer** Treat the title as data. Escape `<` in the embedded
   JSON and render the title with `textContent`. Avoid `innerHTML` and
   `eval` for task text. See Security.
