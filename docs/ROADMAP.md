# Roadmap

Atlas is an **alpha** documentary project. The code, the schema and the autonomous
tests are public; the historical dataset and the internal development reports are
not. This roadmap describes the functional direction, not dated commitments or
private progress figures.

## Current state

| Area | State in the public repository |
|---|---|
| Schema and models | 30 tables, constraints, append-only histories |
| Collectors | Launch Library 2, NSSDCA chronology, RSS, source checks |
| Provenance | sources, citations, snapshots, link checks |
| Candidate workflow | candidates, change log, anomalies, human validation |
| Audit | integrity, duplicates, coverage |
| Exports | Excel workbook, UTF-8 CSV, calendar views |
| Web | local Streamlit interface, read-only views |
| Backup | coherent backup, restore and verification |
| Tests | autonomous subset, no seed and no network |
| Data | **not distributed**; the public schema is created empty |

## Next steps

### 1. Historical consolidation (private work)

Continue the decade-by-decade historical lots, with two-source cross-checking,
field-level citations and a documented-gap report per lot. The method is public; the
data remains private until its redistribution rights are established.

### 2. Object registry

Integrate SATCAT/GCAT identifiers, reconcile objects with launches and missions, and
publish a measured coverage of objects rather than a claim of completeness.

### 3. Contemporary and future missions

Use launch calendars (LL2, agencies) to distinguish proposal, announcement,
selection, approval and funding; keep forecasts separate from actual dates.

### 4. Automation

Documented scheduling, execution lock, retry and recovery; paginated LL2 collection
with optional token; periodic comparison with external catalogues.

### 5. Notifications

Discord reminders in dry-run mode first, then real webhooks once configured by the
operator; deduplication and report history.

### 6. Web interface

Graphical calendar (day/week/month/year), richer mission pages, full-text search on
aliases, on-demand export.

### 7. Final audit

Coverage by decade/agency/country/category with method, complete source registry,
user documentation, replayable restore procedure, published limits.

## What this roadmap does not promise

- exhaustive worldwide coverage;
- dates or results not supported by sources;
- a hosted service, a public API or a production SLA;
- publication of the private dataset before its rights are established.
