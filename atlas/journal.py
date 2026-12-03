"""Journaux et etats durables : lecture stricte, ecriture atomique.

Un journal JSONL corrompu n'est jamais ignore silencieusement : la lecture
leve une exception qui porte le fichier, la ligne et le motif. Les etats JSON
sont lus avec la meme exigence. L'ecriture passe par un fichier temporaire
synchronise (fsync) puis un remplacement atomique tolerant aux verrous
transitoires de Windows.

Aucune fonction de ce module ne contacte le reseau ni n'ecrit dans une base.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


class DonneeCorrompue(ValueError):
    """Une donnee persistee n'est pas exploitable en l'etat."""

    def __init__(self, path: Path, reason: str, line: int | None = None):
        self.path = Path(path)
        self.reason = reason
        self.line = line
        self.record = {
            "fichier": str(self.path),
            "ligne": line,
            "motif": reason,
        }
        position = f" ligne {line}" if line is not None else ""
        super().__init__(f"{self.path}{position} : {reason}")


class JournalCorrompu(DonneeCorrompue):
    """Journal JSONL illisible, incomplet ou sans identifiant."""


class EtatCorrompu(DonneeCorrompue):
    """Etat JSON illisible ou de type inattendu."""


def read_jsonl(
    path: Path,
    *,
    required_key: str,
    exception: type[DonneeCorrompue] = JournalCorrompu,
) -> list[dict]:
    """Lit un JSONL sans tolerer de ligne invalide.

    Les lignes vides sont ignorees : elles ne portent aucune information. Une
    ligne non vide qui n'est pas un objet JSON, ou qui n'a pas la cle requise,
    interrompt la lecture et leve. Aucun journal n'est repare automatiquement.
    """
    path = Path(path)
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise exception(path, f"encodage invalide : {exc}") from exc
    except OSError as exc:
        raise exception(path, f"lecture impossible : {type(exc).__name__}: {exc}") from exc
    rows: list[dict] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except ValueError as exc:
            raise exception(path, f"JSON invalide : {exc}", number) from exc
        if not isinstance(payload, dict):
            raise exception(path, "ligne qui n'est pas un objet JSON", number)
        if required_key and not payload.get(required_key):
            raise exception(path, f"champ obligatoire absent : {required_key}", number)
        rows.append(payload)
    return rows


def append_jsonl(path: Path, payload: dict, *, fsync: bool = True) -> None:
    """Ajoute une ligne complete, puis la rend durable."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        stream.write("\n")
        stream.flush()
        if fsync:
            os.fsync(stream.fileno())


def replace_with_retry(source: str, destination: Path, attempts: int = 10) -> None:
    """Remplacement atomique tolerant aux verrous transitoires de Windows."""
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def write_json_atomic(path: Path, payload: Any, *, indent: int = 2) -> None:
    """Ecrit un JSON complet et durable, jamais un fichier partiel."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=indent, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        replace_with_retry(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_json_object(
    path: Path,
    *,
    default: Any = None,
    exception: type[DonneeCorrompue] = EtatCorrompu,
) -> Any:
    """Charge un objet JSON ; un contenu invalide leve au lieu d'etre ignore."""
    path = Path(path)
    if not path.exists():
        return default
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise exception(path, f"encodage invalide : {exc}") from exc
    except OSError as exc:
        raise exception(path, f"lecture impossible : {type(exc).__name__}: {exc}") from exc
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise exception(path, f"JSON invalide : {exc}") from exc
    if not isinstance(payload, dict):
        raise exception(path, "le contenu n'est pas un objet JSON")
    return payload


def file_sha256(path: Path) -> str:
    """Empreinte SHA-256 d'un fichier, en lecture binaire."""
    import hashlib

    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
