"""Empreintes canoniques, typées et versionnées du contenu SQLite.

Motivation
----------
Les empreintes historiques de l'ancien applicateur de migration concaténaient les valeurs avec
``"|"``. Deux lignes distinctes pouvaient donc produire la même empreinte :

* ``("a|b", "c")`` et ``("a", "b|c")`` ;
* ``(NULL, "")`` et ``("", NULL)``.

Ce module remplace cette sérialisation par un cadre binaire non ambigu :

* chaque valeur est préfixée par un **type** (nul, entier, réel, texte, blob) ;
* chaque valeur est encadrée par sa **longueur** en octets, donc un séparateur
  ou un retour à la ligne ne peut pas décaler la lecture ;
* chaque table est encadrée par son nom, son schéma et son nombre de lignes ;
* l'algorithme porte une **version** ; une empreinte de version différente
  n'est jamais comparée silencieusement à une autre.

Aucune écriture : uniquement des lectures.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

#: Version de l'algorithme de contenu. **Inchangee** : les empreintes deja
#: enregistrees dans les manifestes de sauvegarde et les journaux d'intention
#: existants restent comparables (voir ``DIGEST_VERSION_FIDELITE`` pour l'ajout).
DIGEST_VERSION = "atlas-digest-v2"

#: Version de l'empreinte de **fidelite structurelle**. Elle est calculee a la
#: demande, des deux cotes d'une restauration, et n'est jamais stockee : les
#: journaux et manifestes existants restent valides sans migration.
DIGEST_VERSION_FIDELITE = "atlas-digest-v3"

#: Tables modifiées par l'ancien lot de migration (périmètre d'écriture).
SCOPED_TABLES = (
    "sources",
    "source_snapshots",
    "events",
    "citations",
    "event_date_history",
    "change_log",
)

_FRAME_BYTES = 8
_TAG_NULL = b"\x00"
_TAG_INT = b"\x01"
_TAG_FLOAT = b"\x02"
_TAG_TEXT = b"\x03"
_TAG_BLOB = b"\x04"
_TAG_BOOL = b"\x05"
_TAG_OTHER = b"\x06"


def _frame(payload: bytes) -> bytes:
    """Encadre un bloc par sa longueur : aucune ambiguïté de séparateur."""
    return len(payload).to_bytes(_FRAME_BYTES, "big") + payload


def encode_value(value: Any) -> bytes:
    """Encodage canonique d'une valeur SQLite, préfixé par son type."""
    if value is None:
        return _TAG_NULL
    if isinstance(value, bool):
        return _TAG_BOOL + (b"\x01" if value else b"\x00")
    if isinstance(value, int):
        return _TAG_INT + _frame(str(value).encode("ascii"))
    if isinstance(value, float):
        # repr() est déterministe et distingue 1.0 de "1.0" et de 1
        return _TAG_FLOAT + _frame(repr(value).encode("ascii"))
    if isinstance(value, str):
        return _TAG_TEXT + _frame(value.encode("utf-8"))
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _TAG_BLOB + _frame(bytes(value))
    return _TAG_OTHER + _frame(repr(value).encode("utf-8"))


def encode_row(values: Iterable[Any]) -> bytes:
    values = list(values)
    return b"\x10" + _frame(str(len(values)).encode("ascii")) + b"".join(
        encode_value(value) for value in values
    )


def connect_ro(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def table_names(connection: sqlite3.Connection, schema: str = "main") -> list[str]:
    return sorted(
        row[0]
        for row in connection.execute(
            f"SELECT name FROM \"{schema}\".sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    )


def out_of_scope_tables(connection: sqlite3.Connection) -> tuple[str, ...]:
    """Toutes les tables hors périmètre d'écriture, dérivées du schéma réel.

    Une table ajoutée plus tard est donc protégée par défaut : la liste n'est
    plus une constante figée qui oublie silencieusement les nouvelles tables.
    """
    return tuple(
        name for name in table_names(connection) if name not in set(SCOPED_TABLES)
    )


def schema_digest(connection: sqlite3.Connection, schema: str = "main") -> str:
    """Empreinte du schéma : tables, index, vues, triggers et SQL de création.

    ``schema`` permet de calculer l'empreinte d'une base attachée
    (``restauration``) avec exactement le même algorithme que ``main`` : la
    comparaison de deux schémas ne repose donc sur aucune approximation.
    """
    digest = hashlib.sha256(f"{DIGEST_VERSION}:schema".encode("ascii"))
    rows = connection.execute(
        f"SELECT type, name, tbl_name, IFNULL(sql,'') FROM \"{schema}\".sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    for row in rows:
        digest.update(encode_row(row))
    digest.update(_frame(str(len(rows)).encode("ascii")))
    return digest.hexdigest()


def rows_digest(connection: sqlite3.Connection, table: str) -> tuple[int, str]:
    """Empreinte du contenu d'une table, indépendante de l'ordre physique."""
    try:
        rows = connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
    except sqlite3.OperationalError:  # table WITHOUT ROWID
        rows = connection.execute(f'SELECT * FROM "{table}"').fetchall()
        rows = sorted(rows, key=encode_row)
    digest = hashlib.sha256(f"{DIGEST_VERSION}:rows:{table}".encode("utf-8"))
    for row in rows:
        digest.update(encode_row(tuple(row)))
    digest.update(_frame(str(len(rows)).encode("ascii")))
    return len(rows), digest.hexdigest()


def table_digest(connection: sqlite3.Connection, table: str) -> str:
    return rows_digest(connection, table)[1]


def content_digest(connection: sqlite3.Connection) -> str:
    """Empreinte du contenu **et du schéma**, indépendante du fichier.

    Deux bases de même contenu ont la même empreinte, ce que le SHA-256 d'un
    fichier SQLite ne garantit pas. Une empreinte calculée par une autre
    version de l'algorithme porte une autre valeur et ne doit jamais être
    comparée à celle-ci.
    """
    digest = hashlib.sha256(f"{DIGEST_VERSION}:content".encode("ascii"))
    digest.update(_frame(schema_digest(connection).encode("ascii")))
    for table in table_names(connection):
        count, table_hash = rows_digest(connection, table)
        digest.update(
            _frame(
                f"{table}\x1f{count}\x1f{table_hash}".encode("utf-8")
            )
        )
    return digest.hexdigest()


def tables_digest(connection: sqlite3.Connection, tables: Iterable[str]) -> str:
    digest = hashlib.sha256(f"{DIGEST_VERSION}:tables".encode("ascii"))
    for table in sorted(tables):
        count, table_hash = rows_digest(connection, table)
        digest.update(_frame(f"{table}\x1f{count}\x1f{table_hash}".encode("utf-8")))
    return digest.hexdigest()


def _open_snapshot(path: Path) -> sqlite3.Connection:
    """Connexion de lecture avec **transaction unique** (C05).

    Sans ``BEGIN`` explicite, chaque ``SELECT`` ouvrait sa propre lecture : un
    ecrivain pouvait valider entre deux tables et l'empreinte produite ne
    correspondait alors a **aucun** etat reel. La transaction de lecture fige
    un instantane coherent pour toutes les tables, le schema et les metadonnees.
    """
    connection = connect_ro(path)
    connection.isolation_level = None
    connection.execute("BEGIN")
    return connection


def _fermer_snapshot(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("ROLLBACK")
    except sqlite3.Error:
        pass
    connection.close()


def database_digest(path: Path) -> str:
    connection = _open_snapshot(path)
    try:
        return content_digest(connection)
    finally:
        _fermer_snapshot(connection)


def database_schema_digest(path: Path) -> str:
    connection = _open_snapshot(path)
    try:
        return schema_digest(connection)
    finally:
        _fermer_snapshot(connection)


def _where_id_le(max_id: int | None) -> tuple[str, tuple]:
    if max_id is None:
        return "1=0", ()
    return "id <= ?", (max_id,)


def rows_up_to_digest(
    connection: sqlite3.Connection, table: str, max_id: int | None
) -> str:
    """Empreinte des lignes existantes (``id <= max_id``) d'une table donnée.

    Sert à prouver qu'une insertion n'a modifié aucune ligne antérieure, sans
    se limiter au nombre de lignes.
    """
    clause, params = _where_id_le(max_id)
    rows = connection.execute(f'SELECT * FROM "{table}" WHERE {clause} ORDER BY rowid', params).fetchall()
    digest = hashlib.sha256(f"{DIGEST_VERSION}:prefix:{table}".encode("utf-8"))
    for row in rows:
        digest.update(encode_row(tuple(row)))
    digest.update(_frame(str(len(rows)).encode("ascii")))
    return digest.hexdigest()


def row_digest_excluding(
    connection: sqlite3.Connection,
    table: str,
    key_column: str,
    key: Any,
    exclude_columns: Iterable[str],
) -> str:
    """Empreinte d'une ligne, colonnes exclues mises à part.

    Utilisée pour vérifier que, dans une table modifiée, **seuls** les champs
    prévus changent : les autres colonnes de la même ligne restent identiques.
    """
    excluded = set(exclude_columns)
    cursor = connection.execute(
        f'SELECT * FROM "{table}" WHERE "{key_column}" = ?', (key,)
    )
    names = [description[0] for description in cursor.description]
    raw = cursor.fetchone()
    if raw is None:
        return "absente"
    kept = [value for name, value in zip(names, raw) if name not in excluded]
    digest = hashlib.sha256(f"{DIGEST_VERSION}:row:{table}:{key_column}".encode("utf-8"))
    digest.update(_frame(str(len(kept)).encode("ascii")))
    digest.update(encode_row(kept))
    return digest.hexdigest()


def max_id(connection: sqlite3.Connection, table: str) -> int | None:
    try:
        return connection.execute(f'SELECT MAX(id) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return None


# Fidelite structurelle — algorithme v3, calcule a la demande
# ---------------------------------------------------------------------------
#: Colonnes internes reservees : une table qui les declare est refusee.
COLONNES_ROWID_RESERVEES = ("rowid", "_rowid_", "oid")


def _sql_objet(connection: sqlite3.Connection, schema: str, nom: str) -> str:
    ligne = connection.execute(
        f'SELECT IFNULL(sql, \'\') FROM "{schema}".sqlite_master WHERE name = ?', (nom,)
    ).fetchone()
    return ligne[0] if ligne else ""


def table_xinfo(
    connection: sqlite3.Connection, table: str, schema: str = "main"
) -> list:
    """Colonnes d'une table, y compris generees, pour ``main`` ou une base attachee.

    Les PRAGMA ne sont pas parametrables : pour une base attachee, le nom de
    table est donc controle par une expression reguliere avant concatenation.
    """
    if schema in ("main", "temp"):
        return connection.execute(
            "SELECT * FROM pragma_table_xinfo(?)", (table,)
        ).fetchall()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        raise ValueError(f"nom de table non supporte : {table!r}")
    return connection.execute(f"PRAGMA {schema}.table_xinfo({table})").fetchall()


def structure_table(
    connection: sqlite3.Connection, table: str, schema: str = "main"
) -> dict:
    """Caracteristiques d'une table utiles a la fidelite d'une copie.

    ``rowid_alias`` : la table possede un ``INTEGER PRIMARY KEY`` qui **est**
    le rowid (le copier preserve alors le rowid). ``sans_rowid`` : table
    ``WITHOUT ROWID``. ``colonnes_generees`` : colonnes calculees, exclues de
    l'insertion mais presentes dans l'empreinte de contenu.
    """
    info = table_xinfo(connection, table, schema)
    sql = _sql_objet(connection, schema, table).upper()
    alias = any(int(row[5]) > 0 and str(row[2]).strip().upper() == "INTEGER" for row in info)
    return {
        "nom": table,
        "rowid_alias": alias,
        "sans_rowid": "WITHOUT ROWID" in sql,
        "colonnes_generees": any(int(row[6]) in (2, 3) for row in info),
        "colonnes_reservees": sorted(
            row[1].lower() for row in info if row[1].lower() in COLONNES_ROWID_RESERVEES
        ),
    }


def capacites_sqlite(connection: sqlite3.Connection, schema: str = "main") -> dict:
    """Inventaire des caracteristiques SQLite presentes dans ``schema``.

    Sert a decider, **avant toute modification**, si une copie peut etre
    restauree fidelement. Une caracteristique non supportee doit produire un
    refus explicite, jamais un succes silencieux.
    """
    lignes = connection.execute(
        f'SELECT type, name, IFNULL(sql, \'\') FROM "{schema}".sqlite_master '
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    tables = [nom for typ, nom, _ in lignes if typ == "table"]
    sqls = {nom: sql for _, nom, sql in lignes}
    structures = {nom: structure_table(connection, nom, schema) for nom in tables}
    return {
        "tables": tables,
        "vues": sorted(nom for typ, nom, _ in lignes if typ == "view"),
        "index": sorted(nom for typ, nom, _ in lignes if typ == "index"),
        "triggers": sorted(nom for typ, nom, _ in lignes if typ == "trigger"),
        "tables_virtuelles": sorted(
            nom for nom in tables if sqls.get(nom, "").lstrip().upper().startswith("CREATE VIRTUAL")
        ),
        "tables_autoincrement": sorted(
            nom for nom in tables if "AUTOINCREMENT" in sqls.get(nom, "").upper()
        ),
        "tables_sans_rowid": sorted(nom for nom, st in structures.items() if st["sans_rowid"]),
        "tables_colonnes_generees": sorted(
            nom for nom, st in structures.items() if st["colonnes_generees"]
        ),
        "tables_sans_rowid_alias": sorted(
            nom
            for nom, st in structures.items()
            if not st["rowid_alias"] and not st["sans_rowid"]
        ),
        "colonnes_reservees": sorted(
            nom for nom, st in structures.items() if st["colonnes_reservees"]
        ),
        "sqlite_sequence": connection.execute(
            f'SELECT COUNT(*) FROM "{schema}".sqlite_master '
            "WHERE type='table' AND name='sqlite_sequence'"
        ).fetchone()[0]
        == 1,
        "structures": structures,
    }


def _valeur_pragma(connection: sqlite3.Connection, schema: str, nom: str) -> Any:
    # ``nom`` provient d'une liste fixe et ``schema`` est interne (main ou base
    # attachee) : le PRAGMA ne peut pas etre parametre, le controle est explicite.
    if schema not in ("main", "restauration", "temp"):
        raise ValueError(f"schema non supporte : {schema!r}")
    if nom not in ("user_version", "application_id", "page_size", "encoding", "auto_vacuum"):
        raise ValueError(f"pragma non supporte : {nom!r}")
    return connection.execute(f"PRAGMA {schema}.{nom}").fetchone()[0]


def metadonnees(connection: sqlite3.Connection, schema: str = "main") -> dict:
    """Metadonnees persistantes qui changent le comportement de la base."""
    donnees = {
        "user_version": int(_valeur_pragma(connection, schema, "user_version")),
        "application_id": int(_valeur_pragma(connection, schema, "application_id")),
        "page_size": int(_valeur_pragma(connection, schema, "page_size")),
        "encoding": str(_valeur_pragma(connection, schema, "encoding")),
        "auto_vacuum": int(_valeur_pragma(connection, schema, "auto_vacuum")),
        "sequence": [],
    }
    if connection.execute(
        f'SELECT COUNT(*) FROM "{schema}".sqlite_master '
        "WHERE type='table' AND name='sqlite_sequence'"
    ).fetchone()[0]:
        donnees["sequence"] = [
            (str(nom), int(seq) if seq is not None else None)
            for nom, seq in connection.execute(
                f'SELECT name, seq FROM "{schema}".sqlite_sequence ORDER BY name'
            )
        ]
    return donnees


def metadata_digest(connection: sqlite3.Connection, schema: str = "main") -> str:
    """Empreinte des metadonnees et de ``sqlite_sequence`` (C01, C02)."""
    digest = hashlib.sha256(f"{DIGEST_VERSION_FIDELITE}:metadata:{schema}".encode("utf-8"))
    for cle, valeur in metadonnees(connection, schema).items():
        digest.update(_frame(f"{cle}\x1f{valeur!r}".encode("utf-8")))
    return digest.hexdigest()


def rowid_digest(connection: sqlite3.Connection, schema: str = "main") -> str:
    """Empreinte des rowids reels de chaque table a rowid (C03).

    ``content_digest`` ne voit que les colonnes declarees : deux lignes de meme
    contenu mais de rowid different produisaient la meme empreinte.
    """
    digest = hashlib.sha256(f"{DIGEST_VERSION_FIDELITE}:rowid:{schema}".encode("utf-8"))
    for table in table_names(connection, schema):
        structure = structure_table(connection, table, schema)
        if structure["sans_rowid"] or structure["colonnes_reservees"]:
            digest.update(_frame(f"{table}\x1fnon-applicable".encode("utf-8")))
            continue
        lignes = connection.execute(
            f'SELECT rowid, * FROM "{schema}"."{table}" ORDER BY rowid'
        ).fetchall()
        digest.update(_frame(f"{table}\x1f{len(lignes)}".encode("utf-8")))
        for ligne in lignes:
            digest.update(_frame(encode_row(tuple(ligne))))
    return digest.hexdigest()


def fidelity_digest(connection: sqlite3.Connection, schema: str = "main") -> str:
    """Empreinte de fidelite complete : schema, contenu, rowids, metadonnees.

    C'est elle qui decide si une restauration a conserve **tout** ce qui
    influence le comportement de la base. Une empreinte de contenu identique ne
    suffit pas.
    """
    capacites = capacites_sqlite(connection, schema)
    digest = hashlib.sha256(f"{DIGEST_VERSION_FIDELITE}:fidelite".encode("ascii"))
    for element in (
        schema_digest(connection, schema),
        content_digest(connection) if schema == "main" else "",
        metadata_digest(connection, schema),
        rowid_digest(connection, schema),
        repr(
            {
                "triggers": len(capacites["triggers"]),
                "virtuelles": capacites["tables_virtuelles"],
                "autoincrement": capacites["tables_autoincrement"],
                "sans_rowid": capacites["tables_sans_rowid"],
                "generees": capacites["tables_colonnes_generees"],
            }
        ),
    ):
        digest.update(_frame(str(element).encode("utf-8")))
    return digest.hexdigest()


def database_fidelity_digest(path: Path) -> str:
    connection = _open_snapshot(path)
    try:
        return fidelity_digest(connection)
    finally:
        _fermer_snapshot(connection)


def caracteristiques_non_supportees(
    connection: sqlite3.Connection, schema: str = "main"
) -> list[str]:
    """Motifs de refus explicites, evalues **avant** toute modification."""
    capacites = capacites_sqlite(connection, schema)
    motifs: list[str] = []
    if capacites["tables_virtuelles"]:
        motifs.append(f"tables virtuelles non supportees : {capacites['tables_virtuelles']}")
    if capacites["colonnes_reservees"]:
        motifs.append(
            "colonnes nommees rowid/_rowid_/oid non supportees : "
            f"{capacites['colonnes_reservees']}"
        )
    return motifs
