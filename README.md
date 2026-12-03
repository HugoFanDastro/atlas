# Atlas — Space Missions Reference

**Status: alpha — active development.** Atlas is a documentary reference of space
missions and their objects, from Sputnik 1 (4 October 1957) to announced future
missions. The project is functional locally; it is not a finished product and it
does not claim worldwide completeness.

The public repository contains the **code**, the **schema**, the **autonomous
tests** and the **methodological documentation** needed to understand and run it.
It does not contain the mission seed, the production database, snapshots, backups or
internal operations material. See [Data, documents and third-party rights](#data-documents-and-third-party-rights).

## What Atlas does

Everything listed below is implemented in this repository. Two items are
**experimental**: they are covered by the autonomous tests but have not been
validated against real operational data.

- One relational source of truth in SQLite (30 tables): missions, space objects,
  launches, events, programmes, organisations, countries, destinations, sources,
  citations, date history, alerts and coverage.
- Collectors for Launch Library 2 (API), the NSSDCA chronology (official XML feed)
  and RSS news, with polite HTTP, documented rate limits, snapshots and SHA-256
  content fingerprints.
- A candidate queue, a change log with old/new values, and anomaly tracking. A new
  fact never becomes a mission without an explicit, documented human decision.
- Provenance by design: every important fact is linked to a source through a
  citation row; every date change keeps its history.
- Derived views only — Excel workbook, UTF-8 CSV files and a local Streamlit
  interface. No data is entered in a derived view.
- Verified backup, restore and integrity controls.
- Optional Discord reminders in simulation mode (`ATLAS_DISCORD_DRY_RUN=1`); no
  message is sent without configured webhooks and an explicit opt-in.
  *Experimental.*
- Collection from live third-party APIs and feeds. The parsers and the HTTP budget
  are tested offline against recorded shapes; a live collection run depends on the
  remote service, so this path is *experimental*.

## Measured state (1 December 2026)

Read-only counts on the private production database, not included here:

| Item | Value |
|---|---:|
| Tables | 30 |
| Missions | 265 |
| Launches | 245 |
| Space objects | 207 |
| Events | 250 |
| Sources | 189 |
| Citations | 4 752 |
| Database size | 6 066 176 bytes |

These numbers are a dated snapshot. They are not a promise of coverage.

## Requirements

- Python 3.11 or newer.
- SQLite 3.40 or newer (bundled with Python).
- Dependencies in `requirements.txt`: SQLAlchemy, pydantic, openpyxl, requests,
  feedparser, beautifulsoup4, pandas, streamlit and cryptography (optional key
  support).

## Install and run

### Windows (PowerShell)

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
Copy-Item .env.example .env   # optional; no secret inside
.venv/Scripts/python scripts/init_db.py --no-seed
.venv/Scripts/python -m streamlit run web/app.py --server.address 127.0.0.1
```

### Linux and macOS

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env   # optional; no secret inside
.venv/bin/python scripts/init_db.py --no-seed
.venv/bin/python -m streamlit run web/app.py --server.address 127.0.0.1
```

To generate the schema and use the UI you do **not** need any private data.

## Offline discovery with synthetic data

The public repository ships no mission dataset. To explore the interface and the
30-table schema, create a local, entirely fictional catalogue:

```powershell
# Windows (PowerShell)
.venv/Scripts/python scripts/seed_demo.py --db demo/atlas-demo.db
$env:ATLAS_DB_PATH="demo/atlas-demo.db"
.venv/Scripts/python -m streamlit run web/app.py --server.address 127.0.0.1
```

```bash
# Linux and macOS
.venv/bin/python scripts/seed_demo.py --db demo/atlas-demo.db
ATLAS_DB_PATH=demo/atlas-demo.db .venv/bin/python -m streamlit run web/app.py --server.address 127.0.0.1
```

Every name, date, URL and identifier in this demo is marked as synthetic. The
source URL uses `example.invalid`; no real mission is represented. The `demo/`
directory is ignored by Git and is never part of a release. The smaller fixture
`tests/fixtures/seed_synthetique.py` remains a unit-test dictionary, not a seed.

## Configuration

Atlas reads environment variables from the process and, when present, from a local
`.env` file. `.env.example` lists every supported variable: database path, data
directory, Launch Library 2 URL and optional token, Discord dry-run mode and webhook
names. No secret is shipped and no variable is required to create the schema. See
[docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Documentation

| Document | Content |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Layers, modules, flows, runtime constraints |
| [DATA_MODEL.md](docs/DATA_MODEL.md) | Entities, relationships, invariants, conventions |
| [SCHEMA.md](docs/SCHEMA.md) / [schema.sql](docs/schema.sql) | Generated 30-table schema |
| [SOURCES.md](docs/SOURCES.md) | Source levels, citation rules, provenance tables |
| [COVERAGE.md](docs/COVERAGE.md) | Coverage method, reference dates, interpretation limits |
| [QUALITY.md](docs/QUALITY.md) | Reliability verdicts and validation workflow |
| [HISTORICAL_DATES.md](docs/HISTORICAL_DATES.md) | Announced/actual dates, revisions, contradictions |
| [POLITIQUE_OBJETS.md](docs/POLITIQUE_OBJETS.md) | Mission/object separation and absence reasons |
| [SCALE_LIMITS.md](docs/SCALE_LIMITS.md) | Measured export limits and structural bounds |
| [ENCYCLOPEDIE.md](docs/ENCYCLOPEDIE.md) | Editorial layer, instruments, partnerships |
| [ANOMALIE_HUBBLE_1990.md](docs/ANOMALIE_HUBBLE_1990.md) | Worked example of a documented anomaly |
| [CONFIGURATION.md](docs/CONFIGURATION.md) | Environment variables, paths, secrets |
| [TESTING.md](docs/TESTING.md) | Public test perimeter, commands, CI |
| [ROADMAP.md](docs/ROADMAP.md) | Functional direction and current state |

## Tests

The public suite is autonomous: no seed, no production database, no snapshot and no
network access.

Windows (PowerShell):

```powershell
.venv/Scripts/python -m pip install -r requirements-test.txt
.venv/Scripts/python -m pytest -q tests/
```

Linux and macOS:

```bash
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pytest -q tests/
```

On 3 December 2026 this suite reports **220 passed, 2 skipped** on Windows 11 with
Python 3.11.9, and **222 passed, 0 skipped** on the Linux CI for Python 3.11 and
3.12 (GitHub Actions run 47171895198). The two Windows skips are explicit, not
silent passes: they exercise symlink protections that require a Windows privilege
that is not available in the test environment, and both execute on Linux. The suite
also includes negative privacy-scanner fixtures, a synthetic offline demo and an
exact 30-table schema contract. See [docs/TESTING.md](docs/TESTING.md) for the
perimeter and CI.

### Platform coverage

The Windows commands in this README were executed on the publication machine
(Windows 11, Python 3.11.9). The Linux and macOS commands use the same modules and
the same POSIX paths, but they were **not** executed on that machine; the Ubuntu CI
runs the equivalent `python -m pytest -q tests/` and `python scripts/...` commands.
No macOS run is available. A command that was not executed is not reported as
verified here.

### Privacy and Git controls

The scanner checks one explicit source at a time. A clean working tree does not
prove that the index or the history is clean, so all five controls are separate:

```bash
.venv/bin/python scripts/scan_public_tree.py --source worktree
.venv/bin/python scripts/scan_public_tree.py --source index
.venv/bin/python scripts/scan_public_tree.py --source tree --rev HEAD
.venv/bin/python scripts/scan_public_tree.py --source history
.venv/bin/python scripts/scan_public_tree.py --source objects
```

On Windows, replace `.venv/bin/python` with `.venv/Scripts/python`. The same five
commands run in CI.

## Data, documents and third-party rights

- The mission seed (`atlas/seed/`) is **not part of this repository**. Its
  compilation and redistribution rights are not established; see
  [DATA_AND_DOCS_NOTICE.md](DATA_AND_DOCS_NOTICE.md).
- The production database, snapshots, backups and internal reports are not
  published.
- Factual data cited in the documentation comes from public sources (NASA, ESA,
  JAXA, NSSDCA and others). Extracted third-party text is not redistributed.
- Documentation included here is original Atlas documentation. Third-party
  documents and audit reports are excluded.
- Five internal dossiers whose rights are not established are excluded:
  `LOT_1957_1959`, `LOT_1960_1964`, `MAPPING`, `PILOTES` and
  `REFERENTIEL_MONDE`. See [DATA_AND_DOCS_NOTICE.md](DATA_AND_DOCS_NOTICE.md).

## Scientific method

Atlas separates what is documented, what is probable, what is uncertain and what is
missing. Every date carries its qualification (announced, confirmed, achieved); every
fact carries a source; coverage is measured by decade, agency, country and category;
reliability verdicts range from A (documented and cross-checked) to D (unverified).
Contradictions are documented rather than hidden. See `docs/` for the method,
schema, data model and scale limits.

## Limitations

- Alpha software: interfaces, schema and commands may change.
- No deployment is provided for this public repository: it is a source distribution
  that runs locally. There is no hosted service and no public API.
- No claim of exhaustive worldwide coverage; the historical reference is still being
  consolidated.
- No private seed, no production data and no internal documentation is distributed
  with this repository.
- The public test suite covers the autonomous structure and integrity checks; the
  full private suite also covers historical data and is not public.

## Contributing and security

- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
- [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)

## Roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md) for the functional roadmap, current phase
and remaining work.

## License

Copyright (c) 2026 HugoFanDastro.

- The original Atlas source code is licensed under the [MIT License](LICENSE).
- The original Atlas documentation is licensed under
  [CC BY 4.0](LICENSE-DOCS.md) unless a file states otherwise.

These licenses confer no right over the mission seed, the production database,
snapshots, backups, third-party documents or third-party data. That material is
**not** distributed here; where a public source is cited, the citation transfers no
right over it. See [DATA_AND_DOCS_NOTICE.md](DATA_AND_DOCS_NOTICE.md) and
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
