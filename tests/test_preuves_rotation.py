"""Conservation des preuves a la rotation (lot F-ROT du 26/11/2026).

Une rotation technique ne doit jamais detruire la seule copie d'une preuve
historique. Ces tests couvrent les neuf situations exigees par la mission du
26/11, avec des manifestes **v2 valides** : depuis le durcissement ROT-04/05,
un manifeste partiel ou historique ne peut plus autoriser une suppression, et
les fixtures doivent donc decrire exactement l'archive associee.

Les anomalies residuelles (ROT-01 a ROT-05) sont reproduites dans
``tests/test_rotation_reserves.py``.
"""

import hashlib
import io
import json
import tarfile
from pathlib import Path

from atlas import preuves


def _db(dossier: Path, horodatage: str) -> Path:
    chemin = dossier / f"atlas_manuelle_{horodatage}.db"
    chemin.write_bytes(b"SQLite format 3\x00" + horodatage.encode("utf-8"))
    return chemin


def _description_archive(archive: Path, contenu: dict | None = None) -> dict:
    inventaire = preuves.inventaire_archive(archive)
    return {
        "fichier": archive.name,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "fichiers": inventaire["fichiers"],
        "inventaire": contenu["membres"] if contenu else inventaire["membres"],
    }


def _manifeste(db_path: Path, *, archive: Path | None = None, **extra) -> Path:
    """Manifeste v2 valide, coherent avec la base et, si fournie, l'archive."""
    contenu = {
        "manifeste_version": 2,
        "fichier": db_path.name,
        "type": "manuelle",
        "cree_le": "2026-01-01T00:00:00",
        "cree_le_utc": "2026-01-01T00:00:00+00:00",
        "environnement": {"python": "3.11", "hote": "test"},
        "source": "test",
        "taille_octets": db_path.stat().st_size,
        "sha256": hashlib.sha256(db_path.read_bytes()).hexdigest(),
        "digest": "0" * 64,
        "schema_digest": "0" * 64,
        "fidelite_v3": "0" * 64,
        "integrite": {"integrity_check": "ok", "foreign_key_violations": 0, "ok": True},
        "tables": {"missions": 1},
        "code": {"sha256": "0" * 64},
        "snapshots": _description_archive(archive) if archive is not None else None,
    }
    contenu.update(extra)
    chemin = db_path.with_suffix(".json")
    chemin.write_text(json.dumps(contenu), encoding="utf-8")
    return chemin


def _archive(db_path: Path, membres: dict[str, bytes]) -> Path:
    cible = db_path.with_name(f"{db_path.stem}_snapshots.tar.gz")
    with tarfile.open(cible, "w:gz") as bundle:
        for nom, contenu in membres.items():
            info = tarfile.TarInfo(nom)
            info.size = len(contenu)
            bundle.addfile(info, io.BytesIO(contenu))
    return cible


def _rapport() -> dict:
    return {"supprimes": [], "a_supprimer": [], "anomalies": [], "erreurs": []}


def test_archive_integralement_couverte_est_supprimee_avec_son_entree(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    vivant = tmp_path / "snapshots"
    vivant.mkdir()
    (vivant / "a.json").write_text('{"a": 1}', encoding="utf-8")

    ancienne = _db(dossier, "20260101T000000")
    archive = _archive(ancienne, {"a.json": b'{"a": 1}'})
    _manifeste(ancienne, archive=archive)
    _db(dossier, "20260102T000000")
    recente = _db(dossier, "20260103T000000")
    annexe = dossier / f"{ancienne.stem}.db-shm"
    annexe.write_bytes(b"shm")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=vivant, simulation=False
    )

    assert not archive.exists()
    assert not ancienne.exists()
    assert not ancienne.with_suffix(".json").exists()
    assert recente.exists()
    # L'annexe SQLite de l'ancienne sauvegarde n'est jamais touchee.
    assert annexe.exists()
    assert rapport["preuves_supprimees"] == [archive.name]
    # L'entree 20260102 n'a ni archive ni manifeste : copie technique seule.
    assert sorted(rapport["supprimes"]) == sorted(
        [
            archive.name,
            ancienne.name,
            ancienne.with_suffix(".json").name,
            "atlas_manuelle_20260102T000000.db",
        ]
    )
    assert rapport["erreurs"] == []


def test_preuve_unique_conserve_l_entree_entiere(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    vivant = tmp_path / "snapshots"
    vivant.mkdir()
    (vivant / "a.json").write_text('{"a": 1}', encoding="utf-8")

    ancienne = _db(dossier, "20260101T000000")
    archive = _archive(
        ancienne, {"a.json": b'{"a": 1}', "c.json": b'{"c": 3}'}
    )
    _manifeste(ancienne, archive=archive)
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=vivant, simulation=False
    )

    assert archive.exists()
    assert ancienne.exists()
    assert ancienne.with_suffix(".json").exists()
    assert rapport["preuves_supprimees"] == []
    assert len(rapport["conservees"]) == 1
    conservee = rapport["conservees"][0]
    assert conservee["sauvegarde"] == ancienne.name
    assert conservee["motif"] == "preuve unique ou conservation non demontree"
    assert conservee["nombre_preuves_sans_copie"] == 1
    assert conservee["exemples"] == ["c.json"]


def test_manifeste_absent_conserve_l_archive_et_son_instantane(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    ancienne = _db(dossier, "20260101T000000")
    archive = _archive(ancienne, {"a.json": b'{"a": 1}'})
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=None, simulation=False
    )

    assert archive.exists() and ancienne.exists()
    assert ancienne.with_suffix(".json").exists() is False
    motif = rapport["conservees"][0]["motif"]
    assert motif.startswith("manifeste absent")
    assert "association archive/instantane non demontree" in motif


def test_manifeste_illisible_conserve_l_archive_et_son_instantane(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    ancienne = _db(dossier, "20260101T000000")
    archive = _archive(ancienne, {"a.json": b'{"a": 1}'})
    _manifeste(ancienne, archive=archive)
    ancienne.with_suffix(".json").write_text("{ceci n'est pas du json", encoding="utf-8")
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=None, simulation=False
    )

    assert archive.exists() and ancienne.exists()
    assert rapport["conservees"][0]["motif"].startswith("manifeste illisible")


def test_archive_illisible_est_conservee_par_prudence(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    ancienne = _db(dossier, "20260101T000000")
    archive = _archive(ancienne, {"a.json": b'{"a": 1}'})
    _manifeste(ancienne, archive=archive)
    archive.write_bytes(b"ceci n'est pas une archive gzip")
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=None, simulation=False
    )

    assert archive.exists() and ancienne.exists()
    assert rapport["conservees"][0]["motif"] == "archive illisible : conservation par prudence"
    assert any("illisible" in item["motif"] for item in rapport["anomalies"])


def test_doublon_partage_ne_perd_jamais_sa_derniere_copie(tmp_path):
    """Deux archives portent la meme preuve : la seconde doit la conserver."""
    dossier = tmp_path / "backups"
    dossier.mkdir()
    premiere = _db(dossier, "20260101T000000")
    archive_premiere = _archive(premiere, {"a.json": b"identique"})
    _manifeste(premiere, archive=archive_premiere)
    seconde = _db(dossier, "20260102T000000")
    archive_seconde = _archive(seconde, {"a.json": b"identique"})
    _manifeste(seconde, archive=archive_seconde)
    _db(dossier, "20260103T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=tmp_path / "absent", simulation=False
    )

    # La premiere archive est supprimee (deux supports distincts existaient),
    # ce qui retire ce support : la seconde ne peut plus l'etre.
    assert not archive_premiere.exists()
    assert not premiere.exists()
    assert archive_seconde.exists()
    assert seconde.exists()
    assert rapport["preuves_supprimees"] == [archive_premiere.name]
    assert rapport["conservees"][0]["sauvegarde"] == seconde.name


def test_les_annexes_sqlite_ne_sont_jamais_supprimees(tmp_path):
    for suffixe in ("-wal", "-shm", "-journal"):
        annexe = tmp_path / f"atlas_manuelle_20260101T000000.db{suffixe}"
        annexe.write_bytes(b"x")
        rapport = _rapport()
        assert preuves._supprimer(annexe, rapport, simulation=False) is False
        assert annexe.exists()
        assert rapport["anomalies"][0]["motif"].startswith("annexe SQLite")


def test_keep_nul_ne_supprime_rien(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    ancienne = _db(dossier, "20260101T000000")
    archive = _archive(ancienne, {"a.json": b"x"})
    _manifeste(ancienne, archive=archive)
    _db(dossier, "20260102T000000")
    _db(dossier, "20260103T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 0, snapshot_dir=None, simulation=False
    )

    assert rapport["supprimes"] == []
    assert archive.exists()
    assert len(list(dossier.glob("atlas_manuelle_*.db"))) == 3


def test_simulation_n_efface_aucun_fichier(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    vivant = tmp_path / "snapshots"
    vivant.mkdir()
    (vivant / "a.json").write_text('{"a": 1}', encoding="utf-8")
    ancienne = _db(dossier, "20260101T000000")
    archive = _archive(ancienne, {"a.json": b'{"a": 1}'})
    _manifeste(ancienne, archive=archive)
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=vivant, simulation=True
    )

    assert archive.exists() and ancienne.exists()
    assert rapport["supprimes"] == []
    assert archive.name in rapport["a_supprimer"]
    assert ancienne.name in rapport["a_supprimer"]


def test_archive_annoncee_mais_absente_conserve_l_entree(tmp_path):
    """ROT-03 : une archive annoncee puis disparue interdit toute suppression.

    Le renforcement est volontaire : l'ancien comportement detruisait la base et
    son manifeste, donc toute chance de retrouver l'archive disparue.
    """
    dossier = tmp_path / "backups"
    dossier.mkdir()
    ancienne = _db(dossier, "20260101T000000")
    _manifeste(
        ancienne,
        snapshots={
            "fichier": "disparue_snapshots.tar.gz",
            "sha256": "a" * 64,
            "fichiers": 1,
            "inventaire": [{"chemin": "a.json", "sha256": "b" * 64, "taille_octets": 1}],
        },
    )
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(
        dossier, "manuelle", 1, snapshot_dir=None, simulation=False
    )

    assert ancienne.exists()
    assert ancienne.with_suffix(".json").exists()
    assert any(
        item["motif"] == "archive annoncee par le manifeste mais absente du dossier"
        for item in rapport["anomalies"]
    )
    assert rapport["conservees"][0]["motif"].startswith("archive annoncee")
    assert rapport["supprimes"] == []


def test_echec_de_suppression_est_consigne_sans_lever(tmp_path):
    cible = tmp_path / "atlas_manuelle_20260101T000000.db"
    cible.mkdir()
    rapport = _rapport()

    assert preuves._supprimer(cible, rapport, simulation=False) is False
    assert cible.exists()
    assert len(rapport["erreurs"]) == 1
    assert rapport["supprimes"] == []
