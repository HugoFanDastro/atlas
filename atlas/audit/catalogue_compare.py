"""Comparateur local et sans reseau de deux versions de ``psatcat``.

Le comparateur reutilise le parseur strict de schema PROD10 et l'empreinte
SHA-256 de ``atlas.text``. Il ne modifie aucun fichier, ne contacte aucune
source et ne decide d'aucune integration. L'identite de comparaison est
``JCAT`` ; ``Piece`` et ``Name`` restent des champs compares comme les autres.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from atlas.audit.psatcat import (
    PsatcatFormatError,
    PsatcatRow,
    parse_psatcat,
)
from atlas.text import sha256_text


def _row_summary(row: PsatcatRow) -> dict:
    return {
        "jcat": row.jcat,
        "piece": row.piece,
        "name": row.name,
        "ldate": row.get("LDate").strip(),
        "line_number": row.line_number,
    }


def _different_fields(old: PsatcatRow, new: PsatcatRow) -> dict[str, dict[str, str]]:
    changes: dict[str, dict[str, str]] = {}
    for field_name in old.values:
        old_value = old.get(field_name)
        new_value = new.get(field_name)
        if old_value.strip() != new_value.strip():
            changes[field_name] = {"old": old_value, "new": new_value}
    return changes


def compare_catalogues(old_text: str, new_text: str) -> dict:
    """Compare deux catalogues et retourne un rapport deterministe.

    Une modification d'en-tete est refusee : sans schema commun, une
    comparaison champ par champ serait trompeuse. Les ajouts et retraits sont
    etablis par ``JCAT``; un ``JCAT`` present dans les deux versions avec des
    valeurs differentes est un changement, jamais un doublon implicite.
    """
    old = parse_psatcat(old_text)
    new = parse_psatcat(new_text)
    if old.header != new.header:
        raise PsatcatFormatError("les deux catalogues n'ont pas le meme schema")
    old_by = old.by_jcat()
    new_by = new.by_jcat()
    old_keys, new_keys = set(old_by), set(new_by)
    common = sorted(old_keys & new_keys)

    added = [_row_summary(new_by[jcat]) for jcat in sorted(new_keys - old_keys)]
    removed = [_row_summary(old_by[jcat]) for jcat in sorted(old_keys - new_keys)]
    changed = []
    field_counts: Counter[str] = Counter()
    for jcat in common:
        differences = _different_fields(old_by[jcat], new_by[jcat])
        if differences:
            field_counts.update(differences.keys())
            changed.append(
                {
                    "jcat": jcat,
                    "piece": new_by[jcat].piece,
                    "name": new_by[jcat].name,
                    "fields": differences,
                }
            )

    unchanged = len(common) - len(changed)
    return {
        "format": "atlas/prod10/catalogue_compare/1",
        "identite": "JCAT",
        "schema_identique": True,
        "ancien_sha256": old.sha256 or sha256_text(old_text),
        "nouveau_sha256": new.sha256 or sha256_text(new_text),
        "ancien_lignes": len(old.rows),
        "nouveau_lignes": len(new.rows),
        "ajoutes": added,
        "retires": removed,
        "modifies": changed,
        "comptes": {
            "ajoutes": len(added),
            "retires": len(removed),
            "modifies": len(changed),
            "inchanges": unchanged,
        },
        "champs_modifies": dict(sorted(field_counts.items())),
        "aucune_ecriture": True,
        "aucune_surveillance_reelle": True,
    }


def compare_files(old_path: Path, new_path: Path) -> dict:
    """Variante fichier, en UTF-8 strict, sans ecriture."""
    old_text = Path(old_path).read_text(encoding="utf-8")
    new_text = Path(new_path).read_text(encoding="utf-8")
    return compare_catalogues(old_text, new_text)
