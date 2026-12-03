#!/usr/bin/env python3
"""Verifie le contrat exact du schema SQLite public.

Le workflow CI ne doit pas se contenter de compter quelques tables : une base
qui contiendrait trente tables dont une seule serait la bonne passerait un
simple test ``n >= 30``. Ce script compare le jeu exact des trente tables
attendues et echoue aussi sur toute table supplementaire.

Usage :
    python scripts/check_schema.py --db data/atlas.db
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

EXPECTED_TABLES = frozenset(
    {
        "alerts",
        "anomalies",
        "anomaly_reviews",
        "candidates",
        "change_log",
        "citations",
        "collection_runs",
        "countries",
        "coverage_snapshots",
        "destinations",
        "event_date_history",
        "events",
        "external_link_checks",
        "external_links",
        "instrument_organisations",
        "instruments",
        "launches",
        "mission_instruments",
        "mission_launch_date_history",
        "mission_objectives",
        "mission_organisations",
        "mission_phases",
        "mission_status_history",
        "missions",
        "object_missions",
        "organisations",
        "programmes",
        "source_snapshots",
        "sources",
        "space_objects",
    }
)


def actual_tables(db_path: Path) -> set[str]:
    """Retourne les tables applicatives, sans les tables internes SQLite."""
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    return {row[0] for row in rows}


def check_schema(db_path: Path) -> int:
    """Compare le schema au contrat exact. Retourne 0 si tout est conforme."""
    if not db_path.is_file():
        print(f"Base introuvable : {db_path}", file=sys.stderr)
        return 2

    tables = actual_tables(db_path)
    missing = sorted(EXPECTED_TABLES - tables)
    unexpected = sorted(tables - EXPECTED_TABLES)

    print(f"Base : {db_path}")
    print(f"Tables attendues : {len(EXPECTED_TABLES)}")
    print(f"Tables presentes : {len(tables)}")

    if missing:
        print("Tables manquantes : " + ", ".join(missing), file=sys.stderr)
    if unexpected:
        print("Tables inattendues : " + ", ".join(unexpected), file=sys.stderr)
    if missing or unexpected:
        return 1

    print("Schema conforme au contrat exact.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Controle exact du schema Atlas")
    parser.add_argument("--db", type=Path, required=True, help="base SQLite a controler")
    args = parser.parse_args(argv)
    return check_schema(args.db)


if __name__ == "__main__":
    raise SystemExit(main())
