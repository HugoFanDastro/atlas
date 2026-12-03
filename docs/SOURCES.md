# Source policy and provenance

Atlas separates **what is documented**, **who documents it** and **how well**. The
canonical registry is the `sources` table; provenance is attached to facts through
`citations`, collection snapshots are recorded in `source_snapshots`, and link checks
are kept in `external_link_checks`. This document explains the rules; it does not
publish any source registry or extracted third-party text.

## Source levels

| Level | Definition | Use |
|---|---|---|
| A | Primary official source (agency, operator, intergovernmental registry) | Reference for facts |
| B | Institutional archive or scientific publication | Confirmation and technical detail |
| C | Independent specialist source, cross-checked | Discovery of omissions and cross-checking |
| D | Provisional or unverified information | Candidate, never an established fact |

## Rules

1. **No important fact enters without a source**; if it is already present, the
   integrity audit reports it.
2. **An inaccessible source is never proof of cancellation.** The incident is logged.
3. **A contradiction is preserved**: `change_log` keeps both values and an anomaly is
   opened; no value is silently overwritten.
4. **An announcement is not an approval**: it enters the candidate queue, not the
   validated catalogue.
5. **No source is declared consulted without having been consulted.** Unqueried
   entries carry an explicit note; no Atlas data is derived from them.
6. **Publication date is the date of the document**, not the date of consultation.
   When it is missing, the gap is recorded rather than invented.
7. **Citation is not redistribution.** Atlas stores URLs, titles, dates and short
   factual references; it does not copy third-party articles or datasets.

## Source families

| Domain | Preferred sources |
|---|---|
| Missions and spacecraft | NSSDCA, NASA Science, ESA Science & Technology, JAXA/ISAS DARTS |
| Launches and calendars | Launch Library 2 (discovery), agency launch logs (validation) |
| Objects and identifiers | CelesTrak SATCAT, GCAT, UNOOSA registry |
| Russian/Soviet programme | Roscosmos, NSSDCA archives, academic publications |
| China | CNSA/CASC and official publications, with independent cross-checking |
| India, Japan, Korea | ISRO, JAXA/ISAS, KARI |
| Europe | ESA, CNES, DLR, ASI, UK Space Agency |
| Weather and Earth observation | NOAA/NESDIS, EUMETSAT |
| Science | Peer-reviewed publications, mission archives (PDS, PSA) |

Secondary sources, including Wikipedia, are used only as explicit cross-checks, at
level C and with a note. They are never the sole basis for an important fact.

## Implementation

| Element | Code / table |
|---|---|
| Source registry | `sources` |
| Fact-to-source link | `citations` (`entity_type`, `entity_id`, `field_name`) |
| Collected content fingerprint | `source_snapshots` (SHA-256, path) |
| External link history | `external_links`, `external_link_checks` |
| Change history | `change_log`, `mission_status_history`, `mission_date_history` |
| Integrity checks | `atlas/audit/integrity.py` |
| Coverage method | `atlas/audit/coverage.py`, `coverage_snapshots` |

## Limits

- The registry does not claim completeness: classified or undocumented missions
  cannot be guaranteed.
- Access conditions of each site must be checked before large-scale automated
  collection.
- A source can be official and still contain an error; the method preserves the
  contradiction rather than choosing silently.
- The public repository ships **no source registry and no dataset**; the tables are
  created empty by `scripts/init_db.py --no-seed`.
