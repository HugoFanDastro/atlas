"""Durabilite et validation stricte du journal de rotation (cloture 26/11/2026).

A — atomicite, persistance, synchronisation, interruptions entre unlink et
journal, etats ambigus conserves.
B — validation stricte : version, types, empreintes, chemins, noms, indicateurs,
liens symboliques, collisions, journaux illisibles ou contradictoires,
concurrence entre deux rotations.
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
# fabriques
# ---------------------------------------------------------------------------
def _db(dossier: Path, horodatage: str = "20260101T000000") -> Path:
    chemin = dossier / f"atlas_manuelle_{horodatage}.db"
    chemin.write_bytes(b"SQLite format 3\x00" + horodatage.encode("utf-8"))
    return chemin


def _tar(db_path: Path) -> Path:
    cible = db_path.with_name(f"{db_path.stem}_snapshots.tar.gz")
    with tarfile.open(cible, "w:gz") as bundle:
        info = tarfile.TarInfo("a.json")
        info.size = 2
        bundle.addfile(info, io.BytesIO(b"{}"))
    return cible


def _manifeste(db_path: Path, archive: Path) -> Path:
    inventaire = preuves.inventaire_archive(archive)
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
        "snapshots": {
            "fichier": archive.name,
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "fichiers": inventaire["fichiers"],
            "inventaire": inventaire["membres"],
        },
    }
    chemin = db_path.with_suffix(".json")
    chemin.write_text(json.dumps(contenu), encoding="utf-8")
    return chemin


def _entree(tmp_path: Path) -> dict:
    dossier = tmp_path / "backups"
    dossier.mkdir()
    vivant = tmp_path / "snapshots"
    vivant.mkdir()
    (vivant / "a.json").write_bytes(b"{}")
    base = _db(dossier)
    archive = _tar(base)
    manifeste = _manifeste(base, archive)
    _db(dossier, "20260102T000000")
    return {
        "dossier": dossier,
        "vivant": vivant,
        "base": base,
        "archive": archive,
        "manifeste": manifeste,
        "journal": preuves.chemin_journal(base),
    }


def _hash(chemin: Path) -> str:
    return hashlib.sha256(chemin.read_bytes()).hexdigest() if chemin.exists() else "0" * 64


def _journal(entree: dict, **surcharge) -> dict:
    contenu = {
        "version": preuves.VERSION_JOURNAL,
        "base": entree["base"].name,
        "manifeste": entree["manifeste"].name,
        "archive": entree["archive"].name,
        "sha256_base": _hash(entree["base"]),
        "sha256_manifeste": _hash(entree["manifeste"]),
        "sha256_archive": _hash(entree["archive"]),
        "archive_supprimee": False,
        "base_supprimee": False,
    }
    contenu.update(surcharge)
    entree["journal"].write_text(
        json.dumps({cle: valeur for cle, valeur in contenu.items() if valeur is not None}),
        encoding="utf-8",
    )
    return contenu


def _orphelin(tmp_path: Path) -> dict:
    """Base absente, manifeste present : seul un journal peut autoriser la suite."""
    entree = _entree(tmp_path)
    empreinte = hashlib.sha256(entree["base"].read_bytes()).hexdigest()
    entree["archive"].unlink()
    entree["base"].unlink()
    _journal(entree, sha256_base=empreinte, archive_supprimee=True)
    return entree


def _rotation(entree: dict, **kwargs) -> dict:
    return preuves.rotation(
        entree["dossier"], "manuelle", 1, snapshot_dir=entree["vivant"], **kwargs
    )


def _motifs(rapport: dict) -> list[str]:
    codes = []
    for item in rapport["anomalies"]:
        detail = item.get("detail")
        if isinstance(detail, dict):
            codes.extend(detail.get("motifs") or [])
    return codes


# ---------------------------------------------------------------------------
# A — durabilite
# ---------------------------------------------------------------------------
def test_le_journal_est_synchronise_avant_remplacement(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    appels = []
    vrai = os.fsync

    def compte(descripteur):
        appels.append(descripteur)
        return vrai(descripteur)

    monkeypatch.setattr(preuves.os, "fsync", compte)
    preuves._ecrire_journal_rotation(entree["journal"], _journal(entree, **{}))

    assert appels, "aucun fsync : le journal ne serait pas durable"
    contenu = json.loads(entree["journal"].read_text(encoding="utf-8"))
    assert contenu["mis_a_jour_le"]


def test_echec_de_synchronisation_empeche_toute_suppression(tmp_path, monkeypatch):
    entree = _entree(tmp_path)

    def refuse(descripteur):
        raise OSError("disque non synchronise")

    monkeypatch.setattr(preuves.os, "fsync", refuse)
    rapport = _rotation(entree)

    # Sans synchronisation possible, ni verrou ni journal ne sont fiables :
    # rien n'est supprime et l'echec est consigne.
    assert entree["archive"].exists() and entree["base"].exists()
    assert rapport["supprimes"] == []
    assert rapport["erreurs"], "l'echec de synchronisation doit etre signale"


def test_synchronisation_repertoire_est_signalee_sur_posix(tmp_path, monkeypatch):
    assert preuves._synchroniser_repertoire(tmp_path) is None  # Windows : non supportee

    monkeypatch.setattr(preuves.os, "name", "posix")

    def refuse(chemin, drapeaux):
        raise OSError("repertoire inaccessible")

    monkeypatch.setattr(preuves.os, "open", refuse)
    assert "repertoire inaccessible" in preuves._synchroniser_repertoire(tmp_path)


def test_coupure_entre_archive_et_journal_conserve_et_diagnostique(tmp_path):
    entree = _entree(tmp_path)
    empreinte_base = hashlib.sha256(entree["base"].read_bytes()).hexdigest()
    entree["archive"].unlink()
    _journal(entree, sha256_base=empreinte_base, archive_supprimee=False)

    rapport = _rotation(entree)

    assert entree["base"].exists() and entree["manifeste"].exists()
    assert any(
        "interruption entre la suppression de l'archive" in item["motif"]
        for item in rapport["anomalies"]
    )


def test_coupure_entre_base_et_journal_conserve_le_manifeste(tmp_path):
    entree = _entree(tmp_path)
    empreinte_base = hashlib.sha256(entree["base"].read_bytes()).hexdigest()
    entree["archive"].unlink()
    entree["base"].unlink()
    _journal(entree, sha256_base=empreinte_base, archive_supprimee=True, base_supprimee=False)

    rapport = _rotation(entree)

    assert entree["manifeste"].exists()
    assert any(
        "interruption entre la suppression de la base" in item["motif"]
        for item in rapport["anomalies"]
    )


def test_echec_de_mise_a_jour_apres_archive_arrete_la_sequence(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    vrai = preuves._ecrire_journal_rotation
    appels = {"n": 0}

    def fragile(chemin, contenu):
        appels["n"] += 1
        if appels["n"] >= 2:
            raise OSError("disque plein")
        return vrai(chemin, contenu)

    monkeypatch.setattr(preuves, "_ecrire_journal_rotation", fragile)
    rapport = _rotation(entree)

    assert not entree["archive"].exists()
    assert entree["base"].exists() and entree["manifeste"].exists()
    assert rapport["etats_intermediaires"][-1]["etat"].startswith("mise a jour durable impossible")


# ---------------------------------------------------------------------------
# B — validation stricte (le journal refuse ne fonde aucune suppression)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "surcharge, code",
    [
        ({"version": 2}, "version_invalide"),
        ({"version": "1"}, "version_invalide"),
        ({"base_supprimee": "true"}, "type_invalide"),
        ({"archive_supprimee": 1}, "type_invalide"),
        ({"sha256_manifeste": "abc"}, "empreinte_invalide"),
        ({"sha256_base": "A" * 64}, "empreinte_invalide"),
        ({"base": "autre.db"}, "nom_non_correspondant"),
        ({"manifeste": "autre.json"}, "nom_non_correspondant"),
        ({"archive": "autre.tar.gz"}, "nom_non_correspondant"),
        ({"base": "../evil.db"}, "chemin_invalide"),
        ({"base": "C:/evil.db"}, "chemin_invalide"),
        ({"base": "sous/evil.db"}, "chemin_invalide"),
        ({"base_supprimee": True, "archive_supprimee": False}, "indicateurs_incoherents"),
        ({"champ_inconnu": 1}, "champ_inconnu"),
    ],
)
def test_journal_refuse_ne_fonde_aucune_suppression(tmp_path, surcharge, code):
    entree = _orphelin(tmp_path)
    surcharge = dict(surcharge)
    surcharge.setdefault("archive_supprimee", True)
    _journal(entree, **surcharge)

    rapport = _rotation(entree)

    assert entree["manifeste"].exists()
    assert entree["journal"].exists()
    assert code in _motifs(rapport), rapport["anomalies"]
    assert rapport["supprimes"] == []


def test_journal_incomplet_refuse(tmp_path):
    entree = _orphelin(tmp_path)
    contenu = _journal(entree, archive_supprimee=True)
    contenu.pop("sha256_manifeste")
    entree["journal"].write_text(json.dumps(contenu), encoding="utf-8")

    rapport = _rotation(entree)

    assert entree["manifeste"].exists()
    assert "incomplet" in _motifs(rapport)


def test_journal_surdimensionne_refuse(tmp_path):
    entree = _orphelin(tmp_path)
    entree["journal"].write_text(
        json.dumps({"version": 1, "remplissage": "x" * (preuves.TAILLE_MAX_JOURNAL + 10)}),
        encoding="utf-8",
    )

    rapport = _rotation(entree)

    assert entree["manifeste"].exists()
    assert "surdimensionne" in _motifs(rapport)


def test_journal_contredit_par_le_disque_refuse(tmp_path):
    entree = _entree(tmp_path)
    _journal(entree, archive_supprimee=True)  # l'archive existe encore

    rapport = _rotation(entree)

    assert rapport["journaux"][0]["etat"] == "refuse"
    assert "indicateur_contredit" in _motifs(rapport)


def test_journal_lien_symbolique_refuse(tmp_path):
    entree = _orphelin(tmp_path)
    cible = tmp_path / "journal_reel.json"
    cible.write_bytes(entree["journal"].read_bytes())
    entree["journal"].unlink()
    try:
        os.symlink(cible, entree["journal"])
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("liens symboliques indisponibles sur cette plateforme")

    rapport = _rotation(entree)

    assert entree["manifeste"].exists()
    assert "lien_symbolique" in _motifs(rapport)


def test_journal_temporaire_lien_symbolique_ne_detourne_pas_l_ecriture(tmp_path):
    entree = _entree(tmp_path)
    cible = tmp_path / "cible_externe.json"
    cible.write_text("contenu intact", encoding="utf-8")
    temporaire = entree["journal"].with_name(entree["journal"].name + ".tmp")
    try:
        os.symlink(cible, temporaire)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("liens symboliques indisponibles sur cette plateforme")

    contenu = _journal(entree)
    entree["journal"].unlink()
    with pytest.raises(OSError):
        preuves._ecrire_journal_rotation(entree["journal"], contenu)

    assert cible.read_text(encoding="utf-8") == "contenu intact"


def test_journal_temporaire_residuel_n_est_jamais_ecrase(tmp_path):
    entree = _entree(tmp_path)
    temporaire = entree["journal"].with_name(entree["journal"].name + ".tmp")
    temporaire.write_text("reste d'une ecriture interrompue", encoding="utf-8")
    contenu = _journal(entree)
    entree["journal"].unlink()

    with pytest.raises(OSError):
        preuves._ecrire_journal_rotation(entree["journal"], contenu)

    assert temporaire.read_text(encoding="utf-8") == "reste d'une ecriture interrompue"
    assert not entree["journal"].exists()


def test_journal_surdimensionne_refuse_avant_toute_lecture(tmp_path, monkeypatch):
    entree = _orphelin(tmp_path)
    with entree["journal"].open("wb") as flux:
        flux.truncate(preuves.TAILLE_MAX_JOURNAL + 1)

    def interdit(*args, **kwargs):
        raise AssertionError("le contenu ne doit pas etre analyse avant le controle de taille")

    monkeypatch.setattr(preuves.json, "loads", interdit)
    analyse = preuves.valider_journal(entree["dossier"], entree["journal"])

    assert analyse["etat"] == "refuse"
    assert "surdimensionne" in analyse["motifs"]
    assert analyse["detail"]["taille"] == preuves.TAILLE_MAX_JOURNAL + 1


def test_journal_temporaire_signale_et_conserve(tmp_path):
    entree = _orphelin(tmp_path)
    reste = entree["journal"].with_name(entree["journal"].name + ".tmp")
    reste.write_text('{"version": 1', encoding="utf-8")

    rapport = _rotation(entree)

    assert reste.exists()
    assert any("journal temporaire" in item["motif"] for item in rapport["anomalies"])


def test_deux_journaux_revendiquant_la_meme_entree_ne_sont_pas_appliques(tmp_path, monkeypatch):
    entree = _orphelin(tmp_path)
    second = entree["dossier"] / f".doublon{preuves.SUFFIXE_JOURNAL}"
    second.write_text(entree["journal"].read_text(encoding="utf-8"), encoding="utf-8")

    contenu = json.loads(entree["journal"].read_text(encoding="utf-8"))

    def double(dossier, chemin):
        # Deux journaux differemment nommes revendiquent la meme entree.
        return {"etat": "ok", "contenu": dict(contenu), "motifs": [], "detail": {}}

    monkeypatch.setattr(preuves, "valider_journal", double)

    rapport = _rotation(entree)

    assert entree["manifeste"].exists()
    assert any("deux journaux revendiquent" in item["motif"] for item in rapport["anomalies"])


# ---------------------------------------------------------------------------
# B — concurrence entre deux rotations
# ---------------------------------------------------------------------------
def test_rotation_concurrente_bloque_toute_suppression(tmp_path):
    entree = _entree(tmp_path)
    verrou = entree["dossier"] / preuves.VERROU_ROTATION
    verrou.write_text('{"pid": 1}', encoding="utf-8")

    rapport = _rotation(entree)

    assert entree["archive"].exists() and entree["base"].exists()
    assert any("rotation concurrente" in item["motif"] for item in rapport["anomalies"])
    assert rapport["supprimes"] == []


def test_verrou_ancien_signale_sans_etre_retire(tmp_path):
    entree = _entree(tmp_path)
    verrou = entree["dossier"] / preuves.VERROU_ROTATION
    verrou.write_text('{"pid": 1}', encoding="utf-8")
    os.utime(verrou, (0, 0))

    rapport = _rotation(entree)

    assert verrou.exists()
    assert entree["archive"].exists()
    assert any("verrou de rotation ancien" in item["motif"] for item in rapport["anomalies"])


def test_verrou_retire_apres_une_rotation_normale(tmp_path):
    entree = _entree(tmp_path)
    verrou = entree["dossier"] / preuves.VERROU_ROTATION
    rapport = _rotation(entree)

    assert not verrou.exists()
    assert entree["archive"].name in rapport["supprimes"]
    assert not entree["journal"].exists()


def test_simulation_ne_pose_aucun_verrou(tmp_path):
    entree = _entree(tmp_path)
    rapport = _rotation(entree, simulation=True)

    assert not (entree["dossier"] / preuves.VERROU_ROTATION).exists()
    assert entree["archive"].exists()
    assert rapport["supprimes"] == []
