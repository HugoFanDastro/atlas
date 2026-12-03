# Testing

The public test suite is a purpose-built autonomous set. It runs **without the
private seed, without the production database, without snapshots and without
network access**. It is not the private historical suite with failures hidden:
tests that require private data or internal modules are out of this repository,
not skipped here.

## Install test dependencies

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

`requirements-test.txt` pins pytest 9.2.0, the version used for the final OPEN02
run. Runtime dependencies come from `requirements.txt`; pytest is not a runtime
dependency.

## Run

Windows:

```powershell
.venv/Scripts/python -m pytest -q tests/
.venv/Scripts/python scripts/scan_public_tree.py
```

Linux and macOS:

```bash
.venv/bin/python -m pytest -q tests/
.venv/bin/python scripts/scan_public_tree.py
```

## What the public suite covers

- schema creation without seed (`scripts/init_db.py --no-seed`);
- the exact 30-table contract (`scripts/check_schema.py`);
- backup, restore and database digest;
- collectors' batching and source rotation;
- provenance, snapshots and rotation journals;
- integrity and coverage helpers;
- the synthetic unit fixture (`tests/fixtures/seed_synthetique.py`);
- an executable offline demo (`scripts/seed_demo.py`);
- negative privacy-scanner fixtures (SQLite database in `data/`, archive in
  `backups/`, binary, unreadable file, fictitious secret, legitimate file,
  untracked file, nested `atlas/exports/`, simulated symlink).

The scanner and schema tests use temporary directories and isolated SQLite files.
No test writes to `data/atlas.db`, to a private database or to a real secret.

## The two skipped tests

On Windows the suite reports **206 passed, 2 skipped**. The two skips are in
`tests/test_rotation_journal.py`:

1. `test_journal_lien_symbolique_refuse` (around line 316);
2. `test_journal_temporaire_lien_symbolique_ne_detourne_pas_l_ecriture`
   (around line 332).

Both tests create a symlink to verify that the rotation journal refuses a
symbolic-link source and that a temporary journal cannot be redirected to an
external file. Creating a symlink on Windows requires a privilege that is not
available in the test environment, so `os.symlink` raises `OSError` and the test
calls `pytest.skip`. The assertions are not removed. On the Linux CI, where
symlinks are available, both tests execute: the total is **208 passed, 0 skipped**
when the platform supports them.

## Why the old log showed 9 tables

`scripts/init_db.py` creates 30 tables. The old `database_stats()` helper counted
only nine historical "main" tables, so its log looked like a nine-table schema.
OPEN02 changes `database_stats()` to enumerate all 30 tables and replaces the CI
assertion `n >= 30` with `scripts/check_schema.py`, which compares the exact set.
A database with 30 wrong tables, or with a missing table and an extra one, now
fails.

## Continuous integration

`.github/workflows/ci.yml` installs the public requirements on Python 3.11 and
3.12, runs the privacy scanner over the checked-out tree, runs the complete
`tests/` directory, creates a schema with `--no-seed` and checks the exact table
set with `scripts/check_schema.py`.

The CI does not run the private historical suite and does not use any secret.
A green CI is evidence for the public perimeter only; it is not a claim of
scientific completeness.
