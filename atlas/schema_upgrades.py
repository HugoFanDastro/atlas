"""Migrations additives et backfills explicites.

``ensure_schema_upgrades`` ajoute uniquement les colonnes manquantes. Les
backfills de donnees sont dans ``run_backfills`` et ne sont jamais executes
implicitement par l'ouverture du web ou du worker.

Les deux operations sont idempotentes : une seconde execution ne modifie aucune
ligne. Aucune table et aucune donnee existante n'est supprimee.
"""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

#: Colonnes ajoutees aux tables existantes : (nom, definition SQLite).
COLUMN_UPGRADES: dict[str, tuple[tuple[str, str], ...]] = {
    "launches": (
        (
            "launch_type",
            "VARCHAR(40) NOT NULL DEFAULT 'tir-orbital'",
        ),
    ),
    "events": (
        ("canonical_event_id", "INTEGER"),
    ),
    "anomalies": (
        ("related_entity_id", "INTEGER"),
        ("review_status", "VARCHAR(40)"),
        ("review_method", "VARCHAR(60)"),
        ("reviewed_at", "DATETIME"),
        ("reviewed_by", "VARCHAR(80)"),
        ("review_note", "TEXT"),
        ("review_evidence_json", "TEXT"),
    ),
}


def _existing_columns(connection, table: str) -> set[str]:
    rows = connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
    return {row[1] for row in rows}


def ensure_schema_upgrades(engine: Engine) -> dict[str, list[str]]:
    """Ajoute les colonnes manquantes et retourne celles qui ont ete creees."""
    added: dict[str, list[str]] = {}
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        for table, columns in COLUMN_UPGRADES.items():
            if table not in tables:
                continue
            existing = _existing_columns(connection, table)
            for name, ddl in columns:
                if name in existing:
                    continue
                connection.exec_driver_sql(
                    f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"
                )
                added.setdefault(table, []).append(name)
    return added


def run_backfills(engine: Engine) -> dict[str, int]:
    """Applique les backfills de ``launch_type`` et retourne les lignes modifiees.

    Les conditions excluent les lignes deja correctes : une seconde execution
    retourne 0 pour les deux compteurs.
    """
    with engine.begin() as connection:
        existing = _existing_columns(connection, "launches")
        if "launch_type" not in existing:
            return {"launch_type_defaut": 0, "essais_au_sol": 0}
        default = connection.execute(
            text(
                "UPDATE launches SET launch_type = 'tir-orbital' "
                "WHERE launch_type IS NULL OR launch_type = ''"
            )
        )
        ground = connection.execute(
            text(
                "UPDATE launches SET launch_type = 'essai-au-sol' "
                "WHERE status = 'echec-au-sol' "
                "AND (launch_type IS NULL OR launch_type != 'essai-au-sol')"
            )
        )
        return {
            "launch_type_defaut": default.rowcount or 0,
            "essais_au_sol": ground.rowcount or 0,
        }
