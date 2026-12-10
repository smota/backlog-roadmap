# Contributing

Open an issue before a large change. Keep each pull request to one change.

```bash
uv run pytest -q
```

- Python 3.11 or newer. Runtime dependencies stay minimal (PyYAML only).
- Tests use synthetic boards, never real project data.
- The tool is read-only: nothing may write to a board.
- Commit subjects follow Conventional Commits, 72 characters or fewer.
- By contributing you agree to license your work under the MIT license.
