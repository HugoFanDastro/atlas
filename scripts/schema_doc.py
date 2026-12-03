"""Genere docs/SCHEMA.md et docs/schema.sql depuis le schema du code.

Le document est produit par introspection : il ne peut pas deriver du modele
sans que l'ecart soit visible. A relancer apres toute modification du schema.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect, text  # noqa: E402

from atlas.config import DOCS_DIR  # noqa: E402
from atlas.db import create_db_engine, init_db  # noqa: E402


def sqlite_schema(engine) -> str:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ).all()
    blocks = []
    for name, sql in rows:
        if not sql:
            continue
        # SQLite conserve l'espace avant le retour a la ligne produit par le
        # compilateur SQLAlchemy ; on le retire pour ne pas livrer de blancs
        # finaux dans un fichier genere.
        ddl = "\n".join(line.rstrip() for line in sql.strip().splitlines())
        blocks.append(f"-- {name}\n{ddl};")
    return "\n\n".join(blocks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Genere la documentation du schema Atlas")
    parser.add_argument("--db", type=Path, default=None, help="base SQLite a utiliser (defaut : configuration)")
    args = parser.parse_args(argv)
    engine = init_db(args.db) if args.db else init_db()
    inspector = inspect(engine)
    tables = sorted(inspector.get_table_names())
    lines = [
        "# Schema relationnel genere",
        "",
        f"Genere le {datetime.now():%Y-%m-%d %H:%M} depuis le schema du code Atlas par",
        "`python scripts/schema_doc.py`. Ne pas editer a la main : relancer le script.",
        "",
        f"**{len(tables)} tables.** Toutes ont une cle primaire `id` entiere auto-incrementee.",
        "Les cles etrangeres sont declarees dans SQLite (`PRAGMA foreign_keys=ON`) et",
        "verifiees par l'audit d'integrite.",
        "",
        "## Diagramme des relations",
        "",
        "```mermaid",
        "erDiagram",
    ]
    for table in tables:
        foreign_keys = inspector.get_foreign_keys(table)
        for fk in foreign_keys:
            child = fk["constrained_columns"][0] if fk["constrained_columns"] else "?"
            parent = fk["referred_table"]
            lines.append(f"  {parent} ||--o{{ {table} : \"{child}\"")
    lines += ["```", "", "## Tables", ""]

    for table in tables:
        columns = inspector.get_columns(table)
        pk = inspector.get_pk_constraint(table).get("constrained_columns") or []
        foreign_keys = inspector.get_foreign_keys(table)
        uniques = inspector.get_unique_constraints(table)
        indexes = inspector.get_indexes(table)
        lines += [f"### `{table}`", "", "| Colonne | Type | NULL | Cle | Reference |", "| --- | --- | --- | --- | --- |"]
        fk_map = {}
        for fk in foreign_keys:
            for column in fk["constrained_columns"]:
                fk_map[column] = f"{fk['referred_table']}.{fk['referred_columns'][0]}"
        for column in columns:
            role = []
            if column["name"] in pk:
                role.append("PK")
            if column["name"] in fk_map:
                role.append("FK")
            lines.append(
                f"| `{column['name']}` | {column['type']} | "
                f"{'oui' if column.get('nullable', True) else 'non'} | "
                f"{', '.join(role) or ''} | {fk_map.get(column['name'], '')} |"
            )
        if uniques:
            lines += ["", "Contraintes d'unicite : " + "; ".join(
                ", ".join(u["column_names"]) for u in uniques
            )]
        if indexes:
            lines += ["", "Index : " + "; ".join(
                f"{i['name']} ({', '.join(i['column_names'])})" for i in indexes
            )]
        lines.append("")

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / "SCHEMA.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    sql = sqlite_schema(engine)
    (DOCS_DIR / "schema.sql").write_text(
        "-- Schema SQLite genere par scripts/schema_doc.py\n"
        f"-- {datetime.now():%Y-%m-%d %H:%M}\n\n{sql}\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"{len(tables)} tables documentees dans docs/SCHEMA.md et docs/schema.sql")
    print(f"Base utilisee : {args.db or 'configuration'}")
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
