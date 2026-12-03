"""Sauvegarde, verification et restauration de la base SQLite.

* sauvegarde par l'API SQLite, coherente meme avec WAL ;
* ecriture dans un fichier temporaire, verification, puis renommage atomique ;
* controle d'integrite en lecture seule ;
* manifeste JSON (date, taille, sha256, empreinte canonique, tables) ;
* archive optionnelle des snapshots ;
* restauration d'une base existante **transactionnelle** : schema et contenu
  sont reecrits dans une seule transaction ``BEGIN IMMEDIATE``. Aucun fichier
  n'est remplace, aucun WAL/SHM n'est supprime : une interruption laisse la
  base d'origine intacte et une ecriture concurrente est soit refusee, soit
  capturee avant la restauration.

Aucune suppression irreversible : la rotation ne touche que les fichiers
au-dela du nombre de copies conservees, et la restauration refuse d'ecraser
une base existante sans ``force=True``.

Historique de securite (B01)
----------------------------
L'implementation precedente fermait le verrou ``BEGIN EXCLUSIVE`` avant de
continuer, puis remplacait le fichier par ``os.replace``. Une connexion qui
validait une ecriture dans cet intervalle perdait silencieusement ses donnees
(le fichier remplace etait supprime, avec son WAL). Le remplacement de fichier
n'est pas sur : SQLite ne protege pas un fichier qu'un autre processus a
ouvert, et supprimer un WAL encore reference detruit les transactions qu'il
contient. La restauration ecrit desormais **dans** la base, sous verrou
d'ecriture SQLite, ce qui exclut reellement les ecrivains et reste atomique.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tarfile
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from atlas.config import BACKUP_DIR, SNAPSHOT_DIR, get_settings
from atlas.integrity import content_digest as _content_digest
from atlas.integrity import database_digest as _database_digest
from atlas.integrity import database_schema_digest as _schema_digest
from atlas.integrity import schema_digest as _schema_digest_of
from atlas.integrity import caracteristiques_non_supportees as _non_supportees
from atlas.integrity import database_fidelity_digest as _database_fidelite_digest
from atlas.integrity import fidelity_digest as _fidelite_digest
from atlas.integrity import fidelity_digest as _fidelity_digest
from atlas.integrity import metadonnees as _metadonnees
from atlas.integrity import structure_table as _structure
from atlas.integrity import table_xinfo as _xinfo
from atlas.preuves import MANIFESTE_VERSION
from atlas.preuves import charger_manifeste as _charger_manifeste
from atlas.preuves import code_identity as _code_identity
from atlas.preuves import environnement as _environnement
from atlas.preuves import inventaire_archive as _inventaire_archive
from atlas.preuves import racine_projet as _racine_projet
from atlas.preuves import restauration_autorisee as _restauration_autorisee
from atlas.preuves import rotation as _rotation_preuves
from atlas.preuves import verifier_manifeste as _verifier_manifeste

#: Crochet utilise par les tests de concurrence : appele aux frontieres de la
#: fenetre critique (``avant_verrou``, ``apres_verrou``, ``avant_reecriture``,
#: ``avant_commit``). Aucun effet en production (``None``).
RESTORE_TEST_HOOK: Callable[[str], None] | None = None


def _hook(stage: str) -> None:
    if RESTORE_TEST_HOOK is not None:
        RESTORE_TEST_HOOK(stage)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect_readonly(path: Path) -> sqlite3.Connection:
    """Ouvre un fichier SQLite sans permettre aucune ecriture."""
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


def _table_counts(path: Path) -> dict[str, int]:
    connection = _connect_readonly(path)
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {}
        for table in tables:
            counts[table] = connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        return counts
    finally:
        connection.close()


def _verify_tar(path: Path, expected_files: int) -> dict:
    """Lit toutes les entrees pour valider gzip, tar et le nombre de fichiers."""
    with tarfile.open(path, "r:gz") as archive:
        members = [member for member in archive.getmembers() if member.isfile()]
        for member in members:
            handle = archive.extractfile(member)
            if handle is not None:
                while handle.read(65536):
                    pass
    return {
        "ok": len(members) == expected_files,
        "fichiers": len(members),
    }


def _create_snapshot_archive(
    snapshot_dir: Path,
    directory: Path,
    stem: str,
) -> dict | None:
    """Archive les snapshots dans ``<stem>_snapshots.tar.gz``.

    Retourne ``None`` si le dossier est absent ou vide. L'archive est ecrite
    sous un nom temporaire, verifiee, puis renommee.
    """
    source = Path(snapshot_dir)
    if not source.exists():
        return None
    files = [path for path in sorted(source.rglob("*")) if path.is_file()]
    if not files:
        return None
    # Une preuve ne doit pas dependre d'une cible exterieure : un lien
    # symbolique archive comme lien ne contient pas la donnee, et un lien
    # physique tar n'est pas un membre autonome. Les deux rendraient
    # l'inventaire ambigu, donc non verifiable : ils sont refuses ici plutot
    # que decouverts plus tard par la rotation (ROT-02).
    liens = [path for path in files if path.is_symlink()]
    if liens:
        raise RuntimeError(
            "preuves non autonomes : liens symboliques dans "
            f"{source} ({', '.join(path.name for path in liens[:5])})"
        )

    target = directory / f"{stem}_snapshots.tar.gz"
    temporary = target.with_name(target.name + ".tmp")
    try:
        with tarfile.open(temporary, "w:gz") as archive:
            for file in files:
                archive.add(file, arcname=str(file.relative_to(source)), recursive=False)
        integrity = _verify_tar(temporary, len(files))
        if not integrity["ok"]:
            raise RuntimeError(f"archive de snapshots invalide : {integrity}")
        # Inventaire calcule **avant** publication : une archive dont les
        # empreintes ne sont pas etablies ne doit pas etre presentee comme preuve.
        inventaire = _inventaire_archive(temporary)
        if not inventaire["ok"]:
            raise RuntimeError(f"inventaire de l'archive impossible : {inventaire['erreur']}")
        if inventaire["fichiers"] != len(files) or inventaire.get("ambigu"):
            raise RuntimeError(
                "archive de preuves non conforme a sa source "
                f"({inventaire['fichiers']} membres pour {len(files)} fichiers, "
                f"ambigu={inventaire.get('ambigu')})"
            )
        os.replace(temporary, target)
    except Exception:
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise

    return {
        "fichier": target.name,
        "taille_octets": target.stat().st_size,
        "sha256": _sha256(target),
        "fichiers": len(files),
        "octets_logiques": inventaire["octets"],
        "dossier_source": str(source),
        "inventaire": inventaire["membres"],
        "integrite": integrity,
    }


def create_backup(
    kind: str = "quotidienne",
    db_path: Path | None = None,
    backup_dir: Path | None = None,
    keep: int = 14,
    *,
    include_snapshots: bool = False,
    snapshot_dir: Path | None = None,
) -> dict:
    """Cree une sauvegarde coherente et la verifie immediatement.

    La base est d'abord ecrite dans un fichier temporaire ; elle n'est renommee
    qu'apres verification. Un echec ne laisse donc ni fichier ``.db`` partiel ni
    manifeste trompeur.
    """
    if kind not in {"quotidienne", "hebdomadaire", "mensuelle", "annuelle", "manuelle"}:
        raise ValueError("kind doit etre quotidienne, hebdomadaire, mensuelle, annuelle ou manuelle")
    source = Path(db_path or get_settings().db_path)
    if not source.exists():
        raise FileNotFoundError(f"base introuvable : {source}")
    directory = Path(backup_dir or BACKUP_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    target = directory / f"atlas_{kind}_{stamp}.db"
    counter = 1
    while target.exists():
        target = directory / f"atlas_{kind}_{stamp}_{counter}.db"
        counter += 1

    temporary = directory / f".{target.name}.tmp"
    snapshot_path: Path | None = None
    try:
        src = _connect_readonly(source)
        dst = sqlite3.connect(temporary)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        integrity = verify_backup(temporary)
        if not integrity["ok"]:
            raise RuntimeError(f"sauvegarde invalide : {integrity}")

        # Toutes les empreintes portent sur **la meme** copie temporaire, avant
        # publication : le manifeste ne peut pas decrire plusieurs etats
        # successifs d'une base active (exigence F-MAN du 26/11/2026).
        taille = temporary.stat().st_size
        sha_copie = _sha256(temporary)
        digest = _database_digest(temporary)
        schema = _schema_digest(temporary)
        fidelite = _database_fidelite_digest(temporary)
        comptages = _table_counts(temporary)
        identite = _code_identity()
        contexte = _environnement()

        # L'archive des preuves est produite avant la publication de la base :
        # l'instantane et son inventaire decrivent donc le meme instant.
        snapshots = None
        if include_snapshots:
            snapshots = _create_snapshot_archive(
                snapshot_dir or SNAPSHOT_DIR,
                directory,
                target.stem,
            )
            if snapshots:
                snapshot_path = directory / snapshots["fichier"]

        os.replace(temporary, target)

        manifest = {
            "manifeste_version": MANIFESTE_VERSION,
            "fichier": target.name,
            "type": kind,
            "cree_le": datetime.now().isoformat(timespec="seconds"),
            "cree_le_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "environnement": contexte,
            "source": str(source),
            "taille_octets": taille,
            "sha256": sha_copie,
            # Empreinte canonique : identifie le *contenu*, independamment du
            # fichier. C'est elle qui permet de prouver qu'une sauvegarde
            # represente exactement l'etat d'une base au moment de la copie.
            "digest": digest,
            "schema_digest": schema,
            "fidelite_v3": fidelite,
            "integrite": integrity,
            "tables": comptages,
            "code": identite,
            "snapshots": snapshots,
        }
        manifest_path = target.with_suffix(".json")
        temporary_manifest = manifest_path.with_name(manifest_path.name + ".tmp")
        temporary_manifest.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary_manifest, manifest_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        if snapshot_path is not None:
            snapshot_path.unlink(missing_ok=True)
        raise

    # Rotation : deleguee a ``atlas.preuves``, qui ne supprime une archive de
    # preuves que si la conservation de chaque fichier est demontree (F-3).
    # Le rapport n'entre pas dans le manifeste deja ecrit : c'est un resultat
    # d'execution, pas une propriete de l'instantane.
    manifest["rotation"] = _rotation_preuves(
        directory, kind, keep, snapshot_dir=snapshot_dir or SNAPSHOT_DIR
    )
    return manifest


def _rotate(directory: Path, kind: str, keep: int) -> dict:
    """Ancienne entree, conservee : delegue a ``atlas.preuves.rotation``.

    Le comportement change volontairement : plus aucune archive de preuves
    n'est supprimee sans preuve de conservation, et aucun echec de suppression
    ne remonte (il est consigne dans le rapport).
    """
    return _rotation_preuves(directory, kind, keep, snapshot_dir=SNAPSHOT_DIR)


def verify_backup(path: Path) -> dict:
    path = Path(path)
    connection = _connect_readonly(path)
    try:
        check = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign = connection.execute("PRAGMA foreign_key_check").fetchall()
        return {"integrity_check": check, "foreign_key_violations": len(foreign), "ok": check == "ok" and not foreign}
    finally:
        connection.close()


def list_backups(directory: Path | None = None) -> list[dict]:
    folder = Path(directory or BACKUP_DIR)
    items = []
    for manifest_path in sorted(folder.glob("atlas_*.json"), reverse=True):
        try:
            items.append(json.loads(manifest_path.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return items


# --------------------------------------------------------------------------
# restauration transactionnelle
# --------------------------------------------------------------------------
class RestoreLock:
    """Verrou de fichier exclusif : deux restaurations ne peuvent pas se croiser.

    Il ne remplace pas l'exclusion SQLite : il empeche seulement deux
    restaurations simultanees de s'entrelacer. Les ecrivains SQLite sont
    exclus par la transaction ``BEGIN IMMEDIATE`` elle-meme.
    """

    def __init__(self, destination: Path):
        self.path = Path(str(destination) + ".restore.lock")
        self._handle: int | None = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._handle = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise RuntimeError(
                f"une restauration est deja en cours ({self.path}) : operation refusee"
            ) from exc
        return self

    def __exit__(self, *_exc):
        if self._handle is not None:
            os.close(self._handle)
            self._handle = None
        self.path.unlink(missing_ok=True)
        return False


def _exclusive_transaction(destination: Path) -> sqlite3.Connection:
    """Ouvre la cible et prend le verrou d'ecriture SQLite pour toute la duree.

    ``BEGIN IMMEDIATE`` echoue immediatement si un autre ecrivain detient le
    verrou, puis **interdit tout nouveau commit** jusqu'a la fin de la
    transaction. C'est cette exclusion, et non un fichier de verrouillage, qui
    garantit qu'aucune ecriture ne peut s'intercaler entre la copie de securite
    et la restauration.
    """
    # ``uri=True`` : indispensable pour attacher la sauvegarde en lecture seule
    # (``file:...?mode=ro``) dans la transaction de restauration.
    connection = sqlite3.connect(str(destination), timeout=5, isolation_level=None, uri=True)
    _hook("avant_verrou")
    try:
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        connection.close()
        raise RuntimeError(
            f"acces concurrent en ecriture sur {destination} : restauration refusee ({exc})"
        ) from exc
    _hook("apres_verrou")
    return connection


def _rendre_copie_autonome(candidate: Path) -> dict:
    """Rend la copie lisible seule, par les seuls mecanismes documentes de SQLite.

    Le passage au journal ``DELETE`` fusionne le WAL et le retire lui-meme :
    aucun fichier annexe n'est supprime a la main. Les resultats des
    deux commandes sont **verifies** : un checkpoint occupe (``busy != 0``), un
    mode qui n'est pas devenu ``delete``, ou une annexe encore presente apres
    fermeture de la connexion provoquent un refus, sans aucune suppression.
    """
    with closing(sqlite3.connect(str(candidate))) as connexion:
        try:
            busy, journal, pages = connexion.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error as exc:
            raise RuntimeError(
                f"copie de securite non autonome : checkpoint refuse ({exc}) "
                "— restauration refusee, aucune suppression d'annexe"
            ) from exc
        if busy:
            raise RuntimeError(
                "copie de securite non autonome : checkpoint impossible "
                f"(busy={busy}) — restauration refusee, aucune suppression d'annexe"
            )
        try:
            mode = connexion.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        except sqlite3.Error as exc:
            raise RuntimeError(
                f"copie de securite non autonome : passage en journal DELETE refuse ({exc}) "
                "— restauration refusee, aucune suppression d'annexe"
            ) from exc
    if str(mode).lower() != "delete":
        raise RuntimeError(
            f"copie de securite non autonome : journal_mode={mode!r} au lieu de 'delete' "
            "— restauration refusee, aucune suppression d'annexe"
        )
    restants = [
        suffix for suffix in ("-wal", "-shm") if Path(str(candidate) + suffix).exists()
    ]
    if restants:
        raise RuntimeError(
            "copie de securite non autonome : annexes encore presentes "
            f"({', '.join(restants)}) apres fermeture — aucune suppression manuelle"
        )
    return {"checkpoint": {"busy": busy, "journal": journal, "pages": pages}, "journal_mode": mode}


def _pre_restore_copy(
    destination: Path,
    frozen_digest: str,
    frozen_schema: str,
    frozen_fidelite: str,
) -> Path:
    """Copie de securite prise **sous verrou**, donc sur un etat fige.

    La copie est lue par une connexion de lecture distincte. Le verrou
    d'ecriture etant deja tenu, aucun commit ne peut s'intercaler : la lecture
    ne peut donc voir qu'un etat fige. La copie est ensuite comparee a
    l'empreinte de cet etat ; un ecart annule la restauration.

    La copie est controlee **avant toute reecriture** de la cible (R02) :
    integrite, cles etrangeres, schema, contenu (``v2``) et fidelite (``v3``).
    Une copie qui ne reproduit pas exactement l'etat fige ne peut pas servir
    de recours : la restauration est refusee, cible inchangee.
    """
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    candidate = destination.with_name(f"{destination.name}.pre-restore-{stamp}.db")
    counter = 1
    while candidate.exists():
        candidate = destination.with_name(f"{destination.name}.pre-restore-{stamp}_{counter}.db")
        counter += 1
    source = _connect_readonly(destination)
    try:
        source.execute("BEGIN")
        digest = _content_digest(source)
        with closing(sqlite3.connect(str(candidate))) as target:
            source.backup(target)
    finally:
        source.close()
    if digest != frozen_digest:
        candidate.unlink(missing_ok=True)
        raise RuntimeError("l'etat de la base a change sous verrou : restauration annulee")
    # R01 : autonomie obtenue par SQLite seul, resultats verifies, aucune
    # suppression manuelle. En cas d'echec, la copie et ses annexes sont
    # laissees en place pour examen (aucune suppression), la cible reste intacte.
    _rendre_copie_autonome(candidate)
    # R02 : la copie doit reproduire exactement l'etat fige, sur les cinq axes.
    integrite = verify_backup(candidate)
    if not integrite["ok"]:
        candidate.unlink(missing_ok=True)
        raise RuntimeError(f"copie de securite non conforme : {integrite}")
    if _database_digest(candidate) != frozen_digest:
        candidate.unlink(missing_ok=True)
        raise RuntimeError("copie de securite non conforme (contenu) : restauration annulee")
    if _schema_digest(candidate) != frozen_schema:
        candidate.unlink(missing_ok=True)
        raise RuntimeError("copie de securite non conforme (schema) : restauration annulee")
    if _database_fidelite_digest(candidate) != frozen_fidelite:
        candidate.unlink(missing_ok=True)
        raise RuntimeError(
            "copie de securite non fidele (rowid, sqlite_sequence ou metadonnees) : "
            "restauration annulee"
        )
    # La copie de securite doit survivre a un arret brutal : synchronisee
    # sur disque avant que la reecriture ne commence.
    _fsync_fichier(candidate)
    _fsync_dossier(candidate.parent)
    return candidate


def _objects(connection: sqlite3.Connection, schema: str) -> list[sqlite3.Row]:
    return connection.execute(
        f"SELECT type, name, tbl_name, IFNULL(sql, '') AS sql FROM \"{schema}\".sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL "
        "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 "
        "WHEN 'view' THEN 2 ELSE 3 END, name"
    ).fetchall()


def _columns(connection: sqlite3.Connection, schema: str, table: str) -> list[str]:
    """Colonnes reellement stockees (les colonnes generees sont exclues)."""
    rows = _xinfo(connection, table, schema)
    return [row[1] for row in rows if row[6] == 0]


def _drop_all(connection: sqlite3.Connection) -> None:
    """Retire vues, index, triggers puis tables de ``main``."""
    order = {"view": 0, "index": 1, "trigger": 2, "table": 3}
    objects = sorted(
        (row for row in _objects(connection, "main")),
        key=lambda row: (order.get(row[0], 9), row[1]),
    )
    for row in objects:
        kind, name = row[0], row[1]
        keyword = {"view": "VIEW", "index": "INDEX", "trigger": "TRIGGER", "table": "TABLE"}[kind]
        connection.execute(f'DROP {keyword} IF EXISTS main."{name}"')


def _recreate_schema(
    connection: sqlite3.Connection, schema: str, *, avec_triggers: bool = True
) -> None:
    """Recree a l'identique les objets de ``schema`` dans ``main``.

    Les triggers sont recrees **apres** la copie des lignes (C04) : un trigger
    d'insertion ne doit pas modifier une autre table pendant la restauration.
    """
    for row in _objects(connection, schema):
        if row[0] == "trigger" and not avec_triggers:
            continue
        connection.execute(row[3])


def _recreer_triggers(connection: sqlite3.Connection, schema: str) -> int:
    recrees = 0
    for row in _objects(connection, schema):
        if row[0] == "trigger":
            connection.execute(row[3])
            recrees += 1
    return recrees


def _copy_rows(connection: sqlite3.Connection, schema: str) -> int:
    """Copie les lignes en preservant le rowid reel quand il n'est pas l'alias (C03)."""
    tables = [
        row[0]
        for row in connection.execute(
            f"SELECT name FROM \"{schema}\".sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    copied = 0
    for table in tables:
        structure = _structure(connection, table, schema)
        columns = _columns(connection, schema, table)
        if not columns:
            raise RuntimeError(f"table sans colonne exploitable : {table}")
        quoted = ", ".join(f'"{name}"' for name in columns)
        if structure["sans_rowid"] or structure["rowid_alias"]:
            sql = (
                f'INSERT INTO main."{table}" ({quoted}) '
                f'SELECT {quoted} FROM "{schema}"."{table}"'
            )
        else:
            sql = (
                f'INSERT INTO main."{table}" (rowid, {quoted}) '
                f'SELECT rowid, {quoted} FROM "{schema}"."{table}"'
            )
        cursor = connection.execute(sql)
        copied += cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    return copied


def _copy_sequence(connection: sqlite3.Connection, schema: str) -> int:
    """Restaure ``sqlite_sequence`` : un AUTOINCREMENT ne doit pas reculer (C01)."""
    source = connection.execute(
        f'SELECT COUNT(*) FROM "{schema}".sqlite_master '
        "WHERE type='table' AND name='sqlite_sequence'"
    ).fetchone()[0]
    if not source:
        return 0
    cible = connection.execute(
        "SELECT COUNT(*) FROM main.sqlite_master WHERE type='table' AND name='sqlite_sequence'"
    ).fetchone()[0]
    if not cible:
        raise RuntimeError(
            "la sauvegarde contient sqlite_sequence mais la cible n'a aucune table AUTOINCREMENT : "
            "restauration refusee"
        )
    lignes = connection.execute(
        f'SELECT name, seq FROM "{schema}".sqlite_sequence ORDER BY name'
    ).fetchall()
    connection.execute("DELETE FROM main.sqlite_sequence")
    for nom, seq in lignes:
        connection.execute(
            "INSERT INTO main.sqlite_sequence(name, seq) VALUES (?, ?)", (nom, seq)
        )
    return len(lignes)


def _copy_metadata(connection: sqlite3.Connection, schema: str) -> dict:
    """Restaure ``user_version`` et ``application_id`` (C02)."""
    meta = _metadonnees(connection, schema)
    connection.execute(f"PRAGMA main.user_version = {int(meta['user_version'])}")
    connection.execute(f"PRAGMA main.application_id = {int(meta['application_id'])}")
    return meta


def _verifier_support(connection: sqlite3.Connection, schema: str) -> None:
    """Refus explicite des caracteristiques SQLite hors perimetre supporte (C04)."""
    motifs = _non_supportees(connection, schema)
    if motifs:
        raise RuntimeError(
            "sauvegarde hors du perimetre SQLite supporte : " + " ; ".join(motifs)
        )


def _verifier_compatibilite(connection: sqlite3.Connection, schema: str) -> None:
    """Refuse avant toute modification ce qu'une base existante ne peut pas changer."""
    cible = _metadonnees(connection, "main")
    source = _metadonnees(connection, schema)
    for cle in ("page_size", "encoding", "auto_vacuum"):
        if cible[cle] != source[cle]:
            raise RuntimeError(
                f"caracteristique non modifiable sur une base existante ({cle}) : "
                f"cible={cible[cle]!r}, sauvegarde={source[cle]!r} — restauration refusee "
                "sans aucune modification"
            )


def _journal_intention(destination: Path) -> Path:
    return destination.with_name(destination.name + ".restore-journal.json")


def _fsync_fichier(path: Path) -> None:
    """Force l'ecriture sur disque.

    Windows refuse ``os.fsync`` sur un descripteur ouvert en lecture seule :
    le fichier est donc rouvert en lecture-ecriture (nous en sommes l'auteur).
    """
    derniere: OSError | None = None
    for mode in ("rb+", "rb"):
        try:
            with path.open(mode) as handle:
                os.fsync(handle.fileno())
            return
        except OSError as exc:
            derniere = exc
    raise RuntimeError(f"synchronisation disque impossible pour {path} : {derniere}")


def _fsync_dossier(path: Path) -> None:
    try:
        descripteur = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descripteur)
    except OSError:
        pass
    finally:
        os.close(descripteur)


def _ecrire_journal(destination: Path, contenu: dict) -> Path:
    """Journal d'intention durable : ecrit et synchronise **avant** la reecriture."""
    chemin = _journal_intention(destination)
    temporaire = chemin.with_name(chemin.name + ".tmp")
    temporaire.write_text(json.dumps(contenu, ensure_ascii=False, indent=2), encoding="utf-8")
    _fsync_fichier(temporaire)
    os.replace(temporaire, chemin)
    _fsync_dossier(chemin.parent)
    return chemin


def _effacer_journal(destination: Path) -> None:
    chemin = _journal_intention(destination)
    chemin.unlink(missing_ok=True)
    _fsync_dossier(chemin.parent)


def _restore_in_place(
    destination: Path,
    backup_path: Path,
    backup_digest: str,
    backup_schema: str,
    backup_fidelite: str,
    expected_target_digest: str | None,
) -> dict:
    """Reecrit schema et contenu de ``destination`` dans une transaction unique.

    Etapes, toutes sous le meme verrou d'ecriture :

    1. empreintes (contenu et **fidelite**) et schema de l'etat fige ;
    2. refus si l'etat ne correspond pas a ``expected_target_digest`` ;
    3. refus explicite si la sauvegarde sort du perimetre SQLite supporte ou
       exige une caracteristique non modifiable sur une base existante ;
    4. copie de securite synchronisee sur disque, journal d'intention durable ;
    5. reecriture complete, triggers recrees **apres** la copie (C04) ;
    6. verifications **avant commit** : cles etrangeres, contenu, fidelite
       (rowids, ``sqlite_sequence``, metadonnees) ;
    7. commit atomique ; le detachement ne peut plus annuler la restauration.

    Une exception avant commit annule tout et supprime la copie de securite.
    Une exception **apres** commit ne supprime jamais cette copie : elle est
    necessaire a la recuperation.
    """
    connection = _exclusive_transaction(destination)
    pre_restore: Path | None = None
    attache = False
    valide = False
    detach_error: str | None = None
    try:
        frozen_digest = _content_digest(connection)
        frozen_fidelite = _fidelity_digest(connection)
        frozen_schema = _schema_digest_of(connection)
        frozen_counts = {
            row[0]: connection.execute(f'SELECT COUNT(*) FROM main."{row[0]}"').fetchone()[0]
            for row in connection.execute(
                "SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if expected_target_digest and frozen_digest != expected_target_digest:
            raise RuntimeError(
                "la base cible a change depuis le controle : restauration refusee "
                f"({frozen_digest[:16]}… != {expected_target_digest[:16]}…), cible inchangee"
            )

        connection.execute(
            "ATTACH DATABASE ? AS restauration",
            (f"file:{Path(backup_path).as_posix()}?mode=ro",),
        )
        attache = True
        if _schema_digest_of(connection, "restauration") != backup_schema:
            raise RuntimeError(
                "le schema de la sauvegarde a change depuis sa verification : restauration annulee"
            )
        _verifier_support(connection, "restauration")
        _verifier_compatibilite(connection, "restauration")

        pre_restore = _pre_restore_copy(
            destination, frozen_digest, frozen_schema, frozen_fidelite
        )
        _ecrire_journal(
            destination,
            {
                "etape": "reecriture",
                "cible": str(destination),
                "sauvegarde": str(backup_path),
                "digest_sauvegarde": backup_digest,
                "fidelite_sauvegarde": backup_fidelite,
                "digest_cible_avant": frozen_digest,
                "copie_securite": str(pre_restore),
                "demarre_le": datetime.now().isoformat(timespec="seconds"),
                "pid": os.getpid(),
            },
        )

        connection.execute("PRAGMA defer_foreign_keys=ON")
        _hook("avant_reecriture")
        _drop_all(connection)
        _recreate_schema(connection, "restauration", avec_triggers=False)
        _copy_rows(connection, "restauration")
        _copy_sequence(connection, "restauration")
        _copy_metadata(connection, "restauration")
        _recreer_triggers(connection, "restauration")

        _hook("avant_commit_verifications")
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(
                f"violations de cle etrangere apres copie ({len(violations)}) : restauration annulee"
            )
        restored_digest = _content_digest(connection)
        if restored_digest != backup_digest:
            raise RuntimeError(
                "le contenu restaure ne correspond pas a la sauvegarde : restauration annulee "
                f"({restored_digest[:16]}… != {backup_digest[:16]}…)"
            )
        restored_fidelite = _fidelity_digest(connection)
        if restored_fidelite != backup_fidelite:
            raise RuntimeError(
                "la restauration a perdu des informations de fidelite (rowid, sqlite_sequence "
                f"ou metadonnees) : restauration annulee ({restored_fidelite[:16]}… != "
                f"{backup_fidelite[:16]}…)"
            )
        restored_schema = _schema_digest_of(connection)
        restored_counts = {
            row[0]: connection.execute(f'SELECT COUNT(*) FROM main."{row[0]}"').fetchone()[0]
            for row in connection.execute(
                "SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        _hook("avant_commit")
        connection.execute("COMMIT")
        valide = True
    except Exception:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        if attache:
            try:
                connection.execute("DETACH DATABASE restauration")
            except sqlite3.Error:
                pass
        connection.close()
        # Rollback : le nettoyage ne doit pas masquer l'erreur d'origine.
        try:
            if pre_restore is not None and pre_restore.exists():
                pre_restore.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            _effacer_journal(destination)
        except OSError:
            pass
        raise

    # --- apres COMMIT : la restauration est acquise, plus aucun retour arriere ---
    if attache:
        try:
            connection.execute("DETACH DATABASE restauration")
            attache = False
        except sqlite3.Error as exc:
            detach_error = str(exc)
    verification = "complete"
    digest_apres_commit: str | None = None
    try:
        digest_apres_commit = _content_digest(connection)
    except sqlite3.Error as exc:
        verification = "incomplete"
        detach_error = detach_error or str(exc)
    connection.close()

    ecriture_posterieure = digest_apres_commit is not None and digest_apres_commit != backup_digest
    # R03 : ni la copie de securite ni le journal ne sont effaces ici. La
    # restauration est acquise des le commit ; les dernieres verifications
    # (integrite, empreintes, comptages) ont lieu dans `restore_backup`, dans un
    # autre appel et sur une autre connexion. Supprimer les preuves avant ce
    # dernier controle reviendrait a perdre le recours en cas d'echec.
    return {
        "frozen_digest": frozen_digest,
        "frozen_schema": frozen_schema,
        "frozen_counts": frozen_counts,
        "frozen_fidelite": frozen_fidelite,
        "pre_restore": pre_restore,
        "digest_au_commit": restored_digest,
        "fidelite_au_commit": restored_fidelite,
        "schema_au_commit": restored_schema,
        "counts_au_commit": restored_counts,
        "digest_apres_commit": digest_apres_commit,
        "ecriture_posterieure": ecriture_posterieure,
        "verification_apres_commit": verification,
        "detach_error": detach_error,
        "commit_effectue": valide,
    }


def _restore_new_database(
    destination: Path,
    backup_path: Path,
    backup_digest: str,
    backup_fidelite: str,
) -> dict:
    """Cree une base absente, sans jamais ecraser une cible apparue entre-temps (C06).

    La creation finale utilise ``os.link`` : atomique et impossible si la cible
    existe deja. Une autre connexion qui creerait le fichier entre le controle
    et la creation provoque un refus, pas un ecrasement.
    """
    if destination.exists():
        raise FileExistsError(
            f"{destination} existe deja : restauration refusee (aucune donnee ecrasee)"
        )
    temporary = destination.with_name(f".{destination.name}.restore-{os.getpid()}.tmp")
    _ecrire_journal(
        destination,
        {
            "etape": "creation",
            "cible": str(destination),
            "sauvegarde": str(backup_path),
            "digest_sauvegarde": backup_digest,
            "fidelite_sauvegarde": backup_fidelite,
            "demarre_le": datetime.now().isoformat(timespec="seconds"),
            "pid": os.getpid(),
        },
    )
    publie = False
    nettoyage_erreur: str | None = None
    try:
        temporary.unlink(missing_ok=True)
        with closing(_connect_readonly(backup_path)) as source, closing(
            sqlite3.connect(str(temporary))
        ) as target:
            source.backup(target)
        if _database_digest(temporary) != backup_digest:
            raise RuntimeError("copie temporaire non conforme : restauration annulee")
        if _database_fidelite_digest(temporary) != backup_fidelite:
            raise RuntimeError(
                "copie temporaire non fidele (rowid, sqlite_sequence ou metadonnees) : "
                "restauration annulee"
            )
        if not verify_backup(temporary)["ok"]:
            raise RuntimeError("copie temporaire corrompue : restauration annulee")
        # Tout ce qui peut echouer est calcule **avant** la publication : apres
        # `os.link`, il ne reste que des operations qui ne levent pas.
        schema_au_commit = _schema_digest(backup_path)
        counts_au_commit = _table_counts(temporary)
        _fsync_fichier(temporary)
        try:
            os.link(temporary, destination)
        except FileExistsError as exc:
            raise FileExistsError(
                f"{destination} a ete cree pendant la restauration : aucune donnee ecrasee"
            ) from exc
        except OSError as exc:
            if destination.exists():
                raise FileExistsError(
                    f"{destination} a ete cree pendant la restauration : aucune donnee ecrasee"
                ) from exc
            # Pas de repli `os.replace` : il pourrait ecraser une cible creee
            # dans l'intervalle. La publication atomique est exigee (C06).
            raise RuntimeError(
                "publication atomique impossible (os.link refuse, aucun repli par "
                f"remplacement) : restauration refusee, aucune donnee ecrasee ({exc})"
            ) from exc
        publie = True
    except Exception:
        temporary.unlink(missing_ok=True)
        if not publie:
            try:
                _effacer_journal(destination)
            except OSError:
                pass
        raise
    # --- apres publication : plus aucune exception ne doit remonter ---
    try:
        temporary.unlink(missing_ok=True)
    except OSError as exc:
        nettoyage_erreur = f"copie temporaire: {type(exc).__name__}: {exc}"
    _fsync_dossier(destination.parent)
    return {
        "commit_effectue": True,
        "digest_au_commit": backup_digest,
        "fidelite_au_commit": backup_fidelite,
        "schema_au_commit": schema_au_commit,
        "counts_au_commit": counts_au_commit,
        "nettoyage_erreur": nettoyage_erreur,
        "ecriture_posterieure": False,
        "verification_apres_commit": "complete",
        "detach_error": None,
        "pre_restore": None,
        "frozen_digest": None,
        "frozen_schema": None,
        "frozen_counts": {},
        "frozen_fidelite": None,
        "digest_apres_commit": backup_digest,
    }


def restore_backup(
    backup_path: Path,
    target_path: Path | None = None,
    force: bool = False,
    verify_only: bool = False,
    *,
    expected_digest: str | None = None,
    expected_target_digest: str | None = None,
    keep_pre_restore: bool = True,
    manifeste: dict | None = None,
    exiger_conformite_complete: bool = False,
) -> dict:
    """Restaure (ou simule) une sauvegarde, de facon atomique et verifiee.

    La cible est lue et ecrite sous ``BEGIN IMMEDIATE`` ; la sauvegarde est lue
    dans une transaction de lecture ouverte pour toute la duree de l'operation,
    puis attachee dans la transaction d'ecriture. Les empreintes de la cible et
    de la sauvegarde portent donc sur des etats figes.

    1. sauvegarde verifiee (integrite, cles etrangeres, empreinte canonique) ;
    2. **perimetre SQLite** verifie : une caracteristique non supportee est
       refusee avant toute modification ;
    3. verrou de fichier exclusif (une seule restauration a la fois) ;
    4. verrou d'ecriture SQLite sur la cible (exclusion reelle des ecrivains) ;
    5. empreinte de la cible **sous verrou** et refus si elle a change ;
    6. copie de securite synchronisee et journal d'intention durable ;
    7. reecriture du schema et du contenu, triggers recrees apres la copie ;
    8. verifications avant commit (FK, contenu, **fidelite** : rowids,
       ``sqlite_sequence``, metadonnees), puis commit atomique ;
    9. controle apres commit, avec distinction explicite entre « restauration
       validee », « restauration validee suivie d'une ecriture legitime » et
       « verification apres commit incomplete ».

    ``expected_digest`` designe l'empreinte attendue de la **sauvegarde**.
    ``expected_target_digest`` designe celle de la **cible** juste avant
    restauration : toute ecriture intervenue entre le controle et le verrou est
    alors detectee.
    """
    backup_path = Path(backup_path)
    if not backup_path.exists():
        raise FileNotFoundError(backup_path)
    # Un fichier illisible leve sqlite3.DatabaseError (contrat historique
    # conserve : les appelants testent cette exception).
    integrity = verify_backup(backup_path)
    if not integrity["ok"]:
        raise RuntimeError(f"sauvegarde corrompue : {integrity}")

    # MAN-04 : une restauration qui exige une conformite complete ne peut pas
    # se satisfaire d'un ``ok`` issu d'une conformite partielle. Le manifeste
    # est verifie avant toute lecture ou ecriture de la cible.
    if exiger_conformite_complete:
        document = manifeste
        if document is None:
            candidat = backup_path.with_suffix(".json")
            charge = _charger_manifeste(candidat)
            if charge["etat"] != "valide":
                raise RuntimeError(
                    f"restauration refusee : manifeste {charge['etat']} ({candidat.name}) "
                    "— une conformite complete est exigee"
                )
            document = charge["contenu"]
        verdict = _verifier_manifeste(document, backup_path, racine_code=_racine_projet())
        if not _restauration_autorisee(verdict):
            manquants = ", ".join(verdict.get("non_demontrables", [])) or "aucun"
            raise RuntimeError(
                "restauration refusee : conformite "
                f"{verdict.get('conformite')} (non demontrables : {manquants}) — "
                "une conformite complete est exigee"
            )

    # Lecture de la sauvegarde dans une transaction unique : nombre de lignes,
    # empreinte, schema et fidelite decrivent le meme etat.
    source = _connect_readonly(backup_path)
    try:
        source.execute("BEGIN")
        backup_counts = {
            row[0]: source.execute(f'SELECT COUNT(*) FROM "{row[0]}"').fetchone()[0]
            for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        }
        backup_digest = _content_digest(source)
        backup_schema = _schema_digest_of(source)
        backup_fidelite = _fidelite_digest(source)
        motifs_refus = _non_supportees(source)
    finally:
        source.close()
    if motifs_refus:
        raise RuntimeError(
            "sauvegarde hors du perimetre SQLite supporte : " + " ; ".join(motifs_refus)
        )
    if expected_digest and backup_digest != expected_digest:
        raise RuntimeError(
            "la sauvegarde ne correspond pas a l'empreinte attendue "
            f"({backup_digest[:16]}… != {expected_digest[:16]}…)"
        )
    if verify_only:
        return {
            "mode": "verification",
            "integrite": integrity,
            "tables": backup_counts,
            "digest": backup_digest,
            "schema_digest": backup_schema,
            "fidelite_digest": backup_fidelite,
            "perimetre": "supporte",
        }

    destination = Path(target_path or get_settings().db_path)
    if destination.exists() and not force:
        raise FileExistsError(
            f"{destination} existe deja : restauration refusee sans force=True (aucune donnee ecrasee)."
        )
    destination.parent.mkdir(parents=True, exist_ok=True)

    with RestoreLock(destination):
        if destination.exists():
            _hook("avant_restauration")
            detail = _restore_in_place(
                destination,
                backup_path,
                backup_digest,
                backup_schema,
                backup_fidelite,
                expected_target_digest,
            )
        else:
            detail = _restore_new_database(
                destination, backup_path, backup_digest, backup_fidelite
            )

        # Controle apres commit : peut observer une ecriture legitime posterieure.
        # R03 : une exception ici ne doit jamais faire croire a une annulation —
        # la transaction est deja validee — ni detruire les preuves de recours.
        erreur_verification: str | None = None
        try:
            restored = verify_backup(destination)
            digest_observe = _database_digest(destination)
            fidelite_observee = _database_fidelite_digest(destination)
            counts_observes = _table_counts(destination)
        except Exception as exc:  # base verrouillee, fichier illisible, I/O
            restored = {
                "integrity_check": None,
                "foreign_key_violations": None,
                "ok": False,
            }
            digest_observe = None
            fidelite_observee = None
            counts_observes = {}
            erreur_verification = f"{type(exc).__name__}: {exc}"
            if detail["verification_apres_commit"] == "complete":
                detail["verification_apres_commit"] = "incomplete"
                detail["detach_error"] = detail["detach_error"] or erreur_verification

        # Reference : l'etat **au moment du commit**, verifie sous verrou.
        digest_au_commit = detail["digest_au_commit"]
        schema_identique = detail["schema_au_commit"] == backup_schema
        fidelite_identique = detail["fidelite_au_commit"] == backup_fidelite
        tables_au_commit = detail["counts_au_commit"]
        mismatches = {
            table: {"sauvegarde": count, "restaure": tables_au_commit.get(table)}
            for table, count in backup_counts.items()
            if tables_au_commit.get(table) != count
        }
        ecriture_posterieure = detail["ecriture_posterieure"] or (
            digest_observe != digest_au_commit or fidelite_observee != backup_fidelite
        )
        correspondance = (
            digest_au_commit == backup_digest
            and restored["ok"]
            and schema_identique
            and fidelite_identique
            and not mismatches
        )
        if detail["verification_apres_commit"] != "complete":
            verdict = "verification_incomplete"
        elif correspondance and ecriture_posterieure:
            verdict = "restauration_validee_avec_ecriture_posterieure"
        elif correspondance:
            verdict = "restauration_validee"
        else:
            verdict = "echec_de_verification"

        # R03 : journal et copie de securite ne sont effaces qu'apres un dernier
        # controle **reussi**. Un verdict `verification_incomplete` ou
        # `echec_de_verification` les conserve : ce sont les preuves de recours.
        restauration_prouvee = verdict in (
            "restauration_validee",
            "restauration_validee_avec_ecriture_posterieure",
        )
        # Le nettoyage est un confort, pas une preuve : une erreur de suppression
        # ne doit jamais transformer une restauration reussie en exception.
        nettoyage_erreur: str | None = detail.get("nettoyage_erreur")
        if restauration_prouvee:
            try:
                _effacer_journal(destination)
            except OSError as exc:
                nettoyage_erreur = f"journal: {type(exc).__name__}: {exc}"
            if not keep_pre_restore and detail["pre_restore"]:
                try:
                    Path(detail["pre_restore"]).unlink(missing_ok=True)
                    detail["pre_restore"] = None
                except OSError as exc:
                    message = f"copie: {type(exc).__name__}: {exc}"
                    nettoyage_erreur = (
                        f"{nettoyage_erreur} | {message}" if nettoyage_erreur else message
                    )
        return {
            "mode": "restauration",
            "mode_restauration": "transactionnel"
            if detail["frozen_digest"] is not None
            else "creation",
            "destination": str(destination),
            "integrite": restored,
            "tables_sauvegarde": len(backup_counts),
            "digest_sauvegarde": backup_digest,
            "digest_restaure": digest_observe,
            "digest_valide_au_commit": digest_au_commit,
            "digest_avant": detail["frozen_digest"],
            "fidelite_sauvegarde": backup_fidelite,
            "fidelite_validee_au_commit": detail["fidelite_au_commit"],
            "schema_identique": schema_identique,
            "fidelite_identique": fidelite_identique,
            "correspondance": correspondance,
            "ecarts": mismatches,
            "ecriture_posterieure": ecriture_posterieure,
            "verification_apres_commit": detail["verification_apres_commit"],
            "erreur_verification": erreur_verification,
            "nettoyage_erreur": nettoyage_erreur,
            "commit_effectue": detail["commit_effectue"],
            "detach_erreur": detail["detach_error"],
            "verdict": verdict,
            "sauvegarde_pre_restauration": str(detail["pre_restore"])
            if detail["pre_restore"]
            else None,
            "atomique": True,
            "wal_supprime": False,
        }


def restore_to_temp_and_verify(backup_path: Path) -> dict:
    """Test de restauration non destructif (procedure obligatoire)."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "restore_test.db"
        result = restore_backup(backup_path, target_path=target, force=True)
        result["temporaire"] = True
        return result
