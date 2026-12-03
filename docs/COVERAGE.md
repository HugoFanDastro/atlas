# Coverage method

Atlas measures what its catalogue contains, not what history contains. This document
defines the method used by `atlas/audit/coverage.py` and stored in
`coverage_snapshots`. **No coverage figures are published in this repository**,
because the public repository ships no dataset.

## Reference date

A mission is counted at its reference date:

1. actual launch date, when documented;
2. otherwise the first documented launch attempt (including a ground test);
3. otherwise it is counted in the `unknown date` bucket.

A mission is never assigned an invented date to make a chart complete.

## Launch types

`launches.launch_type` separates:

- `tir-orbital` — an attempt to reach orbit or a space trajectory;
- `tir-suborbital` — a documented suborbital flight;
- `essai-au-sol` — a static ground test, never a flight;
- `autre-preparatoire` — another preparatory event.

Ground tests are never added to orbital launch counts. A mission with several
attempts is counted once at its reference date, while attempts are counted
separately.

## Attribution

- A multi-agency mission is counted once, under its primary agency.
- Countries are derived from the primary agency's country, not from the launch site.
- A mission without a documented primary agency is reported as `not documented`,
  never assigned by guesswork.

## Indicators

The coverage module produces counts by decade, agency, country, category, status and
result, plus documented gaps:

- missions without a launch date;
- objects without a COSPAR identifier;
- missing citations or primary sources;
- periods with no documented mission.

Each indicator is stored with its method and date, so a later snapshot can be
compared without rewriting history.

## Interpretation limits

- A low count is **not proof of absence**: it can mean the period has not been
  consolidated yet.
- Classified, undocumented or non-public missions cannot be guaranteed.
- A ground test is not a launch; a suborbital flight is not an orbital launch.
- The catalogue is a documentary work in progress, not an authoritative world
  census.

## Reproducing the method

The code is public; the data is not. With a local database containing data, the
aggregation can be run through `atlas/audit/coverage.py`. On an empty database
created by `scripts/init_db.py --no-seed`, every count is zero and the gaps are
reported explicitly. That is the expected public behaviour.
