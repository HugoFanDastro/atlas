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

`requirements-test.txt` pins pytest 9.2.0, the version used for the final OPEN03
run. Runtime dependencies come from `requirements.txt`; pytest is not a runtime
dependency.

## Run

Windows:

```powershell
.venv/Scripts/python -m pytest -q tests/
.venv/Scripts/python scripts/scan_public_tree.py --source worktree
```

Linux and macOS:

```bash
.venv/bin/python -m pytest -q tests/
.venv/bin/python scripts/scan_public_tree.py --source worktree
```

### Privacy and Git controls

The scanner examines one explicit source at a time. These are five separate
controls, because a clean working tree does not prove that the Git index, the
commit tree, the commit metadata or the reachable objects are clean:

| Control | What it reads | Why it matters |
|---|---|---|
| `--source worktree` | tracked files on disk | catches a forbidden file left locally |
| `--source index` | blobs staged via `git ls-files -s` | catches forbidden content staged then edited away on disk |
| `--source tree --rev HEAD` | blobs of a commit tree | catches forbidden content already committed |
| `--source history` | author/committer identities and messages | catches a personal address or an internal path in the history |
| `--source objects` | every blob reachable from the published refs | catches a secret left in an older reachable commit |

All five run in CI. The `history` control lists every identity it reads, so the
expected noreply address is visible in the log rather than assumed.

Placeholder exceptions are deliberately narrow: they apply to the captured
**value**, never to the whole line. A fictitious token followed by the word
`example`, by `xxx` or by an angle bracket is still refused; `<your-token-here>`,
`your-token-placeholder` and `{{ api_key }}` are accepted. `.env.example` is
allowed; every other `.env*` file is refused by name.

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
  untracked file, nested `atlas/exports/`, simulated symlink, secret next to
  `example`/`xxx`/angle bracket, explicit placeholders, `.env` versus
  `.env.example`, synthetic private key, synthetic webhook URL, synthetic private
  infrastructure path);
- Git-source fixtures in throwaway repositories (staged-but-edited-away content,
  edited-worktree-but-clean-index, contaminated commit tree, personal address in
  the history, secret in a reachable older object).

The scanner and schema tests use temporary directories and isolated SQLite files.
No test writes to `data/atlas.db`, to a private database or to a real secret.

## The two skipped tests

On Windows the suite reports **220 passed, 2 skipped** (OPEN03). The two skips are in
`tests/test_rotation_journal.py`:

1. `test_journal_lien_symbolique_refuse` (around line 316);
2. `test_journal_temporaire_lien_symbolique_ne_detourne_pas_l_ecriture`
   (around line 332).

Both tests create a symlink to verify that the rotation journal refuses a
symbolic-link source and that a temporary journal cannot be redirected to an
external file. Creating a symlink on Windows requires a privilege that is not
available in the test environment, so `os.symlink` raises `OSError` and the test
calls `pytest.skip`. The assertions are not removed. On the Linux CI, where
symlinks are available, both tests execute: the total observed on 3 December 2026
is **222 passed, 0 skipped** on Python 3.11 and 3.12 (GitHub Actions run
47171895198).

## Why the old log showed 9 tables

`scripts/init_db.py` creates 30 tables. The old `database_stats()` helper counted
only nine historical "main" tables, so its log looked like a nine-table schema.
OPEN02 changes `database_stats()` to enumerate all 30 tables and replaces the CI
assertion `n >= 30` with `scripts/check_schema.py`, which compares the exact set.
A database with 30 wrong tables, or with a missing table and an extra one, now
fails.

## Continuous integration

`.github/workflows/ci.yml` installs the public requirements on Python 3.11 and
3.12, runs the five privacy controls (worktree, index, commit tree, history,
reachable objects), runs the complete `tests/` directory, creates a schema with
`--no-seed` and checks the exact table set with `scripts/check_schema.py`.

The CI command is `python -m pytest tests/ -rs`: the `-rs` flag prints the summary
line and the skip reasons in the job log, so the two symlink tests are visible as
executed on Linux instead of being inferred from a green job.

The CI does not run the private historical suite and does not use any secret.
A green CI is evidence for the public perimeter only; it is not a claim of
scientific completeness.
