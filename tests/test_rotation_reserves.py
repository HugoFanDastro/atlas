"""Anomalies residuelles de la rotation (ROT-01 a ROT-05, 26/11/2026).

Chaque test reproduit un defaut constate par la contre-expertise, puis verifie
la correction : aucune suppression ne doit pouvoir detruire une preuve, perdre
l'association archive/base/manifeste, ni laisser une entree dans un etat
intermediaire non documente.
"""

import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from atlas import preuves


# ---------------------------------------------------------------------------
# fixtures locales
# ---------------------------------------------------------------------------
def _db(dossier: Path, horodatage: str = "20260101T000000") -> Path:
    chemin = dossier / f"atlas_manuelle_{horodatage}.db"
    chemin.write_bytes(b"SQLite format 3\x00" + horodatage.encode("utf-8"))
    return chemin


def _tar(db_path: Path, membres: list[tuple[str, bytes]], *, liens: list[str] = ()) -> Path:
    cible = db_path.with_name(f"{db_path.stem}_snapshots.tar.gz")
    with tarfile.open(cible, "w:gz") as bundle:
        for nom, contenu in membres:
            info = tarfile.TarInfo(nom)
            info.size = len(contenu)
            bundle.addfile(info, io.BytesIO(contenu))
        for nom in liens:
            info = tarfile.TarInfo(nom)
            info.type = tarfile.SYMTYPE
            info.linkname = "cible-externe"
            bundle.addfile(info)
    return cible


def _manifeste(db_path: Path, archive: Path | None = None, **extra) -> Path:
    contenu = {
        "manifeste_version": 2,
        "fichier": db_path.name,
        "type": "manuelle",
        "cree_le": "2026-01-01T00:00:00",
        "cree_le_utc": "2026-01-01T00:00:00+00:00",
        "environnement": {"python": "3.11"},
        "source": "test",
        "taille_octets": db_path.stat().st_size,
        "sha256": hashlib.sha256(db_path.read_bytes()).hexdigest(),
        "digest": "0" * 64,
        "schema_digest": "0" * 64,
        "fidelite_v3": "0" * 64,
        "integrite": {"integrity_check": "ok", "foreign_key_violations": 0, "ok": True},
        "tables": {"missions": 1},
        "code": {"sha256": "0" * 64},
        "snapshots": None,
    }
    if archive is not None:
        inventaire = preuves.inventaire_archive(archive)
        contenu["snapshots"] = {
            "fichier": archive.name,
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "fichiers": inventaire["fichiers"],
            "inventaire": inventaire["membres"],
        }
    contenu.update(extra)
    chemin = db_path.with_suffix(".json")
    chemin.write_text(json.dumps(contenu), encoding="utf-8")
    return chemin


def _entree(tmp_path: Path, *, preuve: bytes = b'{"a": 1}') -> dict:
    """Une entree complete (base, archive, manifeste) + un dossier vivant."""
    dossier = tmp_path / "backups"
    dossier.mkdir()
    vivant = tmp_path / "snapshots"
    vivant.mkdir()
    (vivant / "a.json").write_bytes(preuve)
    ancienne = _db(dossier)
    archive = _tar(ancienne, [("a.json", preuve)])
    manifeste = _manifeste(ancienne, archive)
    _db(dossier, "20260102T000000")
    return {
        "dossier": dossier,
        "vivant": vivant,
        "base": ancienne,
        "archive": archive,
        "manifeste": manifeste,
    }


def _rotation(entree: dict, **kwargs) -> dict:
    return preuves.rotation(
        entree["dossier"], "manuelle", 1, snapshot_dir=entree["vivant"], **kwargs
    )


# ---------------------------------------------------------------------------
# ROT-01 : echec de suppression
# ---------------------------------------------------------------------------
def test_rot01_echec_archive_preserve_base_et_manifeste(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    original = preuves._unlink

    def faux(chemin):
        if str(chemin).endswith(".tar.gz"):
            raise PermissionError("fichier verrouille (injection)")
        return original(chemin)

    monkeypatch.setattr(preuves, "_unlink", faux)
    rapport = _rotation(entree)

    assert entree["archive"].exists()
    assert entree["base"].exists()
    assert entree["manifeste"].exists()
    assert rapport["supprimes"] == []
    assert rapport["preuves_supprimees"] == []
    assert any("PermissionError" in item["motif"] for item in rapport["erreurs"])
    assert rapport["etats_intermediaires"] == [
        {
            "sauvegarde": entree["base"].name,
            "archive": entree["archive"].name,
            "etape": "archive",
            "etat": "suppression impossible",
            "suite": "base et manifeste conserves",
        }
    ]
    assert rapport["conservees"][0]["motif"].startswith("echec de suppression de l'archive")


def test_rot01_echec_base_garde_le_manifeste(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    original = preuves._unlink

    def faux(chemin):
        if str(chemin).endswith(".db"):
            raise PermissionError("base verrouillee (injection)")
        return original(chemin)

    monkeypatch.setattr(preuves, "_unlink", faux)
    rapport = _rotation(entree)

    assert not entree["archive"].exists()
    assert entree["base"].exists()
    assert entree["manifeste"].exists()
    assert rapport["supprimes"] == [entree["archive"].name]
    assert rapport["etats_intermediaires"][-1]["etape"] == "base"
    assert rapport["etats_intermediaires"][-1]["suite"].startswith("manifeste conserve")


def test_rot01_echec_manifeste_signale_un_manifeste_orphelin(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    original = preuves._unlink

    def faux(chemin):
        if str(chemin).endswith(".json"):
            raise PermissionError("manifeste verrouille (injection)")
        return original(chemin)

    monkeypatch.setattr(preuves, "_unlink", faux)
    rapport = _rotation(entree)

    assert not entree["archive"].exists()
    assert not entree["base"].exists()
    assert entree["manifeste"].exists()
    assert rapport["etats_intermediaires"][-1]["etape"] == "manifeste"
    assert any(
        item["motif"].startswith("manifeste orphelin") for item in rapport["anomalies"]
    )


def test_rot01_simulation_n_appelle_jamais_la_suppression(tmp_path, monkeypatch):
    entree = _entree(tmp_path)

    def interdit(_chemin):
        raise AssertionError("une simulation ne doit rien supprimer")

    monkeypatch.setattr(preuves, "_unlink", interdit)
    rapport = _rotation(entree, simulation=True)

    assert entree["archive"].exists() and entree["base"].exists()
    assert set(rapport["a_supprimer"]) == {
        entree["archive"].name,
        entree["base"].name,
        entree["manifeste"].name,
    }


def test_rot01_reprise_apres_echec_ne_perd_aucune_preuve(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    original = preuves._unlink

    def faux(chemin):
        if str(chemin).endswith(".tar.gz"):
            raise PermissionError("premier essai")
        return original(chemin)

    monkeypatch.setattr(preuves, "_unlink", faux)
    assert _rotation(entree)["supprimes"] == []
    assert entree["archive"].exists()

    monkeypatch.setattr(preuves, "_unlink", original)
    rapport = _rotation(entree)

    assert not entree["archive"].exists()
    assert not entree["base"].exists()
    assert not entree["manifeste"].exists()
    # La preuve reste disponible dans le dossier vivant.
    assert (entree["vivant"] / "a.json").read_bytes() == b'{"a": 1}'


# ---------------------------------------------------------------------------
# ROT-02 : copies non independantes
# ---------------------------------------------------------------------------
def test_rot02_doublon_interne_ne_couvre_pas_l_archive_elle_meme(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    # Le meme membre est present deux fois dans une seule archive.
    archive = _tar(base, [("a.json", b"unique"), ("a.json", b"unique")])
    _manifeste(base, archive)
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert archive.exists() and base.exists()
    assert rapport["preuves_supprimees"] == []
    assert rapport["conservees"][0]["nombre_preuves_sans_copie"] == 1


def test_rot02_collision_de_normalisation_est_ambigue(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    archive = _tar(base, [("a/b.json", b"un"), ("a\\b.json", b"deux")])
    _manifeste(base, archive)
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert archive.exists()
    assert rapport["conservees"][0]["motif"].startswith("archive ambigue")
    assert any("ambigue" in item["motif"] for item in rapport["anomalies"])


def test_rot02_lien_symbolique_rend_l_archive_ambigue(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    archive = _tar(base, [("a.json", b"unique")], liens=["lien.json"])
    _manifeste(base, archive)
    _db(dossier, "20260102T000000")

    inventaire = preuves.inventaire_archive(archive)
    assert inventaire["ambigu"] is True
    assert inventaire["non_standard"][0]["type"] == "lien_symbolique"

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)
    assert archive.exists()
    assert rapport["conservees"][0]["motif"].startswith("archive ambigue")


def test_rot02_liens_physiques_comptes_une_seule_fois(tmp_path):
    dossier = tmp_path / "snapshots"
    dossier.mkdir()
    premier = dossier / "a.json"
    premier.write_bytes(b"contenu")
    second = dossier / "b.json"
    try:
        os.link(premier, second)
    except (OSError, NotImplementedError):  # systeme de fichiers sans lien physique
        pytest.skip("liens physiques indisponibles sur ce systeme")

    supports = preuves.supports_preuves(dossier)
    cle = ("a.json", hashlib.sha256(b"contenu").hexdigest())
    assert len(supports[cle]) == 1


def test_rot02_supports_distincts_dossier_et_archive(tmp_path):
    entree = _entree(tmp_path)
    supports = preuves.supports_preuves(
        entree["vivant"],
        {
            entree["archive"].name: {
                "inventaire": preuves.inventaire_archive(entree["archive"]),
                "support": "archive-test",
            }
        },
    )
    cle = ("a.json", hashlib.sha256(b'{"a": 1}').hexdigest())
    assert len(supports[cle]) == 2


# ---------------------------------------------------------------------------
# ROT-03 : archive annoncee mais absente
# ---------------------------------------------------------------------------
def test_rot03_entree_conservee_et_signalable(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    _manifeste(
        base,
        snapshots={
            "fichier": "perdue_snapshots.tar.gz",
            "sha256": "c" * 64,
            "fichiers": 2,
            "inventaire": [{"chemin": "a.json", "sha256": "d" * 64}],
        },
    )
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert base.exists() and base.with_suffix(".json").exists()
    assert rapport["supprimes"] == []
    assert rapport["anomalies"][0]["motif"] == (
        "archive annoncee par le manifeste mais absente du dossier"
    )


# ---------------------------------------------------------------------------
# ROT-04 : validation structurelle du manifeste
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "contenu",
    [
        None,
        [],
        "un texte",
        42,
        {},
        {"fichier": "x.db"},
        {"manifeste_version": "2"},
        {"manifeste_version": 2, "fichier": "x.db"},
        {"manifeste_version": 99, "fichier": "x.db"},
    ],
)
def test_rot04_manifeste_invalide_interdit_toute_suppression(tmp_path, contenu):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    archive = _tar(base, [("a.json", b"x")])
    base.with_suffix(".json").write_text(json.dumps(contenu), encoding="utf-8")
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert archive.exists() and base.exists()
    assert rapport["supprimes"] == []
    assert rapport["conservees"]


def test_rot04_les_etats_de_manifeste_sont_distingues(tmp_path):
    dossier = tmp_path / "manifestes"
    dossier.mkdir()

    absent = dossier / "absent.json"
    assert preuves.charger_manifeste(absent)["etat"] == "absent"

    illisible = dossier / "illisible.json"
    illisible.write_text("{", encoding="utf-8")
    assert preuves.charger_manifeste(illisible)["etat"] == "illisible"

    incoherent = dossier / "incoherent.json"
    incoherent.write_text("[]", encoding="utf-8")
    assert preuves.charger_manifeste(incoherent)["etat"] == "incoherent"

    incomplet = dossier / "incomplet.json"
    incomplet.write_text('{"manifeste_version": 2}', encoding="utf-8")
    assert preuves.charger_manifeste(incomplet)["etat"] == "incomplet"

    historique = dossier / "historique.json"
    historique.write_text(
        json.dumps(
            {
                "fichier": "x.db",
                "sha256": "a" * 64,
                "taille_octets": 10,
                "integrite": {"integrity_check": "ok"},
                "tables": {"missions": 1},
            }
        ),
        encoding="utf-8",
    )
    assert preuves.charger_manifeste(historique)["etat"] == "historique"

    base = _db(dossier)
    archive = _tar(base, [("a.json", b"x")])
    valide = preuves.charger_manifeste(_manifeste(base, archive))
    assert valide["etat"] == "valide"


def test_rot04_manifeste_v2_incomplet_conserve_l_entree(tmp_path):
    entree = _entree(tmp_path)
    contenu = json.loads(entree["manifeste"].read_text(encoding="utf-8"))
    contenu.pop("code")
    entree["manifeste"].write_text(json.dumps(contenu), encoding="utf-8")

    rapport = _rotation(entree)

    assert entree["archive"].exists() and entree["base"].exists()
    assert rapport["conservees"][0]["motif"].startswith("manifeste incomplet")


# ---------------------------------------------------------------------------
# ROT-05 : association archive / manifeste
# ---------------------------------------------------------------------------
def test_rot05_manifeste_d_un_autre_instantane_conserve(tmp_path):
    entree = _entree(tmp_path)
    contenu = json.loads(entree["manifeste"].read_text(encoding="utf-8"))
    contenu["fichier"] = "autre.db"
    entree["manifeste"].write_text(json.dumps(contenu), encoding="utf-8")

    rapport = _rotation(entree)

    assert entree["base"].exists()
    assert rapport["conservees"][0]["motif"] == "manifeste ne decrit pas cet instantane"


def test_rot05_empreinte_d_archive_differente_conserve(tmp_path):
    entree = _entree(tmp_path)
    contenu = json.loads(entree["manifeste"].read_text(encoding="utf-8"))
    contenu["snapshots"]["sha256"] = "e" * 64
    entree["manifeste"].write_text(json.dumps(contenu), encoding="utf-8")

    rapport = _rotation(entree)

    assert entree["archive"].exists()
    assert rapport["conservees"][0]["motif"] == (
        "empreinte de l'archive differente du manifeste"
    )


def test_rot05_inventaire_different_conserve(tmp_path):
    entree = _entree(tmp_path)
    contenu = json.loads(entree["manifeste"].read_text(encoding="utf-8"))
    contenu["snapshots"]["inventaire"].append(
        {"chemin": "fantome.json", "sha256": "f" * 64, "taille_octets": 1}
    )
    entree["manifeste"].write_text(json.dumps(contenu), encoding="utf-8")

    rapport = _rotation(entree)

    assert entree["archive"].exists()
    assert rapport["conservees"][0]["motif"] == (
        "inventaire du manifeste different de l'archive"
    )


def test_rot05_base_modifiee_pendant_la_rotation_conserve(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    original = preuves._unlink

    def faux(chemin):
        if str(chemin).endswith(".tar.gz"):
            entree["base"].write_bytes(b"SQLite format 3\x00modifie")
        return original(chemin)

    monkeypatch.setattr(preuves, "_unlink", faux)
    rapport = _rotation(entree)

    assert entree["base"].exists()
    assert entree["manifeste"].exists()
    assert rapport["etats_intermediaires"][-1]["etape"] == "base"
    assert rapport["conservees"][-1]["motif"].startswith("instantane modifie")


def test_rot05_manifeste_historique_avec_archive_conserve(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    archive = _tar(base, [("a.json", b"x")])
    base.with_suffix(".json").write_text(
        json.dumps(
            {
                "fichier": base.name,
                "sha256": hashlib.sha256(base.read_bytes()).hexdigest(),
                "taille_octets": base.stat().st_size,
                "integrite": {"integrity_check": "ok"},
                "tables": {"missions": 1},
                "snapshots": {"fichier": archive.name},
            }
        ),
        encoding="utf-8",
    )
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert archive.exists() and base.exists()
    assert rapport["conservees"][0]["motif"].startswith("manifeste historique")
