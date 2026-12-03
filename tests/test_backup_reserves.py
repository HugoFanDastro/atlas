"""Sauvegarde, contrôle et finalisation : copie de sécurité et publication.

R01 — la copie pré-restauration est rendue autonome par les seuls mécanismes
documentés de SQLite (checkpoint puis journal ``DELETE``), avec vérification
des résultats et **sans suppression manuelle** de ``-wal``/``-shm``.

R02 — cette copie est contrôlée sur cinq axes (intégrité, clés étrangères,
schéma, contenu ``v2``, fidélité ``v3``) **avant** toute réécriture de la cible.

R03 — le journal d'intention et la copie ne sont effacés qu'après le dernier
contrôle ; une vérification incomplète après commit les conserve et ne peut pas
être présentée comme une annulation.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import atlas.backup as backup_module
from atlas.backup import restore_backup
from atlas.integrity import database_digest, database_fidelity_digest


def _base(path: Path, schema: str, statements: tuple[str, ...] = ()) -> None:
    connection = sqlite3.connect(str(path))
    try:
        connection.executescript(schema)
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    finally:
        connection.close()


def _valeur(path: Path, sql: str):
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return connection.execute(sql).fetchone()
    finally:
        connection.close()


def _annexes(path: Path) -> list[str]:
    return [
        suffix
        for suffix in ("-wal", "-shm")
        if Path(str(path) + suffix).exists()
    ]


# ---------------------------------------------------------------------------
# R01 — autonomie de la copie, sans suppression manuelle
# ---------------------------------------------------------------------------


def test_r01_copie_autonome_et_aucune_annexe_residuelle(tmp_path: Path) -> None:
    """Une cible en WAL produit une copie autonome, sans annexe ni `unlink`."""
    source, cible = tmp_path / "s.db", tmp_path / "c.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('x')",))
    _base(cible, "CREATE TABLE t(v TEXT);")
    connection = sqlite3.connect(str(cible))
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("INSERT INTO t VALUES ('avant')")
        connection.commit()
    finally:
        connection.close()

    resultat = restore_backup(source, target_path=cible, force=True)
    copie = Path(resultat["sauvegarde_pre_restauration"])

    assert copie.exists()
    assert _annexes(copie) == [], "la copie doit être autonome, sans -wal/-shm"
    assert _valeur(copie, "PRAGMA journal_mode")[0].lower() == "delete"
    assert _valeur(copie, "PRAGMA integrity_check")[0] == "ok"
    # La copie reste lisible seule : aucune annexe n'est nécessaire.
    assert _valeur(copie, "SELECT v FROM t") == ("avant",)


def test_r01_refus_si_la_copie_ne_peut_pas_devenir_autonome(tmp_path: Path) -> None:
    """Une copie verrouillée est refusée ; aucun fichier n'est supprimé."""
    origine, copie = tmp_path / "o.db", tmp_path / "copie.db"
    _base(origine, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('x')",))
    connection = sqlite3.connect(str(origine))
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.commit()
    finally:
        connection.close()

    lecteur = sqlite3.connect(f"file:{origine.as_posix()}?mode=ro", uri=True)
    destination = sqlite3.connect(str(copie))
    try:
        lecteur.backup(destination)
    finally:
        destination.close()

    # Une connexion maintient les annexes : le passage en journal DELETE échoue.
    verrou = sqlite3.connect(str(copie), isolation_level=None)
    try:
        verrou.execute("BEGIN")
        verrou.execute("SELECT COUNT(*) FROM t").fetchone()
        with pytest.raises(RuntimeError, match="non autonome"):
            backup_module._rendre_copie_autonome(copie)
        assert _annexes(copie) != [], "aucune annexe ne doit être supprimée à la main"
    finally:
        verrou.execute("COMMIT")
        verrou.close()
        lecteur.close()

    # Une fois les connexions fermées, la même copie devient autonome.
    resultat = backup_module._rendre_copie_autonome(copie)
    assert str(resultat["journal_mode"]).lower() == "delete"
    assert _annexes(copie) == []


# ---------------------------------------------------------------------------
# R02 — fidélité de la copie de sécurité
# ---------------------------------------------------------------------------


def test_r02_copie_pre_restauration_fidele_sur_cinq_axes(tmp_path: Path) -> None:
    """Rowid, sqlite_sequence, métadonnées, schéma et contenu sont conservés."""
    source, cible = tmp_path / "s.db", tmp_path / "c.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('neuf')",))
    schema = """
        CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT);
        CREATE TABLE u(v TEXT);
        CREATE TABLE p(id INTEGER PRIMARY KEY, t_id INTEGER REFERENCES t(id));
        CREATE TRIGGER tr AFTER INSERT ON t BEGIN
            INSERT INTO p(t_id) VALUES (new.id);
        END;
    """
    _base(cible, schema)
    connection = sqlite3.connect(str(cible))
    try:
        connection.execute("INSERT INTO t(id, v) VALUES (1, 'ancien')")
        connection.execute("UPDATE sqlite_sequence SET seq=100")
        connection.execute("INSERT INTO u(rowid, v) VALUES (99, 'ligne')")
        connection.execute("PRAGMA user_version=42")
        connection.execute("PRAGMA application_id=1234")
        connection.commit()
    finally:
        connection.close()

    avant = database_fidelity_digest(cible)
    resultat = restore_backup(source, target_path=cible, force=True)
    copie = Path(resultat["sauvegarde_pre_restauration"])

    assert database_fidelity_digest(copie) == avant
    assert _valeur(copie, "SELECT seq FROM sqlite_sequence WHERE name='t'")[0] == 100
    assert _valeur(copie, "SELECT rowid FROM u")[0] == 99
    assert _valeur(copie, "PRAGMA user_version")[0] == 42
    assert _valeur(copie, "PRAGMA application_id")[0] == 1234
    assert _valeur(copie, "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'")[0] == 1
    assert _valeur(copie, "PRAGMA integrity_check")[0] == "ok"
    assert _annexes(copie) == []


def test_r02_fidelite_de_la_copie_controlee_avant_reecriture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une copie non fidèle annule la restauration, cible intacte."""
    source, cible = tmp_path / "s.db", tmp_path / "c.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('neuf')",))
    _base(cible, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('ancien')",))
    avant = database_digest(cible)
    vraie = backup_module._database_fidelite_digest

    def fidelite_faussee(chemin):
        if ".pre-restore-" in Path(chemin).name:
            return "0" * 64
        return vraie(chemin)

    monkeypatch.setattr(backup_module, "_database_fidelite_digest", fidelite_faussee)
    with pytest.raises(RuntimeError, match="non fidele"):
        restore_backup(source, target_path=cible, force=True)

    assert database_digest(cible) == avant
    assert not list(tmp_path.glob(f"{cible.name}.pre-restore-*"))
    assert not (tmp_path / f"{cible.name}.restore-journal.json").exists()


def test_r02_integrite_de_la_copie_controlee_avant_reecriture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une copie non intègre annule la restauration, cible intacte."""
    source, cible = tmp_path / "s.db", tmp_path / "c.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('neuf')",))
    _base(cible, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('ancien')",))
    avant = database_digest(cible)
    vraie = backup_module.verify_backup

    def verification_faussee(chemin):
        if ".pre-restore-" in Path(chemin).name:
            return {"integrity_check": "malformed", "foreign_key_violations": 1, "ok": False}
        return vraie(chemin)

    monkeypatch.setattr(backup_module, "verify_backup", verification_faussee)
    with pytest.raises(RuntimeError, match="non conforme"):
        restore_backup(source, target_path=cible, force=True)

    assert database_digest(cible) == avant
    assert not list(tmp_path.glob(f"{cible.name}.pre-restore-*"))


# ---------------------------------------------------------------------------
# R03 — finalisation des preuves
# ---------------------------------------------------------------------------


def test_r03_verification_incomplete_apres_commit_conserve_les_preuves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un échec du contrôle final ne supprime ni journal ni copie."""
    source, cible = tmp_path / "s.db", tmp_path / "c.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('neuf')",))
    _base(cible, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('ancien')",))

    def comptage_defaillant(_chemin):
        raise RuntimeError("lecture finale impossible (simulation)")

    monkeypatch.setattr(backup_module, "_table_counts", comptage_defaillant)
    resultat = restore_backup(source, target_path=cible, force=True)

    assert resultat["verdict"] == "verification_incomplete"
    assert resultat["commit_effectue"] is True
    assert resultat["erreur_verification"]
    assert resultat["verification_apres_commit"] == "incomplete"
    assert (tmp_path / f"{cible.name}.restore-journal.json").exists(), (
        "le journal d'intention est la preuve de l'état au commit"
    )
    assert list(tmp_path.glob(f"{cible.name}.pre-restore-*.db")), (
        "la copie de sécurité reste disponible"
    )
    assert _valeur(cible, "SELECT v FROM t") == ("neuf",)


def test_r03_succes_efface_journal_et_copie_non_conservee(tmp_path: Path) -> None:
    """Après un contrôle final réussi, seules les copies non conservées partent."""
    source, cible = tmp_path / "s.db", tmp_path / "c.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('neuf')",))
    _base(cible, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('ancien')",))

    resultat = restore_backup(
        source, target_path=cible, force=True, keep_pre_restore=False
    )

    assert resultat["verdict"] == "restauration_validee"
    assert resultat["sauvegarde_pre_restauration"] is None
    assert not (tmp_path / f"{cible.name}.restore-journal.json").exists()
    assert not list(tmp_path.glob(f"{cible.name}.pre-restore-*.db"))
