"""Finalisation post-commit et publication atomique (réserves de finalisation).

F01 — une erreur de nettoyage après commit (journal, copie temporaire) ne doit
jamais remonter à l'appelant : la restauration est faite, elle reste annoncée
comme telle, et l'erreur est consignée (`nettoyage_erreur`).

F02 — la création d'une cible absente n'utilise plus `os.replace` : si la
publication atomique par `os.link` est impossible, la restauration est refusée
sans écraser quoi que ce soit ; tout ce qui peut échouer est calculé avant la
publication, et aucun échec ne survient après elle.
"""

from __future__ import annotations

import errno
import sqlite3
from pathlib import Path

import pytest

import atlas.backup as backup_module
from atlas.backup import restore_backup
from atlas.integrity import database_digest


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


def _deux_bases(tmp_path: Path) -> tuple[Path, Path]:
    source, cible = tmp_path / "s.db", tmp_path / "c.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('neuf')",))
    _base(cible, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('ancien')",))
    return source, cible


# ---------------------------------------------------------------------------
# F01 — le nettoyage ne masque pas une restauration effectuée
# ---------------------------------------------------------------------------


def test_f01_erreur_effacement_journal_ne_masque_pas_le_succes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, cible = _deux_bases(tmp_path)

    def refus(_destination):
        raise PermissionError(errno.EACCES, "suppression refusee (simulation)")

    monkeypatch.setattr(backup_module, "_effacer_journal", refus)
    resultat = restore_backup(source, target_path=cible, force=True)

    assert resultat["verdict"] == "restauration_validee"
    assert resultat["commit_effectue"] is True
    assert resultat["correspondance"] is True
    assert "journal" in (resultat["nettoyage_erreur"] or "")
    assert _valeur(cible, "SELECT v FROM t") == ("neuf",)
    # Le journal non supprimé reste la preuve de l'intention et de l'état.
    assert (tmp_path / f"{cible.name}.restore-journal.json").exists()


def test_f01_erreur_suppression_copie_conservee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, cible = _deux_bases(tmp_path)
    vraie = Path.unlink

    def unlink_selectif(self, *args, **kwargs):
        if ".pre-restore-" in self.name:
            raise PermissionError(errno.EACCES, "copie verrouillee (simulation)")
        return vraie(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_selectif)
    resultat = restore_backup(
        source, target_path=cible, force=True, keep_pre_restore=False
    )

    assert resultat["verdict"] == "restauration_validee"
    assert "copie" in (resultat["nettoyage_erreur"] or "")
    assert resultat["sauvegarde_pre_restauration"] is not None
    assert Path(resultat["sauvegarde_pre_restauration"]).exists()
    assert _valeur(cible, "SELECT v FROM t") == ("neuf",)


# ---------------------------------------------------------------------------
# F02 — publication atomique de la création
# ---------------------------------------------------------------------------


def test_f02_creation_refusee_si_link_impossible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "s.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('x')",))
    cible = tmp_path / "nouvelle.db"

    def link_refuse(*_args, **_kwargs):
        raise OSError(errno.EPERM, "liens physiques non supportes (simulation)")

    monkeypatch.setattr(backup_module.os, "link", link_refuse)
    with pytest.raises(RuntimeError, match="publication atomique impossible"):
        restore_backup(source, target_path=cible, force=False)

    assert not cible.exists(), "aucune cible ne doit apparaitre apres un refus"
    assert not (tmp_path / f"{cible.name}.restore-journal.json").exists()
    assert not list(tmp_path.glob(f".{cible.name}.restore-*.tmp"))


def test_f02_creation_echec_avant_publication_ne_laisse_rien(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "s.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('x')",))
    cible = tmp_path / "nouvelle.db"

    def comptage_defaillant(_chemin):
        raise RuntimeError("comptage impossible (simulation)")

    monkeypatch.setattr(backup_module, "_table_counts", comptage_defaillant)
    with pytest.raises(RuntimeError, match="comptage impossible"):
        restore_backup(source, target_path=cible, force=False)

    assert not cible.exists()
    assert not (tmp_path / f"{cible.name}.restore-journal.json").exists()


def test_f02_creation_succes_ne_leve_pas_apres_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "s.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('x')",))
    cible = tmp_path / "nouvelle.db"

    def refus(_destination):
        raise PermissionError(errno.EACCES, "suppression refusee (simulation)")

    monkeypatch.setattr(backup_module, "_effacer_journal", refus)
    resultat = restore_backup(source, target_path=cible, force=False)

    assert resultat["verdict"] == "restauration_validee"
    assert resultat["mode_restauration"] == "creation"
    assert cible.exists()
    assert _valeur(cible, "SELECT v FROM t") == ("x",)
    assert "journal" in (resultat["nettoyage_erreur"] or "")


def test_f02_creation_ne_remplace_jamais_une_cible_apparue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La cible créée entre le contrôle et la publication n'est pas écrasée."""
    source = tmp_path / "s.db"
    _base(source, "CREATE TABLE t(v TEXT);", ("INSERT INTO t VALUES ('x')",))
    cible = tmp_path / "nouvelle.db"
    vrai_link = backup_module.os.link

    def link_avec_concurrence(existant, nouveau, *args, **kwargs):
        Path(nouveau).write_bytes(b"cree par un autre processus")
        return vrai_link(existant, nouveau, *args, **kwargs)

    monkeypatch.setattr(backup_module.os, "link", link_avec_concurrence)
    with pytest.raises(FileExistsError):
        restore_backup(source, target_path=cible, force=False)

    assert cible.read_bytes() == b"cree par un autre processus"
    assert not (tmp_path / f"{cible.name}.restore-journal.json").exists()


def test_f02_creation_reste_fidele_et_verifiee(tmp_path: Path) -> None:
    """Le chemin nominal conserve les contrôles et n'utilise pas os.replace."""
    source = tmp_path / "s.db"
    _base(
        source,
        "CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT);",
        ("INSERT INTO t(id, v) VALUES (1, 'x')", "UPDATE sqlite_sequence SET seq=7"),
    )
    cible = tmp_path / "nouvelle.db"
    resultat = restore_backup(source, target_path=cible, force=False)

    assert resultat["verdict"] == "restauration_validee"
    assert database_digest(cible) == resultat["digest_sauvegarde"]
    assert _valeur(cible, "SELECT seq FROM sqlite_sequence WHERE name='t'")[0] == 7
    assert not list(tmp_path.glob(f".{cible.name}.restore-*.tmp"))
