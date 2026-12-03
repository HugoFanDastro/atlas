# Configuration

Atlas reads its configuration from environment variables and, if present, a local
`.env` file at the project root. No secret is stored in the repository. The file
`.env.example` lists every supported variable with empty values.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `ATLAS_DB_PATH` | `data/atlas.db` | SQLite database path |
| `ATLAS_DATA_DIR` | `data` | Data directory (snapshots, outbox) |
| `LL2_BASE_URL` | `https://ll.thespacedevs.com/2.3.0` | Launch Library 2 base URL |
| `LL2_API_TOKEN` | empty | Optional LL2 token; anonymous quota is lower |
| `ATLAS_DISCORD_DRY_RUN` | `1` | `1` writes messages to the local outbox, never sends |
| `DISCORD_WEBHOOK_LANCEMENTS` | empty | Webhook for the launches channel |
| `DISCORD_WEBHOOK_MISSIONS` | empty | Webhook for the missions channel |
| `DISCORD_WEBHOOK_EVENEMENTS_SCIENTIFIQUES` | empty | Webhook for science events |
| `DISCORD_WEBHOOK_MODIFICATIONS_CALENDRIER` | empty | Webhook for calendar changes |
| `DISCORD_WEBHOOK_MISSIONS_HISTORIQUES` | empty | Webhook for historical missions |
| `DISCORD_WEBHOOK_OBJETS_SPATIAUX` | empty | Webhook for space objects |
| `DISCORD_WEBHOOK_ALERTES_SYSTEME` | empty | Webhook for system alerts |
| `DISCORD_WEBHOOK_RAPPORTS` | empty | Webhook for reports |
| `DISCORD_WEBHOOK_DEFAULT` | empty | Fallback webhook for unconfigured channels |

The eight channel names and the default webhook are defined in
`atlas/config.py` (`DISCORD_CHANNELS`). A missing webhook means the channel is
ignored; a syntactically invalid value is never treated as a secret to log.

## Directories

The code resolves these paths relative to the project root:

| Directory | Content |
|---|---|
| `data/` | SQLite database, snapshots, Discord outbox |
| `reports/` | Generated reports and CSV exports |
| `logs/` | Execution logs |
| `backups/` | Database backups and manifests |

They are created locally by the application when needed and are **not** distributed.
`scripts/init_db.py --no-seed` creates the schema in the path given by
`ATLAS_DB_PATH` (or `data/atlas.db`).

## Local `.env`

```bash
cp .env.example .env
# edit .env locally; never commit it
```

`atlas/config.py` implements a minimal loader: it does not override variables already
present in the environment and never prints values. `.env` and `.env.*` are ignored by
Git, except `.env.example`.

## Web interface

The Streamlit interface is local and read-only for consultation:

Windows:

```powershell
.venv/Scripts/python -m streamlit run web/app.py --server.address 127.0.0.1
```

Linux and macOS:

```bash
.venv/bin/python -m streamlit run web/app.py --server.address 127.0.0.1
```

It is not a hosted service. No public port, no authentication layer and no write path
from the browser are provided in this alpha.

## Synthetic offline demo

No mission dataset is distributed. To create a local, entirely fictional catalogue:

Windows:

```powershell
.venv/Scripts/python scripts/seed_demo.py --db demo/atlas-demo.db
$env:ATLAS_DB_PATH="demo/atlas-demo.db"
.venv/Scripts/python -m streamlit run web/app.py --server.address 127.0.0.1
```

Linux and macOS:

```bash
.venv/bin/python scripts/seed_demo.py --db demo/atlas-demo.db
ATLAS_DB_PATH=demo/atlas-demo.db .venv/bin/python -m streamlit run web/app.py --server.address 127.0.0.1
```

The `demo/` directory is ignored by Git. The generator never reads `data/atlas.db`
or any private seed, and every record is explicitly identified as synthetic.

## Secrets

- Never commit `.env`, tokens, webhooks, keys or databases.
- `.env.example` contains names and empty values only.
- `scripts/scan_public_tree.py` rejects common secret patterns and private paths.
  Run it on the `index` before every commit, not only on the `worktree`:

```bash
.venv/bin/python scripts/scan_public_tree.py --source index
```

- Rotate any secret that may have been exposed before removing it from history.
