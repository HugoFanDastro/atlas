# Third-party licenses and notices

Atlas source code is distributed under the MIT License. Third-party packages keep
their own licenses. No package is copied, modified or vendored in this repository:
dependencies are installed from PyPI and their license and notice files remain in
their distributions.

## Direct runtime dependencies

Versions below are those of the final OPEN02 test environment (3 December 2026).
`requirements.txt` uses compatible floors; an installer may resolve newer patch
releases. The license family remains the responsibility of the installed
distribution.

| Dependency | Version audited | Used for | License |
|---|---:|---|---|
| SQLAlchemy | 2.1.9 | ORM and SQLite access | MIT |
| pydantic | 2.14.4 | Data validation | MIT |
| cryptography | 51.0.0 | Optional key support (`atlas/a1_keys.py`) | Apache-2.0 OR BSD-3-Clause |
| openpyxl | 3.1.5 | Excel export | MIT |
| requests | 2.34.2 | HTTP collectors | Apache-2.0 |
| feedparser | 6.0.14 | RSS collectors | BSD-2-Clause |
| beautifulsoup4 | 4.15.0 | HTML collectors | MIT |
| pandas | 3.1.2 | Data export | BSD-3-Clause |
| streamlit | 1.68.0 | Local web interface | Apache-2.0 |

## Direct test-only dependency

| Dependency | Version audited | Used for | License |
|---|---:|---|---|
| pytest | 9.2.0 | Public test suite | MIT |

pytest is installed from `requirements-test.txt`, not from `requirements.txt`. It is
not imported by the runtime code.

## Transitive dependencies

The complete installed environment was inspected with Python's
`importlib.metadata` on 3 December 2026. The table groups every installed
distribution by its declared license or license classifier. Build tools (`pip`,
`setuptools`) are included because they are present in the reproducible
environment; they are not runtime imports.

| License family | Packages |
|---|---|
| MIT | annotated-types, anyio, attrs, beautifulsoup4, charset-normalizer, et_xmlfile, h11, iniconfig, jsonschema, jsonschema-specifications, narwhals, openpyxl, pydantic, pydantic_core, pip, pluggy, pytest, referencing, rpds-py, setuptools, soupsieve, SQLAlchemy, typing-inspection, urllib3 |
| MIT-0 | cffi |
| MIT-CMU | pillow |
| BSD-2-Clause | feedparser, Pygments |
| BSD-3-Clause | altair, click, colorama, idna, itsdangerous, Jinja2, MarkupSafe, numpy (compound BSD-3-Clause/0BSD/MIT/Zlib/CC0-1.0), pandas, protobuf, pycparser, python-dateutil, starlette, uvicorn, websockets |
| Apache-2.0 | pyarrow, pydeck, python-multipart, requests, streamlit, tzdata, watchdog |
| Apache-2.0 OR BSD-2-Clause | packaging |
| Apache-2.0 OR BSD-3-Clause | cryptography |
| MPL-2.0 | certifi |
| PSF-2.0 | feedparser-sgmllib, typing_extensions |

No GPL, AGPL, LGPL, EUPL, SSPL or other copyleft-only runtime dependency was found.
The only weak-copyleft package is `certifi` (MPL-2.0), used unmodified as a CA
certificate bundle. MPL-2.0 obligations apply to modified MPL files, not to the
separate Atlas source; if a future distribution bundles `certifi`, its license and
notice must be retained. Apache-2.0 packages likewise require their notices if a
binary redistribution includes them. This repository distributes source only and
does not bundle these packages.

## Note on `formulas`

The private development tree used `formulas` (EUPL-1.1+) only in the internal
workbook verification script `scripts/evaluate_workbook.py`. It was never imported
by `atlas/`, `web/`, the public `scripts/` or the public tests. The public Excel
export uses `openpyxl`; no published feature depends on formula evaluation.

`formulas` has been removed from the public `requirements.txt`. This is not a
functional removal hidden for licensing convenience: the private evaluator keeps
its own dependency and remains available outside this repository. Nothing from
`formulas` is copied or distributed here.

## Data and documents

Third-party data and documents are not distributed. See
[DATA_AND_DOCS_NOTICE.md](DATA_AND_DOCS_NOTICE.md). Citations to public sources do
not transfer any right over the cited content.

This audit is a factual inventory of the environment, not legal advice. The Atlas
source code is licensed under MIT and the original Atlas documentation under
CC BY 4.0; neither license extends to the third-party packages listed above, which
keep their own terms.
