# Contributing to Atlas

Atlas is in active alpha development. Contributions are welcome for the code, the
schema, the public documentation and the autonomous tests included in this
repository.

## Before you start

- Read `docs/ARCHITECTURE.md`, `docs/DATA_MODEL.md`, `docs/SCHEMA.md` and
  `docs/SOURCES.md`.
- Open an issue describing the change before a large pull request.
- Do not include data, snapshots, backups, secrets, internal reports or personal
  information in a contribution.

## Ground rules

1. One source of truth: no data entry in a derived view (Excel, CSV, web).
2. No invented fact: no date, identifier, match or test result without a source.
3. Never weaken a test: do not remove an assertion, skip a check or hide a failure
   to make a build pass.
4. Keep the schema explicit: constraints, closed statuses and append-only history.
5. Document limitations and contradictions instead of hiding them.
6. Targeted tests by default; run the public suite before opening a pull request.
7. The mission seed, the production database and third-party documents are out of
   scope and must not be added.

## Setup

Windows (PowerShell):

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pip install -r requirements-test.txt
```

Linux and macOS:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -r requirements-test.txt
```

## Tests

Windows:

```powershell
.venv/Scripts/python -m pytest -q tests/
```

Linux and macOS:

```bash
.venv/bin/python -m pytest -q tests/
```

The public suite is autonomous and covers the whole `tests/` directory listed in
the CI workflow. It does not require the private seed, the production database or
network access. A test that requires private data is not made public by skipping
it; it stays out of this repository.

## Pull requests

- Small, focused changes with an explicit motivation.
- Update the documentation in the same change as the behavior it describes.
- Add or update a test for every fixed bug or new behavior.
- Check that no data, secret or internal document is included:

```bash
.venv/bin/python scripts/scan_public_tree.py --source worktree
.venv/bin/python scripts/scan_public_tree.py --source index
```

On Windows use `.venv/Scripts/python`. The `worktree` control reads the files on
disk; the `index` control reads the blobs actually staged, so a last-minute local
edit cannot hide forbidden staged content.

- Describe what was tested and what was not.

## License

By contributing code you agree that your contribution is licensed under the MIT
License. By contributing original documentation you agree that it is licensed under
CC BY 4.0 unless a file states otherwise. Do not contribute third-party content
whose redistribution rights are not established.
