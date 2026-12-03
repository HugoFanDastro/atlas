"""Initialise la base et charge le seed de la phase 3.

Usage :
    python scripts/init_db.py                # cree si besoin, charge le seed
    python scripts/init_db.py --reset        # DESTRUCTIF : demande une confirmation
    python scripts/init_db.py --no-seed      # schema seul (deploiement)
    python scripts/init_db.py --no-seed --backfill  # backfills explicites
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from atlas.db import create_session_factory, database_stats, init_db  # noqa: E402
from atlas.schema_upgrades import run_backfills  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialisation de l'Atlas Spatial Mondial")
    parser.add_argument("--db", type=Path, default=None, help="chemin de la base SQLite")
    parser.add_argument("--reset", action="store_true", help="supprime la base existante (irreversible)")
    parser.add_argument("--no-seed", action="store_true", help="ne charge pas les missions de demonstration")
    parser.add_argument("--backfill", action="store_true", help="applique les backfills de donnees (idempotent)")
    parser.add_argument("--yes", action="store_true", help="confirme le reset sans question")
    args = parser.parse_args()

    from atlas.config import get_settings

    db_path = args.db or get_settings().db_path
    if args.reset and db_path.exists():
        if not args.yes:
            answer = input(f"Supprimer definitivement {db_path} ? Tapez SUPPRIMER : ")
            if answer.strip() != "SUPPRIMER":
                print("Annule.")
                return 1
        for suffix in ("", "-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
        print(f"Base supprimee : {db_path}")

    engine = init_db(db_path)
    print(f"Schema cree/verifie : {db_path}")
    if not args.no_seed:
        try:
            from atlas.seed import seed_all
        except ModuleNotFoundError as exc:
            if exc.name not in {"atlas.seed", "atlas.seed.core", "atlas.seed.sources"}:
                raise
            print(
                "Seed local absent : relancer avec --no-seed pour creer le schema seul.",
                file=sys.stderr,
            )
            engine.dispose()
            return 2
        factory = create_session_factory(engine)
        with factory() as session:
            counts = seed_all(session)
            session.commit()
        print(f"Seed : {counts}")
    if args.backfill:
        print(f"Backfills : {run_backfills(engine)}")
    engine.dispose()
    stats = database_stats(db_path)
    print("Lignes par table :")
    for table, count in stats.items():
        print(f"  {table:24s} {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
