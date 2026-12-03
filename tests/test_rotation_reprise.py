"""Dernieres reserves de rotation (R-01 a R-03, 26/11/2026).

R-01 : coherence de tous les jetons avant la premiere operation destructive, et
jeton du manifeste reverifie juste avant sa suppression.
R-02 : reprise apres suppression reussie de l'archive suivie d'un echec de la
base — la regle « archive annoncee absente » ne doit pas bloquer la reprise.
R-03 : manifeste orphelin — detection, conservation et reprise securisee.
"""

import hashlib
import io
import json
import tarfile
from pathlib import Path

from atlas import preuves


def _db(dossier: Path, horodatage: str = "20260101T000000") -> Path:
    chemin = dossier / f"atlas_manuelle_{horodatage}.db"
    chemin.write_bytes(b"SQLite format 3\x00" + horodatage.encode("utf-8"))
    return chemin


def _tar(db_path: Path, contenu: bytes = b'{"a": 1}') -> Path:
    cible = db_path.with_name(f"{db_path.stem}_snapshots.tar.gz")
    with tarfile.open(cible, "w:gz") as bundle:
        info = tarfile.TarInfo("a.json")
        info.size = len(contenu)
        bundle.addfile(info, io.BytesIO(contenu))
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
    (vivant / "a.json").write_bytes(b'{"a": 1}')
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


def _rotation(entree: dict, **kwargs) -> dict:
    return preuves.rotation(
        entree["dossier"], "manuelle", 1, snapshot_dir=entree["vivant"], **kwargs
    )


def _echec_sur(monkeypatch, suffixe: str, avant=None):
    original = preuves._unlink

    def faux(chemin):
        if str(chemin).endswith(suffixe):
            if avant is not None:
                avant(chemin)
            raise PermissionError("injection")
        return original(chemin)

    monkeypatch.setattr(preuves, "_unlink", faux)


# ---------------------------------------------------------------------------
# R-01 : coherence des jetons
# ---------------------------------------------------------------------------
def test_r01_jetons_incoherents_avant_toute_suppression(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    decision_originale = preuves._decider_entree

    def decide(*args, **kwargs):
        decision = decision_originale(*args, **kwargs)
        # Le manifeste change entre la decision et l'action.
        entree["manifeste"].write_text(
            entree["manifeste"].read_text(encoding="utf-8") + " ", encoding="utf-8"
        )
        return decision

    monkeypatch.setattr(preuves, "_decider_entree", decide)
    rapport = _rotation(entree)

    assert entree["archive"].exists()
    assert entree["base"].exists()
    assert entree["manifeste"].exists()
    assert rapport["supprimes"] == []
    assert rapport["etats_intermediaires"][0]["etat"] == "jetons incoherents"
    assert rapport["etats_intermediaires"][0]["jetons_modifies"] == ["manifeste"]
    assert not entree["journal"].exists()


def test_r01_manifeste_modifie_juste_avant_sa_suppression(tmp_path, monkeypatch):
    entree = _entree(tmp_path)

    _echec_sur(monkeypatch, ".db")

    # La base echoue : le manifeste n'est pas encore atteint, l'archive est deja
    # supprimee (elle etait couverte par le dossier vivant).
    premier = _rotation(entree)
    assert premier["supprimes"] == [entree["archive"].name]
    assert entree["base"].exists()
    monkeypatch.undo()

    # Reprise : la base est supprimee, puis le manifeste a change entre-temps.
    original = preuves._unlink

    def faux(chemin):
        if str(chemin).endswith(".db"):
            original(chemin)
            entree["manifeste"].write_text(
                entree["manifeste"].read_text(encoding="utf-8") + "\n", encoding="utf-8"
            )
            return None
        return original(chemin)

    monkeypatch.setattr(preuves, "_unlink", faux)
    rapport = _rotation(entree)

    assert not entree["base"].exists()
    assert entree["manifeste"].exists()
    assert rapport["etats_intermediaires"][-1]["etape"] == "manifeste"
    assert any("manifeste modifie" in item["motif"] for item in rapport["anomalies"])


# ---------------------------------------------------------------------------
# R-02 : reprise apres echec de la base
# ---------------------------------------------------------------------------
def test_r02_reprise_automatique_apres_echec_de_la_base(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    _echec_sur(monkeypatch, ".db")
    premier = _rotation(entree)

    assert not entree["archive"].exists()
    assert entree["base"].exists() and entree["manifeste"].exists()
    assert entree["journal"].exists()
    journal = json.loads(entree["journal"].read_text(encoding="utf-8"))
    assert journal["archive_supprimee"] is True
    assert journal["base_supprimee"] is False
    assert premier["etats_intermediaires"][-1]["etape"] == "base"

    monkeypatch.undo()
    second = _rotation(entree)

    assert not entree["base"].exists()
    assert not entree["manifeste"].exists()
    assert not entree["journal"].exists()
    assert second["anomalies"] == []
    assert second["erreurs"] == []


def test_r02_sans_journal_la_regle_d_archive_absente_bloquerait(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    _echec_sur(monkeypatch, ".db")
    _rotation(entree)
    # On retire la trace : la reprise automatique devient impossible.
    entree["journal"].unlink()
    monkeypatch.undo()

    rapport = _rotation(entree)

    assert entree["base"].exists() and entree["manifeste"].exists()
    assert rapport["supprimes"] == []
    assert rapport["conservees"][0]["motif"].startswith("archive annoncee")


# ---------------------------------------------------------------------------
# R-03 : manifeste orphelin
# ---------------------------------------------------------------------------
def test_r03_manifeste_orphelin_demontre_est_supprime(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    _echec_sur(monkeypatch, ".json")
    premier = _rotation(entree)

    assert not entree["archive"].exists()
    assert not entree["base"].exists()
    assert entree["manifeste"].exists()
    assert entree["journal"].exists()
    assert any("manifeste orphelin" in item["motif"] for item in premier["anomalies"])

    monkeypatch.undo()
    second = _rotation(entree)

    assert not entree["manifeste"].exists()
    assert not entree["journal"].exists()
    assert second["reprises"][0]["etape"] == "manifeste orphelin"
    assert second["reprises"][0]["mode"] == "automatique"


def test_r03_journal_non_concordant_conserve_le_residu(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    _echec_sur(monkeypatch, ".db")
    _rotation(entree)
    monkeypatch.undo()

    # La base a change depuis le journal : l'origine n'est plus demontree.
    entree["base"].write_bytes(b"SQLite format 3\x00autre")

    rapport = _rotation(entree)

    assert entree["base"].exists() and entree["manifeste"].exists()
    assert rapport["supprimes"] == []
    assert any(
        item["motif"].startswith("journal de rotation non concordant")
        for item in rapport["anomalies"]
    )


def test_r03_journal_illisible_est_conserve_sans_suppression(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    manifeste = base.with_suffix(".json")
    manifeste.write_text('{"manifeste_version": 2}', encoding="utf-8")
    journal = preuves.chemin_journal(base)
    journal.write_text("{ pas du json", encoding="utf-8")

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert manifeste.exists()
    assert journal.exists()
    assert any(
        item["motif"].startswith("journal de rotation refuse")
        and "illisible" in item["detail"]["motifs"]
        for item in rapport["anomalies"]
    )


def test_r03_journal_obsolete_est_efface(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = dossier / "atlas_manuelle_20260101T000000.db"
    journal = preuves.chemin_journal(base)
    journal.write_text(
        json.dumps(
            {
                "version": preuves.VERSION_JOURNAL,
                "base": base.name,
                "manifeste": base.with_suffix(".json").name,
                "archive": f"{base.stem}_snapshots.tar.gz",
                "sha256_base": "a" * 64,
                "sha256_manifeste": "b" * 64,
                "archive_supprimee": True,
                "base_supprimee": True,
            }
        ),
        encoding="utf-8",
    )

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert not journal.exists()
    assert rapport["reprises"][0]["etape"] == "journal"
    assert rapport["anomalies"] == []


def test_une_simulation_ne_reprend_aucun_residu(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    _echec_sur(monkeypatch, ".json")
    _rotation(entree)
    monkeypatch.undo()

    rapport = _rotation(entree, simulation=True)

    assert entree["manifeste"].exists()
    assert entree["journal"].exists()
    assert rapport["reprises"] == []
    assert rapport["supprimes"] == []


def test_une_entree_technique_ne_cree_aucun_journal(tmp_path):
    dossier = tmp_path / "backups"
    dossier.mkdir()
    base = _db(dossier)
    _db(dossier, "20260102T000000")

    rapport = preuves.rotation(dossier, "manuelle", 1, snapshot_dir=None)

    assert not base.exists()
    assert not preuves.chemin_journal(base).exists()
    assert rapport["supprimes"] == [base.name]


def test_interruption_avant_la_suppression_de_l_archive_reste_rejouable(tmp_path, monkeypatch):
    entree = _entree(tmp_path)
    _echec_sur(monkeypatch, ".tar.gz")
    assert _rotation(entree)["supprimes"] == []
    journal = json.loads(entree["journal"].read_text(encoding="utf-8"))
    assert journal["archive_supprimee"] is False

    monkeypatch.undo()
    rapport = _rotation(entree)

    assert not entree["archive"].exists()
    assert not entree["base"].exists()
    assert not entree["manifeste"].exists()
    assert not entree["journal"].exists()
    assert rapport["erreurs"] == []
