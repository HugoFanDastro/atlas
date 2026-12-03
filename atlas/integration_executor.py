"""Exécuteur sécurisé d'intégration des plans Atlas (PROD28).

Le moteur d'application reste ``atlas.plan_apply``. Cette couche ajoute :

* le contrôle strict des huit effectifs ``*_total`` ;
* un verrou d'exploitation fichier/OS couvrant préflight, transaction,
  postflight, restauration et clôture du journal ;
* une autorisation Ed25519 dont l'ancre publique de production est distincte
  du dépôt et absente par défaut ;
* une chaîne d'intégrité liant manifeste de preuves, plans, sauvegarde,
  autorisation, journal et cible ;
* une reprise qui ne réapplique jamais les plans et qui conserve une écriture
  concurrente inconnue au lieu de la restaurer.

Le mode par défaut reste la simulation : la cible est copiée par l'API SQLite,
les plans sont appliqués sur la copie, puis la transaction est annulée.

Le verrou d'exploitation n'est pas une protection contre tous les clients
SQLite. Il empêche deux exécutions Atlas concurrentes ; SQLite ``BEGIN
IMMEDIATE`` reste la protection transactionnelle, et une comparaison de digest
sous ce verrou interdit d'écraser une écriture post-commit non attribuable.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

try:  # dépendance explicite, vérifiée dans le rapport PROD28
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError:  # pragma: no cover - l'absence est signalée à l'usage
    InvalidSignature = None  # type: ignore[assignment]
    serialization = None  # type: ignore[assignment]
    Ed25519PublicKey = None  # type: ignore[assignment]

from atlas.backup import restore_backup, verify_backup
from atlas.integrity import content_digest, database_digest
from atlas.plan_apply import apply as apply_plan

ROOT = Path(__file__).resolve().parents[1]
MAIN_DB = (ROOT / "data" / "atlas.db").resolve()
AUTH_ANCHOR = (ROOT / "config" / "authorization_owner_ed25519.pub.pem").resolve()
TABLES = (
    "missions",
    "launches",
    "space_objects",
    "object_missions",
    "sources",
    "source_snapshots",
    "citations",
    "change_log",
)
REQUIRED_DEPENDENCIES = (
    "atlas/integration_executor.py",
    "atlas/plan_apply.py",
    "atlas/backup.py",
    "atlas/integrity.py",
    "atlas/config.py",
    "atlas/preuves.py",
    "scripts/executer_integration.py",
)
TERMINAL_STATES = {
    "verified",
    "restored",
    "aborted",
    "failed",
    "conflict",
}
INTEGRATION_FORMATS = {
    "atlas/prod26/integration-manifest/1",
    "atlas/integration-manifest/1",
}
AUTH_FORMAT = "atlas/integration-authorization/1"
STATE_FORMAT = "atlas/integration-run/1"
EXECUTOR_ID = "atlas-prod28-executor"
EXECUTOR_LABEL = "integration-prod28"
MAX_AUTH_WINDOW = timedelta(minutes=30)
MAX_CLOCK_SKEW = timedelta(minutes=2)


class Refus(RuntimeError):
    """Refus explicite ; aucune écriture dans la cible."""


class IntegrationFailure(RuntimeError):
    """Échec pendant une exécution déjà engagée."""


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def plan_version(plan: dict) -> str:
    return hashlib.sha256(
        canonical({key: value for key, value in plan.items() if key not in {"version", "date"}}).encode("utf-8")
    ).hexdigest()


def resolve(value: str | Path) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else ROOT / path).resolve()


def relpath(path: Path) -> str:
    return str(Path(path).resolve().relative_to(ROOT)).replace("\\", "/")


def _read_bytes(path: Path) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise Refus(f"fichier illisible {path}: {type(exc).__name__}: {exc}") from exc


def _parse_json_bytes(payload: bytes, path: Path) -> dict:
    try:
        value = json.loads(payload.decode("utf-8"))
    except Exception as exc:
        raise Refus(f"JSON illisible {path}: {type(exc).__name__}: {exc}") from exc
    if not isinstance(value, dict):
        raise Refus(f"objet JSON attendu dans {path}")
    return value


def _load_json(path: Path) -> dict:
    return _parse_json_bytes(_read_bytes(path), path)


def _counts(connection: sqlite3.Connection) -> dict[str, int]:
    return {table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in TABLES}


def _require_count(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Refus(f"effectif invalide {label}: {value!r}")
    return value


def _expected_counts(manifest: dict) -> dict[str, int]:
    effects = manifest.get("expected_effects") or {}
    expected: dict[str, int] = {}
    missing: list[str] = []
    for table in TABLES:
        key = f"{table}_total"
        if key not in effects:
            missing.append(key)
            continue
        expected[table] = _require_count(effects[key], key)
    if missing:
        raise Refus("effectifs obligatoires absents du manifeste : " + ", ".join(missing))
    return expected


def _base_counts(manifest: dict) -> dict[str, int]:
    base = manifest.get("base") or {}
    counts = base.get("before_counts") or base.get("counts") or {}
    expected: dict[str, int] = {}
    for table in TABLES:
        if table not in counts:
            raise Refus(f"effectif de base absent : {table}")
        expected[table] = _require_count(counts[table], f"base.{table}")
    return expected


def _same_file(left: Path, right: Path) -> bool:
    try:
        return left.samefile(right)
    except OSError:
        return False


def inspect_database(path: Path, postconditions: list[dict] | None = None) -> dict:
    """Inspection en lecture seule, transaction de lecture cohérente.

    Les postconditions éventuelles sont exécutées dans la même transaction de
    lecture que l'audit et le digest. Une écriture concurrente ne peut donc pas
    se glisser entre l'inspection et les postconditions après commit.
    """
    path = Path(path).resolve()
    if not path.is_file():
        raise Refus(f"base introuvable : {path}")
    digest_file = sha256_file(path)
    problems: list[str] = []
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, isolation_level=None)
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign = connection.execute("PRAGMA foreign_key_check").fetchall()
        counts = _counts(connection)
        digest = content_digest(connection)
        if postconditions is not None:
            problems.extend(_postconditions(connection, postconditions))
        connection.execute("ROLLBACK")
    finally:
        connection.close()
    if integrity != "ok":
        problems.append(f"integrity_check={integrity}")
    if foreign:
        problems.append(f"foreign_key_check={len(foreign)} ligne(s)")
    return {
        "path": relpath(path),
        "sha256": digest_file,
        "content_digest": digest,
        "counts": counts,
        "integrity_check": integrity,
        "foreign_key_check": [list(row) for row in foreign],
        "problems": problems,
    }


def _check_expected(actual: dict, expected: dict, label: str) -> list[str]:
    problems = []
    for table, value in expected.items():
        if actual.get(table) != value:
            problems.append(f"{label}: {table}={actual.get(table)} au lieu de {value}")
    return problems


def _evidence_refs(value: Any, trail: tuple[str, ...] = ()):
    """Références de preuve exploitables, hors pointeurs de provenance."""
    if isinstance(value, dict):
        for key, item in value.items():
            current = trail + (key,)
            if key == "snapshot" and isinstance(item, str):
                yield current, value, item
            elif key == "path" and isinstance(item, str) and not _is_provenance(current):
                yield current, value, item
            yield from _evidence_refs(item, current)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _evidence_refs(item, trail + (str(index),))


def _is_provenance(trail: tuple[str, ...]) -> bool:
    return any(
        trail[-len(suffix):] == suffix
        for suffix in (
            ("source_plan", "path"),
            ("avenant", "parent"),
            ("preuves", "h2_audit"),
        )
    )


def _read_evidence_manifest(path: Path, payload: bytes | None = None) -> tuple[dict[str, str], dict]:
    payload = _read_bytes(path) if payload is None else payload
    document = _parse_json_bytes(payload, path)
    if document.get("format") not in {"atlas/prod26/evidence-manifest/1", "atlas/evidence-manifest/1"}:
        raise Refus(f"format de manifeste de preuves inconnu : {document.get('format')!r}")
    files = document.get("files")
    if not isinstance(files, list) or not files:
        raise Refus("manifeste de preuves sans fichiers")
    mapping: dict[str, str] = {}
    total_bytes = 0
    for entry in files:
        durable = entry.get("durable")
        expected = entry.get("sha256")
        expected_bytes = entry.get("bytes")
        if not durable or not expected:
            raise Refus("entrée de preuve sans chemin durable ou SHA-256")
        if isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int) or expected_bytes < 0:
            raise Refus(f"taille de preuve invalide : {durable}")
        path = resolve(durable)
        if not path.is_file():
            raise Refus(f"preuve durable absente : {durable}")
        payload = _read_bytes(path)
        actual = sha256_bytes(payload)
        if actual != expected:
            raise Refus(f"preuve durable modifiée : {durable}")
        if len(payload) != expected_bytes:
            raise Refus(f"taille de preuve incohérente : {durable}")
        if relpath(path) in mapping:
            raise Refus(f"preuve durable référencée deux fois : {durable}")
        mapping[relpath(path)] = actual
        source = entry.get("source")
        if isinstance(source, str) and source:
            source_path = resolve(source)
            source_key = relpath(source_path) if source_path.exists() else str(Path(source)).replace("\\", "/")
            if source_key in mapping and mapping[source_key] != actual:
                raise Refus(f"source de preuve référencée avec deux empreintes : {source}")
            mapping.setdefault(source_key, actual)
        total_bytes += len(payload)
    if document.get("total_files") is not None and int(document["total_files"]) != len(files):
        raise Refus("total_files du manifeste de preuves incohérent")
    if document.get("total_bytes") is not None and int(document["total_bytes"]) != total_bytes:
        raise Refus("total_bytes du manifeste de preuves incohérent")
    return mapping, document


def load_integration_manifest(path: Path) -> dict:
    path = resolve(path)
    if not path.is_file():
        raise Refus(f"manifeste d'intégration absent : {path}")
    payload = _read_bytes(path)
    document = _parse_json_bytes(payload, path)
    if document.get("format") not in INTEGRATION_FORMATS:
        raise Refus(f"format de manifeste d'intégration inconnu : {document.get('format')!r}")
    entries = document.get("plans")
    order = document.get("order")
    if not isinstance(entries, list) or not entries or not isinstance(order, list):
        raise Refus("manifeste sans liste de plans ou ordre")
    names = [entry.get("name") for entry in entries]
    if len(names) != len(set(names)) or names != order:
        raise Refus("ordre ou noms de plans incohérents")
    evidence_ref = document.get("evidence") or {}
    evidence_path = evidence_ref.get("manifest")
    evidence_sha = evidence_ref.get("sha256")
    if not evidence_path or not evidence_sha:
        raise Refus("manifeste sans manifeste de preuves ou sans son SHA-256")
    evidence_abs = resolve(evidence_path)
    evidence_bytes = _read_bytes(evidence_abs)
    if sha256_bytes(evidence_bytes) != evidence_sha:
        raise Refus("le manifeste de preuves ne correspond pas à son SHA-256 déclaré")
    evidence_map, evidence_document = _read_evidence_manifest(evidence_abs, evidence_bytes)
    loaded = []
    executor_ref = document.get("executor") or {}
    if executor_ref:
        if resolve(executor_ref.get("path", "")) != Path(__file__).resolve():
            raise Refus("le manifeste référence un autre exécuteur")
        if executor_ref.get("sha256") != sha256_file(Path(__file__)):
            raise Refus("l'exécuteur a changé depuis la préparation du manifeste")
    for entry in entries:
        plan_path = resolve(entry["path"])
        if not plan_path.is_file():
            raise Refus(f"plan absent : {entry['path']}")
        plan_payload = _read_bytes(plan_path)
        if sha256_bytes(plan_payload) != entry.get("sha256"):
            raise Refus(f"plan modifié : {entry['name']}")
        plan = _parse_json_bytes(plan_payload, plan_path)
        if plan.get("version") != plan_version(plan):
            raise Refus(f"version non reproductible : {entry['name']}")
        if entry.get("version") != plan.get("version"):
            raise Refus(f"version déclarée différente du plan réel : {entry['name']}")
        if plan.get("execute") is not False or plan.get("approved") is not False:
            raise Refus(f"plan non exécutable ou déjà approuvé : {entry['name']}")
        declared = entry.get("declared_operations") or {}
        if declared.get("operations") is not None and int(declared["operations"]) != len(plan.get("operations") or []):
            raise Refus(f"nombre d'opérations déclaré incohérent : {entry['name']}")
        for trail, owner, reference in _evidence_refs(plan):
            if reference.startswith("tmp_validation/"):
                raise Refus(f"preuve temporaire dans le plan {entry['name']} : {'/'.join(trail)}")
            evidence_path = resolve(reference)
            if not evidence_path.is_file():
                raise Refus(f"preuve absente dans le plan {entry['name']} : {reference}")
            sealed = evidence_map.get(relpath(evidence_path))
            if sealed is None:
                raise Refus(
                    f"référence de preuve hors du manifeste scellé dans {entry['name']} : "
                    f"{'/'.join(trail)} -> {reference}"
                )
            declared = owner.get("snapshot_sha256") or owner.get("sha256")
            if declared is not None and declared != sealed:
                raise Refus(
                    f"empreinte déclarée différente du manifeste scellé dans {entry['name']} : "
                    f"{'/'.join(trail)} -> {reference}"
                )
            if sha256_file(evidence_path) != sealed:
                raise Refus(f"preuve modifiée dans le plan {entry['name']} : {reference}")
        loaded.append({"name": entry["name"], "path": plan_path, "plan": plan})
    return {
        "path": path,
        "sha256": sha256_bytes(payload),
        "data": document,
        "plans": loaded,
        "evidence_map": evidence_map,
        "evidence_document": evidence_document,
        "evidence_sha256": evidence_sha,
    }


def _parse_instant(value: str, label: str) -> datetime:
    try:
        instant = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise Refus(f"{label} invalide : {value!r}") from exc
    if instant.tzinfo is None:
        raise Refus(f"{label} sans fuseau horaire : {value!r}")
    return instant


def check_authorization_window(
    auth: dict,
    *,
    allow_expired: bool = False,
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Valide la fenêtre d'autorisation, y compris juste avant le BEGIN."""
    issued = _parse_instant(auth.get("issued_at", ""), "issued_at")
    expires = _parse_instant(auth.get("expires_at", ""), "expires_at")
    current = now or datetime.now(timezone.utc)
    if expires <= issued:
        raise Refus("fenêtre d'autorisation invalide")
    if expires - issued > MAX_AUTH_WINDOW:
        raise Refus("fenêtre d'autorisation trop longue")
    if issued > current + MAX_CLOCK_SKEW:
        raise Refus("autorisation datée dans le futur")
    if not allow_expired and expires <= current:
        raise Refus("autorisation expirée")
    return issued, expires


def _public_anchor(test_only: bool, anchor_path: Path | None) -> Path:
    if test_only:
        if anchor_path is None:
            raise Refus("ancre publique de test absente")
        path = resolve(anchor_path)
        if path == AUTH_ANCHOR:
            raise Refus("une autorisation de test ne peut pas utiliser l'ancre de production")
        return path
    if anchor_path is not None:
        raise Refus("l'ancre de production est fixe ; --anchor est réservé aux tests")
    return AUTH_ANCHOR


def _verify_authorization_signature(auth: dict, anchor_path: Path) -> str:
    if Ed25519PublicKey is None or serialization is None or InvalidSignature is None:
        raise Refus("cryptography/Ed25519 indisponible : autorisation non vérifiable")
    signature = auth.get("signature")
    if not isinstance(signature, dict):
        raise Refus("autorisation non signée")
    if signature.get("scheme") != "ed25519":
        raise Refus(f"schéma de signature non supporté : {signature.get('scheme')!r}")
    value = signature.get("value")
    if not isinstance(value, str):
        raise Refus("signature absente")
    if not anchor_path.is_file():
        raise Refus(f"ancre publique de production absente : {anchor_path}")
    anchor_bytes = _read_bytes(anchor_path)
    try:
        public_key = serialization.load_pem_public_key(anchor_bytes)
    except Exception as exc:
        raise Refus(f"ancre publique illisible : {type(exc).__name__}: {exc}") from exc
    if not isinstance(public_key, Ed25519PublicKey):
        raise Refus("l'ancre publique n'est pas une clé Ed25519")
    key_sha = sha256_bytes(anchor_bytes)
    if signature.get("public_key_sha256") != key_sha:
        raise Refus("l'empreinte de l'ancre publique ne correspond pas à la signature")
    payload = canonical({key: value_ for key, value_ in auth.items() if key != "signature"}).encode("utf-8")
    try:
        public_key.verify(base64.b64decode(value, validate=True), payload)
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise Refus(f"signature d'autorisation invalide : {type(exc).__name__}") from exc
    return key_sha


def load_authorization(
    path: Path,
    manifest: dict,
    target: Path,
    *,
    confirm: str | None,
    state_path: Path | None = None,
    anchor_path: Path | None = None,
    allow_expired: bool = False,
    require_confirmation: bool = True,
) -> dict:
    path = resolve(path)
    if not path.is_file():
        raise Refus(f"autorisation absente : {path}")
    auth = _load_json(path)
    if auth.get("format") != AUTH_FORMAT:
        raise Refus(f"format d'autorisation inconnu : {auth.get('format')!r}")
    test_only = bool(auth.get("test_only"))
    anchor = _public_anchor(test_only, anchor_path)
    key_sha = _verify_authorization_signature(auth, anchor)
    if auth.get("granted") is not True:
        raise Refus("autorisation non accordée")
    if not auth.get("authorization_id"):
        raise Refus("autorisation sans identifiant")
    if auth.get("mode") != ("test" if test_only else "production"):
        raise Refus("mode d'autorisation incohérent")
    check_authorization_window(auth, allow_expired=allow_expired)
    state_ref = auth.get("state") or {}
    authorized_state = resolve(state_ref["path"]) if state_ref.get("path") else None
    if authorized_state is None:
        raise Refus("autorisation sans journal d'exécution lié")
    if state_path is not None and resolve(state_path) != authorized_state:
        raise Refus("journal d'exécution différent de celui de l'autorisation")
    if require_confirmation and (confirm is None or confirm != auth.get("confirmation")):
        raise Refus("confirmation explicite absente ou incorrecte")
    target = resolve(target)
    base = auth.get("base") or {}
    if resolve(base.get("path", "")) != target:
        raise Refus("autorisation liée à une autre base cible")
    if test_only:
        if target == MAIN_DB or _same_file(target, MAIN_DB):
            raise Refus("autorisation expérimentale interdite sur data/atlas.db (alias ou lien physique)")
    else:
        if target != MAIN_DB:
            raise Refus("autorisation de production liée à une autre cible que data/atlas.db")
    manifest_ref = auth.get("manifest") or {}
    if resolve(manifest_ref.get("path", "")) != manifest["path"]:
        raise Refus("autorisation liée à un autre manifeste")
    if manifest_ref.get("sha256") != manifest["sha256"]:
        raise Refus("le manifeste a changé depuis l'autorisation")
    executor = auth.get("executor") or {}
    executor_path = resolve(executor.get("path", ""))
    if executor_path != Path(__file__).resolve() or executor.get("sha256") != sha256_file(executor_path):
        raise Refus("l'exécuteur ou son empreinte ne correspond pas à l'autorisation")
    dependencies = auth.get("dependencies") or []
    if not isinstance(dependencies, list):
        raise Refus("dépendances d'autorisation invalides")
    seen: set[str] = set()
    for dependency in dependencies:
        dependency_path = str(dependency.get("path", ""))
        if dependency_path in seen:
            raise Refus(f"dépendance déclarée deux fois : {dependency_path}")
        seen.add(dependency_path)
        dep_path = resolve(dependency_path)
        if not dep_path.is_file() or dependency.get("sha256") != sha256_file(dep_path):
            raise Refus(f"dépendance opérationnelle modifiée : {dependency.get('path')}")
    missing = [path for path in REQUIRED_DEPENDENCIES if path not in seen]
    if missing:
        raise Refus("dépendances obligatoires absentes de l'autorisation : " + ", ".join(missing))
    backup = auth.get("backup") or {}
    backup_path = resolve(backup.get("path", ""))
    if not backup_path.is_file():
        raise Refus(f"sauvegarde préalable absente : {backup_path}")
    if sha256_file(backup_path) != backup.get("sha256"):
        raise Refus("la sauvegarde préalable a changé")
    if database_digest(backup_path) != backup.get("logical_digest"):
        raise Refus("le contenu de la sauvegarde ne correspond pas à l'autorisation")
    manifest_backup = (manifest["data"].get("backup") or {})
    if manifest_backup:
        if resolve(manifest_backup.get("path", "")) != backup_path:
            raise Refus("la sauvegarde de l'autorisation diffère de celle du manifeste")
        if manifest_backup.get("sha256") != backup.get("sha256"):
            raise Refus("l'empreinte de sauvegarde diffère entre manifeste et autorisation")
        if manifest_backup.get("logical_digest") != backup.get("logical_digest"):
            raise Refus("l'empreinte logique de sauvegarde diffère entre manifeste et autorisation")
    return {
        "path": path,
        "sha256": sha256_file(path),
        "data": auth,
        "test_only": test_only,
        "backup_path": backup_path,
        "anchor_path": anchor,
        "anchor_sha256": key_sha,
    }


def verify_backup_for_run(auth: dict, base: dict, manifest: dict | None = None) -> dict:
    """Contrôle direct sauvegarde ↔ état initial, sans se contenter des comptages."""
    backup = auth["backup_path"]
    check = verify_backup(backup)
    if not check["ok"]:
        raise Refus(f"sauvegarde non conforme : {check}")
    digest = database_digest(backup)
    backup_connection = sqlite3.connect(f"file:{backup.as_posix()}?mode=ro", uri=True)
    try:
        counts = _counts(backup_connection)
    finally:
        backup_connection.close()
    auth_backup = auth["data"].get("backup") or {}
    if digest != auth_backup.get("logical_digest"):
        raise Refus("empreinte logique de sauvegarde incohérente")
    if counts != base["counts"]:
        raise Refus("comptages de la sauvegarde différents de l'état de base")
    if digest != base["content_digest"]:
        raise Refus("la sauvegarde n'a pas le même digest logique que l'état initial de la cible")
    if sha256_file(backup) != auth_backup.get("sha256"):
        raise Refus("le fichier de sauvegarde a changé depuis l'autorisation")
    if manifest is not None:
        manifest_backup = manifest["data"].get("backup") or {}
        if manifest_backup.get("path") and resolve(manifest_backup["path"]) != backup:
            raise Refus("la sauvegarde du manifeste diffère de la sauvegarde autorisée")
        if manifest_backup.get("logical_digest") != digest:
            raise Refus("le manifeste ne porte pas le digest logique de la sauvegarde")
        if manifest_backup.get("sha256") != auth_backup.get("sha256"):
            raise Refus("le manifeste ne porte pas le SHA-256 de la sauvegarde")
    with tempfile.TemporaryDirectory(prefix="atlas_restore_check_") as temporary:
        restored = Path(temporary) / "restauree.db"
        result = restore_backup(
            backup,
            target_path=restored,
            force=True,
            expected_digest=digest,
        )
        if not result.get("correspondance") or result.get("verdict") not in {
            "restauration_validee",
            "restauration_validee_avec_ecriture_posterieure",
        }:
            raise Refus(f"sauvegarde non restaurable : {result.get('verdict')}")
        if database_digest(restored) != digest:
            raise Refus("restauration de contrôle différente de la sauvegarde")
    return {"integrity": check, "logical_digest": digest, "counts": counts}


def _write_state(path: Path, state: dict, *, exclusive: bool = False) -> None:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    if exclusive:
        descriptor = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            path.unlink(missing_ok=True)
            raise
        _fsync_directory(path.parent)
        return
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _read_state(path: Path) -> dict:
    path = resolve(path)
    if not path.is_file():
        raise Refus(f"journal d'exécution absent : {path}")
    state = _load_json(path)
    if state.get("format") != STATE_FORMAT:
        raise Refus("format de journal d'exécution inconnu")
    if not state.get("run_id"):
        raise Refus("journal sans identifiant d'exécution")
    return state


class OperatingLock:
    """Verrou d'exploitation fichier/OS, non substituable à SQLite.

    Windows utilise ``msvcrt.locking`` ; POSIX utilise ``fcntl.flock``. Le
    fichier est conservé (aucune suppression concurrente) et le verrou est
    relâché par fermeture du descripteur, y compris après interruption.
    """

    def __init__(self, target: Path):
        self.path = target.with_name(target.name + ".atlas-integration.lock")
        self._handle = None

    def __enter__(self) -> "OperatingLock":
        descriptor = os.open(str(self.path), os.O_CREAT | os.O_RDWR)
        handle = os.fdopen(descriptor, "r+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write("\0")
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise Refus(f"une autre exécution Atlas détient le verrou : {self.path}") from exc
            else:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise Refus(f"une autre exécution Atlas détient le verrou : {self.path}") from exc
        except Exception:
            handle.close()
            raise
        self._handle = handle
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()


def lock_status(target: Path) -> dict:
    """État non destructif du verrou d'exploitation.

    Un fichier présent mais non verrouillé est résiduel : il ne doit pas être
    confondu avec une exécution active. Aucun octet n'est écrit, le fichier
    n'est ni supprimé ni tronqué.
    """
    path = Path(target).with_name(Path(target).name + ".atlas-integration.lock")
    status = {
        "path": str(path),
        "present": path.exists(),
        "held": False,
        "stale": False,
        "error": None,
    }
    if not status["present"]:
        return status
    try:
        if os.name == "nt":
            handle = path.open("r+b")
        else:
            handle = path.open("rb")
        try:
            if os.name == "nt":
                import msvcrt

                if path.stat().st_size == 0:
                    status["stale"] = True
                    return status
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    status["held"] = True
                else:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    status["held"] = True
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
    except OSError as exc:
        status["held"] = None
        status["error"] = f"{type(exc).__name__}: {exc}"
    if status["held"] is False:
        status["stale"] = True
    return status


def lock_diagnostic(target: Path) -> tuple[dict, str | None]:
    """Retourne l'état du verrou et le problème bloquant éventuel."""
    status = lock_status(target)
    if status["held"] is True:
        return status, (
            "verrou d'exploitation effectivement détenu : une exécution Atlas "
            "est peut-être en cours"
        )
    if status["held"] is None:
        return status, (
            "verrou d'exploitation présent mais son état n'a pas pu être "
            f"déterminé : {status['error']}"
        )
    return status, None


def _run_state(
    *,
    target: Path,
    manifest: dict,
    auth: dict,
    backup_digest: str,
    base: dict,
    state_path: Path,
) -> dict:
    return {
        "format": STATE_FORMAT,
        "run_id": str(uuid.uuid4()),
        "status": "in_transaction",
        "stage": "preflight",
        "created_at": utcnow(),
        "updated_at": utcnow(),
        "executor": EXECUTOR_ID,
        "executor_sha256": sha256_file(Path(__file__)),
        "authorization_id": auth["data"]["authorization_id"],
        "authorization_path": relpath(auth["path"]),
        "authorization_sha256": auth["sha256"],
        "anchor_sha256": auth["anchor_sha256"],
        "manifest": relpath(manifest["path"]),
        "manifest_sha256": manifest["sha256"],
        "target": relpath(target),
        "target_sha256_before": base["sha256"],
        "target_digest_before": base["content_digest"],
        "target_counts_before": base["counts"],
        "backup": relpath(auth["backup_path"]),
        "backup_sha256": sha256_file(auth["backup_path"]),
        "backup_digest": backup_digest,
        "mode": "test" if auth["test_only"] else "production",
        "stats": {},
        "postconditions": [],
        "error": None,
    }


def _write_transition(state_path: Path, state: dict, status: str, **changes: Any) -> None:
    state["status"] = status
    state["updated_at"] = utcnow()
    state.update(changes)
    _write_state(state_path, state)


def _validate_runtime_state(state: dict, target: Path) -> None:
    if resolve(state.get("target", "")) != target:
        raise Refus("journal lié à une autre base cible")
    if state.get("status") not in TERMINAL_STATES:
        raise Refus("une exécution non terminée existe ; utiliser --recover")
    raise Refus(f"exécution déjà consommée avec le statut {state.get('status')}")


def _apply_plans(connection: sqlite3.Connection, plans: list[dict], now: str) -> dict:
    stats = Counter()
    for entry in plans:
        part = apply_plan(
            connection,
            entry["plan"],
            atomic=True,
            applied_by=EXECUTOR_LABEL,
            now=now,
        )
        stats.update(part)
    return dict(stats)


def _postcondition_is_read_only(sql: str) -> bool:
    """Une seule requête SELECT/WITH, sans seconde instruction."""
    stripped = str(sql).strip()
    if not stripped:
        return False
    head = stripped.split(None, 1)[0].lower()
    if head not in {"select", "with"}:
        return False
    body = stripped[:-1] if stripped.endswith(";") else stripped
    return ";" not in body


def _read_only_authorizer(action, arg1, arg2, dbname, trigger):
    """Autorise uniquement les lectures pendant une postcondition."""
    allowed = {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
    }
    recursive = getattr(sqlite3, "SQLITE_RECURSIVE", None)
    if recursive is not None:
        allowed.add(recursive)
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def _postconditions(connection: sqlite3.Connection, checks: list[dict]) -> list[str]:
    """Exécute les postconditions scientifiques sans aucune écriture possible.

    L'autoriseur SQLite refuse toute action autre qu'une lecture : même une
    requête trompeuse ne peut ni modifier la base ni changer son schéma.
    """
    problems = []
    connection.set_authorizer(_read_only_authorizer)
    try:
        for index, check in enumerate(checks):
            sql = check.get("sql")
            if not sql:
                problems.append(f"postcondition {index}: requête absente")
                continue
            if not _postcondition_is_read_only(sql):
                problems.append(f"postcondition {index}: requête non strictement en lecture")
                continue
            try:
                row = connection.execute(sql).fetchone()
            except Exception as exc:
                problems.append(f"postcondition {index}: {type(exc).__name__}: {exc}")
                continue
            value = None if row is None else row[0]
            expected = check.get("equals")
            if value != expected:
                problems.append(f"postcondition {index}: {value!r} != {expected!r}")
    finally:
        connection.set_authorizer(None)
    return problems


def _postconditions_after_commit(path: Path, checks: list[dict]) -> list[str]:
    """Postconditions après commit, sur une connexion strictement en lecture."""
    path = Path(path).resolve()
    connection = sqlite3.connect(
        f"file:{path.as_posix()}?mode=ro", uri=True, isolation_level=None
    )
    try:
        connection.execute("PRAGMA query_only=ON")
        return _postconditions(connection, checks)
    finally:
        connection.close()


def _verify_connection(connection: sqlite3.Connection, manifest: dict, base: dict) -> dict:
    expected_counts = _expected_counts(manifest["data"])
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    foreign = connection.execute("PRAGMA foreign_key_check").fetchall()
    counts = _counts(connection)
    problems = []
    if integrity != "ok":
        problems.append(f"integrity_check={integrity}")
    if foreign:
        problems.append(f"foreign_key_check={len(foreign)} ligne(s)")
    problems.extend(_check_expected(counts, expected_counts, "après application"))
    if counts.get("missions", 0) < base["counts"].get("missions", 0):
        problems.append("régression du nombre de missions")
    problems.extend(_postconditions(connection, manifest["data"].get("postconditions") or []))
    return {
        "integrity_check": integrity,
        "foreign_key_check": [list(row) for row in foreign],
        "counts": counts,
        "content_digest": content_digest(connection),
        "problems": problems,
    }


def _restore_after_commit(
    target: Path,
    backup: Path,
    backup_digest: str,
    current_digest: str,
) -> dict:
    """Restaure uniquement l'état exact observé, sous verrou d'exploitation.

    ``expected_target_digest`` est revérifié par ``restore_backup`` dans sa
    transaction ``BEGIN IMMEDIATE`` : une écriture concurrente entre le
    diagnostic et la restauration fait refuser celle-ci.
    """
    before = inspect_database(target)
    if before["content_digest"] != current_digest:
        raise IntegrationFailure(
            "la cible a changé entre le diagnostic et la restauration ; "
            "aucune restauration, diagnostic requis"
        )
    result = restore_backup(
        backup,
        target_path=target,
        force=True,
        expected_digest=backup_digest,
        expected_target_digest=current_digest,
        keep_pre_restore=True,
    )
    after = inspect_database(target)
    if not result.get("correspondance") or after["content_digest"] != backup_digest:
        raise IntegrationFailure(
            "restauration post-commit non prouvée "
            f"(verdict={result.get('verdict')!r}, digest={after['content_digest'][:16]}…)"
        )
    return result


def _post_commit(
    target: Path,
    state_path: Path,
    state: dict,
    manifest: dict,
    auth: dict,
) -> dict:
    post = inspect_database(
        target, manifest["data"].get("postconditions") or []
    )
    problems = list(post["problems"])
    problems.extend(_check_expected(post["counts"], _expected_counts(manifest["data"]), "après commit"))
    state["postconditions"] = problems
    expected = state.get("expected_content_digest")
    if not expected:
        _write_transition(state_path, state, "conflict", error="état préparé sans digest attendu")
        return {"mode": "apply", "resultat": "conflit", "target": relpath(target), "problems": problems, "state": relpath(state_path)}
    if post["content_digest"] != expected:
        _write_transition(
            state_path,
            state,
            "conflict",
            post_commit_digest=post["content_digest"],
            error="écriture concurrente ou état inconnu après commit ; aucune restauration automatique",
        )
        return {
            "mode": "apply",
            "resultat": "conflit",
            "target": relpath(target),
            "problems": problems,
            "digest_apres_commit": post["content_digest"],
            "state": relpath(state_path),
            "diagnostic_requis": True,
        }
    if problems:
        _write_transition(state_path, state, "restoring", restore_diagnostic=problems)
        try:
            restored = _restore_after_commit(
                target,
                auth["backup_path"],
                state["backup_digest"],
                post["content_digest"],
            )
        except Exception as exc:
            _write_transition(
                state_path,
                state,
                "restore_failed",
                error=f"{type(exc).__name__}: {exc}",
                restore_diagnostic=problems,
            )
            return {
                "mode": "apply",
                "resultat": "restauration_echouee",
                "target": relpath(target),
                "error": state["error"],
                "problems": problems,
                "state": relpath(state_path),
            }
        _write_transition(
            state_path,
            state,
            "restored",
            restore={"verdict": restored.get("verdict"), "digest": state["backup_digest"]},
        )
        return {
            "mode": "apply",
            "resultat": "restaure",
            "target": relpath(target),
            "stats": state["stats"],
            "post_problems": problems,
            "state": relpath(state_path),
        }
    _write_transition(state_path, state, "verified", after=post)
    return {
        "mode": "apply",
        "resultat": "ok",
        "target": relpath(target),
        "stats": state["stats"],
        "before_commit": state.get("before_commit"),
        "after": post,
        "state": relpath(state_path),
    }


def simulate(
    manifest_path: Path,
    target: Path,
    *,
    authorization_path: Path | None = None,
    confirm: str | None = None,
    anchor_path: Path | None = None,
) -> dict:
    """Simulation par défaut : aucune écriture dans la cible."""
    target = resolve(target)
    manifest = load_integration_manifest(manifest_path)
    base_expected = manifest["data"].get("base") or {}
    if resolve(base_expected.get("path", "")) != target:
        raise Refus("la cible ne correspond pas au manifeste")
    base = inspect_database(target)
    problems = _check_expected(base["counts"], _base_counts(manifest["data"]), "base")
    problems.extend(base["problems"])
    if base_expected.get("sha256") and base["sha256"] != base_expected["sha256"]:
        problems.append("SHA-256 de la base différent du manifeste")
    if base_expected.get("logical_digest") and base["content_digest"] != base_expected["logical_digest"]:
        problems.append("digest logique de la base différent du manifeste")
    if problems:
        raise Refus("préconditions de simulation non remplies : " + " ; ".join(problems))
    if authorization_path is not None:
        load_authorization(
            authorization_path,
            manifest,
            target,
            confirm=confirm,
            anchor_path=anchor_path,
        )
    with tempfile.TemporaryDirectory(prefix="atlas_simulation_") as temporary:
        copy = Path(temporary) / "simulation.db"
        source = sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True)
        destination = sqlite3.connect(copy)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        connection = sqlite3.connect(copy, isolation_level=None)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=1000")
        try:
            connection.execute("BEGIN IMMEDIATE")
            stats = _apply_plans(connection, manifest["plans"], utcnow())
            verification = _verify_connection(connection, manifest, base)
            connection.execute("ROLLBACK")
        except Exception:
            connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()
    return {
        "mode": "simulation",
        "resultat": "ok" if not verification["problems"] else "echec",
        "target": relpath(target),
        "base_sha256_before": base["sha256"],
        "base_sha256_after": sha256_file(target),
        "stats": stats,
        "verification": verification,
        "writes_target": False,
    }


def apply(
    manifest_path: Path,
    target: Path,
    *,
    authorization_path: Path,
    state_path: Path,
    confirm: str | None,
    anchor_path: Path | None = None,
    hook: Callable[[str], None] | None = None,
) -> dict:
    """Exécution réelle sur une cible autorisée, sur copie de test ou base principale."""
    target = resolve(target)
    state_path = resolve(state_path)
    with OperatingLock(target):
        manifest = load_integration_manifest(manifest_path)
        if resolve((manifest["data"].get("base") or {}).get("path", "")) != target:
            raise Refus("la cible ne correspond pas au manifeste")
        initial = inspect_database(target)
        problems = _check_expected(initial["counts"], _base_counts(manifest["data"]), "base")
        problems.extend(initial["problems"])
        expected_base = manifest["data"].get("base") or {}
        if expected_base.get("sha256") and initial["sha256"] != expected_base["sha256"]:
            problems.append("SHA-256 de la base différent du manifeste")
        if expected_base.get("logical_digest") and initial["content_digest"] != expected_base["logical_digest"]:
            problems.append("digest logique de la base différent du manifeste")
        if problems:
            raise Refus("préconditions non remplies : " + " ; ".join(problems))
        auth = load_authorization(
            authorization_path,
            manifest,
            target,
            confirm=confirm,
            state_path=state_path,
            anchor_path=anchor_path,
        )
        base_auth = auth["data"].get("base") or {}
        if initial["sha256"] != base_auth.get("sha256"):
            raise Refus("la base a changé depuis l'autorisation")
        if initial["content_digest"] != base_auth.get("logical_digest"):
            raise Refus("le contenu de la base a changé depuis l'autorisation")
        auth_counts = base_auth.get("before_counts") or base_auth.get("counts")
        if auth_counts and initial["counts"] != auth_counts:
            raise Refus("comptages de la base différents de l'autorisation")
        backup = verify_backup_for_run(auth, initial, manifest)
        if state_path.exists():
            _validate_runtime_state(_read_state(state_path), target)
        connection = sqlite3.connect(f"file:{target.as_posix()}?mode=rw", uri=True, isolation_level=None)
        committed = False
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=1000")
            if hook:
                hook("before_transaction")
            # Dernier contrôle temporel : aucune transaction n'est engagée si
            # l'autorisation a expiré pendant les vérifications précédentes.
            check_authorization_window(auth["data"])
            try:
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise Refus(f"accès concurrent incompatible : verrou SQLite refusé ({exc})") from exc
            # BEGIN IMMEDIATE peut attendre le verrou SQLite. La fenêtre est
            # revérifiée après acquisition et avant toute lecture d'état ou
            # mutation, afin de couvrir une expiration pendant cette attente.
            check_authorization_window(auth["data"])
            locked = {
                "sha256": sha256_file(target),
                "content_digest": content_digest(connection),
                "counts": _counts(connection),
            }
            if locked["content_digest"] != initial["content_digest"]:
                raise Refus("la base a changé entre le contrôle et le verrou SQLite")
            if locked["sha256"] != initial["sha256"]:
                raise Refus("le fichier de base a changé entre le contrôle et le verrou SQLite")
            state = _run_state(
                target=target,
                manifest=manifest,
                auth=auth,
                base=initial,
                backup_digest=backup["logical_digest"],
                state_path=state_path,
            )
            _write_state(state_path, state, exclusive=True)
            run_now = utcnow()
            try:
                stats = _apply_plans(connection, manifest["plans"], run_now)
                before_commit = _verify_connection(connection, manifest, initial)
                if before_commit["problems"]:
                    raise IntegrationFailure(" ; ".join(before_commit["problems"]))
                state["stats"] = stats
                state["before_commit"] = before_commit
                state["expected_content_digest"] = before_commit["content_digest"]
                state["expected_counts"] = before_commit["counts"]
                _write_transition(state_path, state, "ready_to_commit", stage="before_commit")
                if hook:
                    hook("before_commit")
                connection.execute("COMMIT")
                committed = True
                _write_transition(state_path, state, "committed", stage="after_commit")
                if hook:
                    hook("after_commit")
                return _post_commit(target, state_path, state, manifest, auth)
            except Exception as exc:
                if not committed:
                    try:
                        connection.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    _write_transition(state_path, state, "failed", error=f"{type(exc).__name__}: {exc}")
                    return {
                        "mode": "apply",
                        "resultat": "echec",
                        "target": relpath(target),
                        "error": state["error"],
                        "state": relpath(state_path),
                    }
                _write_transition(
                    state_path,
                    state,
                    "committed",
                    stage="after_commit_interrompu",
                    error=f"{type(exc).__name__}: {exc}",
                )
                return {
                    "mode": "apply",
                    "resultat": "interrompu_apres_commit",
                    "target": relpath(target),
                    "error": state["error"],
                    "state": relpath(state_path),
                }
        finally:
            connection.close()


def _validate_recovery_bindings(
    state: dict,
    manifest: dict,
    auth: dict,
    target: Path,
) -> None:
    if resolve(state.get("target", "")) != target:
        raise Refus("journal lié à une autre base cible")
    if state.get("manifest") != relpath(manifest["path"]):
        raise Refus("journal lié à un autre manifeste")
    if state.get("manifest_sha256") != manifest["sha256"]:
        raise Refus("manifeste modifié depuis le journal")
    if state.get("authorization_id") != auth["data"].get("authorization_id"):
        raise Refus("autorisation différente de celle du journal")
    if state.get("authorization_path") != relpath(auth["path"]):
        raise Refus("chemin d'autorisation différent de celui du journal")
    if state.get("authorization_sha256") != auth["sha256"]:
        raise Refus("autorisation modifiée depuis le journal")
    if state.get("anchor_sha256") != auth["anchor_sha256"]:
        raise Refus("ancre publique différente de celle du journal")
    if state.get("executor") != EXECUTOR_ID:
        raise Refus("exécuteur différent de celui du journal")
    if state.get("executor_sha256") != (auth["data"].get("executor") or {}).get("sha256"):
        raise Refus("empreinte d'exécuteur différente de l'autorisation")
    if state.get("backup") != relpath(auth["backup_path"]):
        raise Refus("sauvegarde différente de celle du journal")
    if state.get("backup_sha256") != sha256_file(auth["backup_path"]):
        raise Refus("sauvegarde modifiée depuis le journal")
    if state.get("backup_digest") != (auth["data"].get("backup") or {}).get("logical_digest"):
        raise Refus("digest de sauvegarde différent de celui du journal")
    if state.get("mode") != ("test" if auth["test_only"] else "production"):
        raise Refus("mode d'exécution différent de l'autorisation")
    if state.get("target_digest_before") != auth["data"].get("base", {}).get("logical_digest"):
        raise Refus("état initial de la cible différent de l'autorisation")
    if state.get("target_sha256_before") != auth["data"].get("base", {}).get("sha256"):
        raise Refus("empreinte initiale de la cible différente de l'autorisation")
    auth_base = auth["data"].get("base", {})
    auth_counts = auth_base.get("before_counts") or auth_base.get("counts")
    if state.get("target_counts_before") != auth_counts:
        raise Refus("comptages initiaux différents de l'autorisation")


def _recover_post(
    target: Path,
    state_path: Path,
    state: dict,
    manifest: dict,
    auth: dict,
    current: dict,
) -> dict:
    expected = state.get("expected_content_digest")
    if current["content_digest"] != expected:
        _write_transition(
            state_path,
            state,
            "conflict",
            post_commit_digest=current["content_digest"],
            error="état inconnu ou écriture concurrente ; aucune restauration automatique",
        )
        return {
            "mode": "recover",
            "resultat": "conflit",
            "status": "conflict",
            "target": relpath(target),
            "diagnostic_requis": True,
        }
    post = inspect_database(
        target, manifest["data"].get("postconditions") or []
    )
    if post["content_digest"] != expected:
        _write_transition(
            state_path,
            state,
            "conflict",
            post_commit_digest=post["content_digest"],
            error="seconde inspection différente du digest attendu ; écriture concurrente ; aucune restauration automatique",
        )
        return {
            "mode": "recover",
            "resultat": "conflit",
            "status": "conflict",
            "target": relpath(target),
            "diagnostic_requis": True,
        }
    problems = list(post["problems"])
    problems.extend(_check_expected(post["counts"], _expected_counts(manifest["data"]), "reprise"))
    state["postconditions"] = problems
    if problems:
        _write_transition(state_path, state, "restoring", restore_diagnostic=problems)
        try:
            restored = _restore_after_commit(
                target,
                auth["backup_path"],
                state["backup_digest"],
                post["content_digest"],
            )
        except Exception as exc:
            _write_transition(
                state_path,
                state,
                "restore_failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            return {
                "mode": "recover",
                "resultat": "restauration_echouee",
                "status": "restore_failed",
                "target": relpath(target),
                "error": state["error"],
            }
        _write_transition(
            state_path,
            state,
            "restored",
            restore={"verdict": restored.get("verdict"), "digest": state["backup_digest"]},
        )
        return {"mode": "recover", "resultat": "restored", "status": "restored", "target": relpath(target)}
    _write_transition(state_path, state, "verified", after=post)
    return {"mode": "recover", "resultat": "verified", "status": "verified", "target": relpath(target)}


def recover(
    state_path: Path,
    target: Path | None = None,
    *,
    manifest_path: Path | None = None,
    authorization_path: Path | None = None,
    anchor_path: Path | None = None,
) -> dict:
    """Reprise liée à l'autorisation, au manifeste, aux dépendances et à la sauvegarde.

    La fenêtre d'autorisation peut être expirée : il s'agit d'achever une
    opération déjà autorisée, jamais d'en ouvrir une nouvelle. Les plans ne sont
    jamais réappliqués.
    """
    state_path = resolve(state_path)
    state = _read_state(state_path)
    target = resolve(target or state.get("target", ""))
    if resolve(state.get("target", "")) != target:
        raise Refus("cible de reprise différente de celle du journal")
    if manifest_path is None or authorization_path is None:
        raise Refus("manifeste et autorisation originaux requis pour la reprise")
    with OperatingLock(target):
        state = _read_state(state_path)
        if state.get("status") in TERMINAL_STATES:
            return {
                "mode": "recover",
                "resultat": "aucune_action",
                "status": state.get("status"),
                "target": relpath(target),
            }
        if state.get("status") not in {"in_transaction", "ready_to_commit", "committed", "restoring", "restore_failed"}:
            raise Refus(f"état de reprise inconnu : {state.get('status')}")
        manifest = load_integration_manifest(manifest_path)
        auth = load_authorization(
            authorization_path,
            manifest,
            target,
            confirm=None,
            state_path=state_path,
            anchor_path=anchor_path,
            allow_expired=True,
            require_confirmation=False,
        )
        _validate_recovery_bindings(state, manifest, auth, target)
        before = {
            "counts": state.get("target_counts_before") or {},
            "content_digest": state.get("target_digest_before"),
            "sha256": state.get("target_sha256_before"),
        }
        if not all(before.values()):
            raise Refus("journal sans état initial complet")
        verify_backup_for_run(auth, before, manifest)
        current = inspect_database(target)
        base_digest = state["target_digest_before"]
        expected_digest = state.get("expected_content_digest")
        if state["status"] in {"restoring", "restore_failed"} and current["content_digest"] == state["backup_digest"]:
            _write_transition(state_path, state, "restored")
            return {"mode": "recover", "resultat": "restored", "status": "restored", "target": relpath(target)}
        if current["content_digest"] == base_digest:
            if state["status"] in {"in_transaction", "ready_to_commit"}:
                _write_transition(
                    state_path,
                    state,
                    "aborted",
                    error="interruption avant commit ; état de base retrouvé",
                )
                return {"mode": "recover", "resultat": "aborted", "status": "aborted", "target": relpath(target)}
            _write_transition(
                state_path,
                state,
                "conflict",
                error="base à l'état initial alors que le journal atteste un commit ; diagnostic requis",
            )
            return {"mode": "recover", "resultat": "conflit", "status": "conflict", "target": relpath(target), "diagnostic_requis": True}
        if not expected_digest:
            _write_transition(
                state_path,
                state,
                "conflict",
                error="journal sans digest attendu ; diagnostic requis",
            )
            return {"mode": "recover", "resultat": "conflit", "status": "conflict", "target": relpath(target)}
        if current["content_digest"] != expected_digest:
            _write_transition(
                state_path,
                state,
                "conflict",
                post_commit_digest=current["content_digest"],
                error="état inconnu ou écriture concurrente ; aucune restauration automatique",
            )
            return {
                "mode": "recover",
                "resultat": "conflit",
                "status": "conflict",
                "target": relpath(target),
                "diagnostic_requis": True,
            }
        return _recover_post(target, state_path, state, manifest, auth, current)


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Exécuteur Atlas : simulation par défaut")
    parser.add_argument("--manifest")
    parser.add_argument("--target", default=str(MAIN_DB))
    parser.add_argument("--authorization")
    parser.add_argument("--state")
    parser.add_argument("--anchor", help="ancre publique Ed25519, réservée aux autorisations de test")
    parser.add_argument("--confirm")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.recover:
            if not args.state or not args.manifest or not args.authorization:
                raise Refus("--state, --manifest et --authorization requis avec --recover")
            result = recover(
                Path(args.state),
                Path(args.target),
                manifest_path=Path(args.manifest),
                authorization_path=Path(args.authorization),
                anchor_path=Path(args.anchor) if args.anchor else None,
            )
        elif args.apply:
            if not args.manifest:
                raise Refus("--manifest requis avec --apply")
            if not args.authorization or not args.state:
                raise Refus("--authorization et --state requis avec --apply")
            result = apply(
                Path(args.manifest),
                Path(args.target),
                authorization_path=Path(args.authorization),
                state_path=Path(args.state),
                confirm=args.confirm,
                anchor_path=Path(args.anchor) if args.anchor else None,
            )
        else:
            if not args.manifest:
                raise Refus("--manifest requis en simulation")
            result = simulate(
                Path(args.manifest),
                Path(args.target),
                authorization_path=Path(args.authorization) if args.authorization else None,
                confirm=args.confirm,
                anchor_path=Path(args.anchor) if args.anchor else None,
            )
    except Refus as exc:
        print(json.dumps({"mode": "apply" if args.apply else "simulation", "resultat": "refus", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    except Exception as exc:
        print(json.dumps({"mode": "apply" if args.apply else "simulation", "resultat": "echec", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 5
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("resultat") in {"ok", "verified", "aborted", "restaured", "restaure", "aucune_action"} else 5


if __name__ == "__main__":
    raise SystemExit(_cli())
