"""Conservation des preuves scientifiques, identite du code et manifestes.

Pourquoi ce module
------------------
``_rotate`` supprimait, avec chaque sauvegarde technique tournee, l'archive
``<stem>_snapshots.tar.gz`` qui l'accompagnait. Une rotation pouvait donc
detruire la seule copie d'une source historique (constat F-3 du 26/11/2026).

Regles retenues (revisees apres la contre-expertise du 26/11/2026)
------------------------------------------------------------------
* la rotation technique reste **effective** : bases et manifestes tournent ;
* une archive de preuves n'est supprimee que si **chaque** fichier qu'elle
  contient possede au moins un **support distinct** prouve par empreinte, dans
  le dossier vivant ``data/snapshots`` ou dans une autre archive encore
  presente. Un support est un objet du systeme de fichiers (appareil + numero
  d'inode) : deux liens physiques sur le meme contenu ne font qu'un support,
  et les occurrences internes d'une archive ne peuvent pas la couvrir
  elle-meme (ROT-02) ;
* dans le doute — manifeste absent, illisible, incoherent, incomplet,
  historique, archive illisible ou ambigue, inventaire non verifiable — la
  sauvegarde **complete** est conservee, manifeste compris : sans lui,
  l'association entre l'archive et son instantane serait perdue ;
* un manifeste n'autorise une suppression que s'il est **valide** au sens
  structurel (``analyser_manifeste``) et si l'association archive / base /
  manifeste est demontree : nom, taille, empreinte du fichier, nom et
  empreinte de l'archive, nombre de membres et inventaire comparables ;
* la suppression d'une entree est **sequentielle et ordonnee** archive -> base
  -> manifeste. Si l'archive ne peut pas etre supprimee, rien d'autre ne l'est.
  Les etats intermediaires sont nommes dans le rapport et la
  rotation est rejouable ;
* les fichiers sont re-verifies juste avant suppression (taille, date, inode) :
  une modification concurrente interrompt l'entree, rien n'est supprime ;
* les annexes SQLite (``-wal``, ``-shm``) ne sont jamais supprimees ;
* aucune erreur de suppression ne remonte : elle est consignee. Le nettoyage
  est un confort, pas une preuve.

Le module n'ecrit jamais dans une base : les empreintes de contenu sont
calculees par ``atlas.integrity`` en lecture seule.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sqlite3
import time
import tarfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from atlas.integrity import database_digest as _database_digest
from atlas.integrity import database_fidelity_digest as _database_fidelite_digest
from atlas.integrity import database_schema_digest as _database_schema_digest

#: Version du format de manifeste produit par ``atlas.backup.create_backup``.
MANIFESTE_VERSION = 2

#: Versions de manifeste que les verificateurs savent interpreter.
MANIFESTE_VERSIONS_SUPPORTEES = (1, 2)

#: Champs obligatoires du format v2 (un champ absent rend le manifeste incomplet).
CHAMPS_V2 = (
    "manifeste_version",
    "fichier",
    "type",
    "cree_le",
    "cree_le_utc",
    "environnement",
    "source",
    "taille_octets",
    "sha256",
    "digest",
    "schema_digest",
    "fidelite_v3",
    "integrite",
    "tables",
    "code",
    "snapshots",
)

#: Champs minimaux d'un manifeste v1 (aucune version declaree).
CHAMPS_V1 = ("fichier", "sha256", "taille_octets", "integrite", "tables")

#: Etats possibles d'un manifeste. Seul ``valide`` autorise une suppression.
ETATS_MANIFESTE = ("absent", "illisible", "incoherent", "incomplet", "historique", "valide")

#: Elements qui composent l'identite du code (relatifs a la racine du projet).
CODE_SCOPE = (
    "atlas",
    "web",
    "scripts",
    "deploy",
    "requirements.txt",
    "requirements-test.txt",
    "pytest.ini",
)

#: Extensions prises en compte dans l'empreinte de code.
CODE_EXTENSIONS = frozenset(
    {".py", ".sql", ".txt", ".json", ".yml", ".yaml", ".toml", ".ini", ".ps1", ".sh", ".cfg"}
)

#: Suffixes d'annexes SQLite qu'aucune rotation ne doit jamais supprimer.
ANNEXES_SQLITE = ("-wal", "-shm", "-journal")

#: Point d'entree de suppression, remplacable par les tests (injection OSError).
_unlink = Path.unlink

#: Suffixe du journal de rotation (etat intermediaire durable).
SUFFIXE_JOURNAL = ".rotation-etat.json"

#: Version du journal de rotation.
VERSION_JOURNAL = 1

#: Verrou de dossier : une seule rotation a la fois.
VERROU_ROTATION = ".rotation.verrou"

#: Age au-dela duquel un verrou est signale comme ancien (jamais casse seul).
DUREE_VERROU_S = 30 * 60

#: Taille maximale acceptee pour un journal (garde-fou de lecture).
TAILLE_MAX_JOURNAL = 64 * 1024

#: Champs admis dans un journal ; tout autre champ fait refuser le journal.
CHAMPS_JOURNAL = (
    "version",
    "base",
    "manifeste",
    "archive",
    "sha256_base",
    "sha256_manifeste",
    "sha256_archive",
    "archive_supprimee",
    "base_supprimee",
    "commence_le",
    "mis_a_jour_le",
)

#: Champs obligatoires d'un journal.
CHAMPS_JOURNAL_REQUIS = (
    "version",
    "base",
    "manifeste",
    "archive",
    "sha256_base",
    "sha256_manifeste",
    "archive_supprimee",
    "base_supprimee",
)

#: Ce que la durabilite du journal garantit — et ce qu'elle ne garantit pas.
DURABILITE_JOURNAUX = (
    "Ecriture atomique (fichier temporaire puis os.replace) et synchronisation "
    "explicite du fichier (fsync) avant remplacement. Sur POSIX, le repertoire "
    "est synchronise apres le remplacement, apres chaque suppression et a la "
    "pose du verrou. Windows n'offre pas de fsync de repertoire : la durabilite "
    "du renommage et des suppressions n'y est pas garantie contre une coupure "
    "d'alimentation, et aucun contournement ne la fabrique. Une coupure entre "
    "une suppression et la mise a jour du journal laisse un etat ambigu, "
    "declare comme tel et jamais repare automatiquement."
)

#: Limites explicites de la verification (MAN-05) : jamais presentees comme des preuves.
LIMITES_VERIFICATION = (
    "aucune horloge commune n'est prouvee : l'ordre « archive creee puis base publiee » "
    "est constate dans le code, il ne demontre pas la coherence temporelle des deux fichiers",
    "les empreintes prouvent le contenu a l'instant de la lecture, pas pendant la lecture : "
    "une modification concurrente est detectee par re-lecture, jamais exclue",
    "l'identite de code est un agregat local : elle ne prouve pas que le binaire execute "
    "etait celui-la au moment de la sauvegarde",
    "aucun depot Git n'existe : le champ ``vcs.commit`` reste nul et n'est jamais invente",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cle_membre(nom: str) -> str:
    """Nom de membre normalise : une archive creee sous Windows reste comparable."""
    return str(nom).replace("\\", "/")


def est_annexe_sqlite(path: Path) -> bool:
    return str(path).lower().endswith(ANNEXES_SQLITE)


def _hex64(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(caractere in "0123456789abcdef" for caractere in value.lower())


def _entier_positif(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _jeton(path: Path) -> dict:
    """Identite d'un fichier a un instant : detecte une modification concurrente."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return {"existe": False}
    return {
        "existe": True,
        "taille": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "appareil": stat.st_dev,
        "inode": stat.st_ino,
    }


def _support(path: Path) -> str:
    """Identite du support physique : deux liens physiques ne font qu'une copie."""
    stat = Path(path).stat()
    if not stat.st_ino:
        return f"chemin:{Path(path).resolve()}"
    return f"{stat.st_dev}:{stat.st_ino}"


# ---------------------------------------------------------------------------
# identite du code
# ---------------------------------------------------------------------------
def racine_projet() -> Path:
    """Racine deduite de l'emplacement reel du module (pas d'une variable)."""
    return Path(__file__).resolve().parents[1]


def code_identity(racine: Path | None = None) -> dict:
    """Empreinte reproductible des fichiers de code, sans inventer de commit.

    Aucun depot Git n'existe : le manifeste ne porte donc **aucun** identifiant
    de commit. L'identite est l'empreinte SHA-256 d'une liste triee de
    ``(chemin relatif, taille, sha256)``, reconstructible par un tiers a partir
    de l'arborescence elle-meme.
    """
    base = Path(racine or racine_projet())
    fichiers: list[Path] = []
    for element in CODE_SCOPE:
        chemin = base / element
        if chemin.is_file():
            fichiers.append(chemin)
        elif chemin.is_dir():
            fichiers.extend(
                path
                for path in chemin.rglob("*")
                if path.is_file()
                and "__pycache__" not in path.parts
                and path.suffix.lower() in CODE_EXTENSIONS
            )
    details: list[dict] = []
    total = 0
    digest = hashlib.sha256(b"atlas-code-v1")
    for fichier in sorted(fichiers, key=lambda p: p.relative_to(base).as_posix()):
        relatif = fichier.relative_to(base).as_posix()
        empreinte = _sha256(fichier)
        taille = fichier.stat().st_size
        total += taille
        details.append({"chemin": relatif, "taille_octets": taille, "sha256": empreinte})
        digest.update(f"{relatif}\x00{taille}\x00{empreinte}\n".encode("utf-8"))
    return {
        "type": "empreinte_fichiers_v1",
        "algorithme": "sha256 sur (chemin relatif, taille, sha256) tries",
        "vcs": {
            "outil": "git",
            "depot_present": (base / ".git").exists(),
            "commit": None,
            "motif": "aucun commit enregistre : ni la racine ni le manifeste ne portent d'identifiant Git",
        },
        "fichiers": len(details),
        "octets": total,
        "sha256": digest.hexdigest(),
        "detail": details,
    }


def verifier_identite_code(code: dict | None, racine: Path | None = None) -> dict:
    """Confronte l'identite enregistree au code reellement present.

    Trois reponses possibles : non demontrable (champ absent), identique,
    ou different avec la liste precise des ecarts.
    """
    if not code or not code.get("sha256"):
        return {"demontrable": False, "motif": "identite de code absente du manifeste"}
    actuelle = code_identity(racine)
    if actuelle["sha256"] == code["sha256"]:
        return {"demontrable": True, "identique": True, "sha256": actuelle["sha256"]}
    anciens = {item["chemin"]: item["sha256"] for item in code.get("detail", [])}
    nouveaux = {item["chemin"]: item["sha256"] for item in actuelle["detail"]}
    return {
        "demontrable": True,
        "identique": False,
        "sha256": actuelle["sha256"],
        "sha256_manifeste": code["sha256"],
        "ecarts": {
            "ajoutes": sorted(set(nouveaux) - set(anciens)),
            "retires": sorted(set(anciens) - set(nouveaux)),
            "modifies": sorted(
                chemin
                for chemin in set(anciens) & set(nouveaux)
                if anciens[chemin] != nouveaux[chemin]
            ),
        },
    }


def environnement() -> dict:
    """Contexte de creation, pour distinguer deux machines ou deux versions."""
    return {
        "hote": platform.node(),
        "systeme": platform.system(),
        "version_systeme": platform.release(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "horodatage_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# ---------------------------------------------------------------------------
# inventaire des preuves
# ---------------------------------------------------------------------------
def _type_membre(brut: Any) -> str:
    """Nature lisible d'un membre tar (le champ ``type`` est binaire)."""
    code = brut.decode() if isinstance(brut, bytes) else str(brut)
    return {
        "0": "fichier",
        "1": "lien_physique",
        "2": "lien_symbolique",
        "3": "peripherique",
        "4": "peripherique",
        "5": "repertoire",
        "6": "fifo",
    }.get(code, f"type_{code}")


def inventaire_archive(path: Path) -> dict:
    """Membres d'une archive de snapshots, avec leur empreinte et leur nature.

    Lecture seule, tolerante : une archive corrompue ne leve pas, elle est
    declaree illisible (comportement conservateur en aval).

    ``ambigu`` signale ce qui empeche de compter l'archive comme une copie
    fiable : membres non reguliers (liens symboliques, liens physiques tar,
    peripheriques) ou collision de chemins apres normalisation. Les occurrences
    internes identiques sont conservees dans ``membres`` (le nombre de membres
    reste comparable au manifeste) et resumees dans ``doublons_internes``.
    """
    path = Path(path)
    membres: list[dict] = []
    non_standard: list[dict] = []
    try:
        with tarfile.open(path, "r:gz") as archive:
            for membre in archive.getmembers():
                if not membre.isfile():
                    non_standard.append(
                        {
                            "chemin": cle_membre(membre.name),
                            "type": _type_membre(membre.type),
                        }
                    )
                    continue
                flux = archive.extractfile(membre)
                digest = hashlib.sha256()
                taille = 0
                if flux is not None:
                    for bloc in iter(lambda: flux.read(65536), b""):
                        digest.update(bloc)
                        taille += len(bloc)
                membres.append(
                    {
                        "chemin": cle_membre(membre.name),
                        "taille_octets": taille,
                        "sha256": digest.hexdigest(),
                    }
                )
    except (OSError, tarfile.TarError, EOFError) as exc:
        return {
            "ok": False,
            "fichiers": 0,
            "membres": [],
            "non_standard": [],
            "ambigu": True,
            "erreur": f"{type(exc).__name__}: {exc}",
        }

    noms: dict[str, set[str]] = {}
    for membre in membres:
        noms.setdefault(membre["chemin"], set()).add(membre["sha256"])
    collisions = {nom: sorted(valeurs) for nom, valeurs in noms.items() if len(valeurs) > 1}
    occurrences = Counter((membre["chemin"], membre["sha256"]) for membre in membres)
    doublons = {cle[0]: nombre for cle, nombre in occurrences.items() if nombre > 1}
    return {
        "ok": True,
        "fichiers": len(membres),
        "uniques": len(occurrences),
        "octets": sum(membre["taille_octets"] for membre in membres),
        "membres": membres,
        "non_standard": non_standard,
        "collisions": collisions,
        "doublons_internes": doublons,
        "ambigu": bool(non_standard or collisions),
    }


def inventaire_dossier(dossier: Path) -> dict:
    """Inventaire du dossier de preuves vivant (empreinte par fichier)."""
    base = Path(dossier)
    fichiers: list[dict] = []
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            fichiers.append(
                {
                    "chemin": cle_membre(path.relative_to(base).as_posix()),
                    "taille_octets": path.stat().st_size,
                    "sha256": _sha256(path),
                }
            )
    return {
        "dossier": str(base),
        "fichiers": len(fichiers),
        "octets": sum(item["taille_octets"] for item in fichiers),
        "detail": fichiers,
    }


def supports_preuves(dossier: Path | None, archives: dict[str, dict] | None = None) -> dict:
    """Supports **distincts** de chaque preuve, indexes par ``(chemin, empreinte)``.

    Un support est l'objet physique qui porte la copie (appareil + inode). Deux
    liens physiques, ou deux occurrences du meme membre dans une archive, ne
    comptent donc qu'une fois : c'est la correction ROT-02.
    """
    supports: dict[tuple[str, str], set[str]] = {}

    def ajouter(cle: tuple[str, str], support: str) -> None:
        supports.setdefault(cle, set()).add(support)

    if dossier is not None:
        base = Path(dossier)
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if not path.is_file():
                    continue
                ajouter(
                    (cle_membre(path.relative_to(base).as_posix()), _sha256(path)),
                    _support(path),
                )
    for info in (archives or {}).values():
        inventaire = info.get("inventaire") if isinstance(info, dict) else None
        support = info.get("support") if isinstance(info, dict) else None
        if not inventaire or not inventaire.get("ok") or not support:
            continue
        for membre in inventaire["membres"]:
            ajouter((membre["chemin"], membre["sha256"]), support)
    return supports


def _retirer_support(supports: dict, support: str) -> None:
    for identifiants in supports.values():
        identifiants.discard(support)


def _analyser_inventaire(membres: Any) -> dict:
    """Valide un inventaire de manifeste sans le reduire a un dictionnaire.

    Le comptage conserve la multiplicite : un inventaire qui annonce deux fois
    le meme couple (chemin, empreinte) n'est pas equivalent a un inventaire qui
    l'annonce une fois (MAN-01).
    """
    motifs: list[str] = []
    comptes: Counter = Counter()
    tailles: dict[tuple[str, str], int | None] = {}
    noms: dict[str, set[str]] = {}
    if not isinstance(membres, list):
        return {
            "valide": False,
            "motifs": ["inventaire qui n'est pas une liste"],
            "comptes": comptes,
            "tailles": tailles,
            "collisions": {},
        }
    for position, item in enumerate(membres):
        if not isinstance(item, dict):
            motifs.append(f"membre {position} qui n'est pas un objet")
            continue
        chemin = item.get("chemin")
        empreinte = item.get("sha256")
        if not isinstance(chemin, str) or not chemin.strip():
            motifs.append(f"membre {position} sans chemin")
            continue
        normalise = cle_membre(chemin)
        if normalise.startswith("/") or ".." in normalise.split("/"):
            motifs.append(f"chemin non relatif ou remontant : {normalise}")
            continue
        if not _hex64(empreinte):
            motifs.append(f"empreinte invalide pour {normalise}")
            continue
        taille = item.get("taille_octets")
        if taille is not None and (
            not isinstance(taille, int) or isinstance(taille, bool) or taille < 0
        ):
            motifs.append(f"taille invalide pour {normalise}")
            continue
        cle = (normalise, empreinte)
        comptes[cle] += 1
        tailles[cle] = taille
        noms.setdefault(normalise, set()).add(empreinte)
    collisions = {nom: sorted(valeurs) for nom, valeurs in noms.items() if len(valeurs) > 1}
    return {
        "valide": not motifs,
        "motifs": motifs,
        "comptes": comptes,
        "tailles": tailles,
        "collisions": collisions,
    }


def comparer_inventaires(attendus: Any, reel: dict) -> dict:
    """Compare l'inventaire annonce par un manifeste a l'archive reellement lue.

    Refuse les inventaires ambigus ou ambigus par multiplicite. Aucun
    dictionnaire chemin/empreinte n'est construit : les doublons seraient
    ecrases.
    """
    gauche = _analyser_inventaire(attendus)
    droite = _analyser_inventaire(reel.get("membres") if isinstance(reel, dict) else None)
    ecarts: list[str] = []
    if not gauche["valide"]:
        ecarts.extend(f"inventaire du manifeste : {motif}" for motif in gauche["motifs"])
    if not droite["valide"]:
        ecarts.extend(f"archive : {motif}" for motif in droite["motifs"])
    if gauche["collisions"]:
        ecarts.append("collision de chemins dans l'inventaire du manifeste")
    if droite["collisions"]:
        ecarts.append("collision de chemins dans l'archive")
    if gauche["comptes"] != droite["comptes"]:
        manquants = droite["comptes"] - gauche["comptes"]
        surplus = gauche["comptes"] - droite["comptes"]
        for cle, nombre in sorted(manquants.items()):
            ecarts.append(f"membre absent du manifeste : {cle[0]} (x{nombre})")
        for cle, nombre in sorted(surplus.items()):
            ecarts.append(f"membre absent de l'archive : {cle[0]} (x{nombre})")
    for cle, taille in gauche["tailles"].items():
        if taille is None:
            continue
        reelle = droite["tailles"].get(cle)
        if reelle is not None and taille != reelle:
            ecarts.append(f"taille differente pour {cle[0]} : {taille} != {reelle}")
    return {
        "conforme": not ecarts,
        "ecarts": ecarts,
        "cles": sorted(gauche["comptes"]),
        "multiplicite_manifeste": dict(gauche["comptes"]),
        "multiplicite_archive": dict(droite["comptes"]),
    }


# ---------------------------------------------------------------------------
# manifestes : etat structurel
# ---------------------------------------------------------------------------
def analyser_manifeste(contenu: Any) -> dict:
    """Classe un manifeste sans jamais confondre lisible et valide (ROT-04).

    * ``incoherent`` : JSON valide mais pas un objet, version inconnue, champ
      d'un type impossible ;
    * ``incomplet`` : objet dont des champs obligatoires manquent ;
    * ``historique`` : format v1 sans version declaree, champs minimaux presents ;
    * ``valide`` : format v2 complet et correctement type.
    """
    if not isinstance(contenu, dict):
        return {
            "etat": "incoherent",
            "version": None,
            "motifs": ["le manifeste n'est pas un objet JSON"],
        }
    version = contenu.get("manifeste_version")
    if version is None:
        manquants = [champ for champ in CHAMPS_V1 if champ not in contenu]
        if manquants:
            return {
                "etat": "incomplet",
                "version": None,
                "motifs": [f"champ obligatoire absent : {champ}" for champ in manquants],
            }
        if not isinstance(contenu.get("fichier"), str) or not contenu["fichier"]:
            return {"etat": "incoherent", "version": None, "motifs": ["champ 'fichier' invalide"]}
        if not _hex64(contenu.get("sha256")):
            return {"etat": "incoherent", "version": None, "motifs": ["champ 'sha256' invalide"]}
        if not _entier_positif(contenu.get("taille_octets")):
            return {
                "etat": "incoherent",
                "version": None,
                "motifs": ["champ 'taille_octets' invalide"],
            }
        if not isinstance(contenu.get("tables"), dict):
            return {"etat": "incoherent", "version": None, "motifs": ["champ 'tables' invalide"]}
        if not isinstance(contenu.get("integrite"), dict):
            return {"etat": "incoherent", "version": None, "motifs": ["champ 'integrite' invalide"]}
        return {
            "etat": "historique",
            "version": None,
            "motifs": ["aucune version declaree : format v1, association non verifiable"],
        }

    if not isinstance(version, int) or isinstance(version, bool):
        return {
            "etat": "incoherent",
            "version": str(version),
            "motifs": ["'manifeste_version' n'est pas un entier"],
        }
    if version not in MANIFESTE_VERSIONS_SUPPORTEES:
        return {
            "etat": "incoherent",
            "version": version,
            "motifs": [f"version de manifeste non supportee : {version}"],
        }
    if version == 1:
        return {
            "etat": "historique",
            "version": version,
            "motifs": ["manifeste v1 : association archive/instantane non verifiable"],
        }

    manquants = [champ for champ in CHAMPS_V2 if champ not in contenu]
    if manquants:
        return {
            "etat": "incomplet",
            "version": version,
            "motifs": [f"champ obligatoire absent : {champ}" for champ in manquants],
        }
    incoherences: list[str] = []
    for champ in ("fichier", "type", "cree_le", "cree_le_utc", "source"):
        if not isinstance(contenu.get(champ), str) or not contenu[champ].strip():
            incoherences.append(f"champ '{champ}' invalide")
    for champ in ("sha256", "digest", "schema_digest", "fidelite_v3"):
        if not _hex64(contenu.get(champ)):
            incoherences.append(f"champ '{champ}' invalide")
    if not _entier_positif(contenu.get("taille_octets")):
        incoherences.append("champ 'taille_octets' invalide")
    for champ in ("integrite", "tables", "environnement", "code"):
        if not isinstance(contenu.get(champ), dict):
            incoherences.append(f"champ '{champ}' invalide")
    if not isinstance(contenu.get("tables"), dict) or not contenu.get("tables"):
        incoherences.append("champ 'tables' vide : aucun comptage verifiable")
    code = contenu.get("code")
    if isinstance(code, dict) and not _hex64(code.get("sha256")):
        incoherences.append("identite de code sans empreinte valide")
    snapshots = contenu.get("snapshots")
    if snapshots is not None and not isinstance(snapshots, dict):
        incoherences.append("champ 'snapshots' ni nul ni objet")
    if incoherences:
        return {"etat": "incoherent", "version": version, "motifs": incoherences}
    return {"etat": "valide", "version": version, "motifs": []}


def charger_manifeste(chemin: Path) -> dict:
    """Charge et classe un manifeste : etat, motifs, contenu, version."""
    chemin = Path(chemin)
    if not chemin.exists():
        return {"etat": "absent", "version": None, "motifs": [], "contenu": None}
    try:
        texte = chemin.read_text(encoding="utf-8")
    except OSError as exc:
        return {
            "etat": "illisible",
            "version": None,
            "motifs": [f"{type(exc).__name__}: {exc}"],
            "contenu": None,
        }
    except UnicodeDecodeError as exc:
        return {
            "etat": "illisible",
            "version": None,
            "motifs": [f"encodage invalide : {exc}"],
            "contenu": None,
        }
    try:
        contenu = json.loads(texte)
    except ValueError as exc:
        return {
            "etat": "illisible",
            "version": None,
            "motifs": [f"JSON invalide : {exc}"],
            "contenu": None,
        }
    analyse = analyser_manifeste(contenu)
    return {**analyse, "contenu": contenu}


def _lire_manifeste(chemin: Path) -> tuple[str, dict | None]:
    """Compatibilite : etat et contenu d'un manifeste (voir ``charger_manifeste``)."""
    analyse = charger_manifeste(chemin)
    return analyse["etat"], analyse["contenu"]


# ---------------------------------------------------------------------------
# rotation
# ---------------------------------------------------------------------------
def chemin_journal(base: Path) -> Path:
    """Journal d'etat d'une entree de rotation (fichier cache, hors preuves).

    Le nom commence par un point : il ne peut pas etre confondu avec un
    manifeste (``atlas_*.json``) ni apparaitre dans un inventaire de preuves.
    """
    base = Path(base)
    return base.with_name(f".{base.stem}{SUFFIXE_JOURNAL}")


def _synchroniser_repertoire(dossier: Path) -> str | None:
    """Rend durable une creation/renommage/suppression dans un repertoire.

    POSIX uniquement : Windows n'expose pas de ``fsync`` sur un repertoire.
    Retourne ``None`` quand la synchronisation est faite ou non supportee, et
    le message d'echec sinon — l'echec n'est jamais masque.
    """
    if os.name == "nt":
        return None
    try:
        descripteur = os.open(dossier, os.O_RDONLY)
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    try:
        os.fsync(descripteur)
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    finally:
        os.close(descripteur)
    return None


def _ecrire_journal_rotation(chemin: Path, contenu: dict) -> None:
    """Ecriture atomique **et durable** du journal : jamais de contenu partiel.

    Le fichier temporaire est cree **exclusivement** (``O_CREAT | O_EXCL``, sans
    suivi de lien symbolique) : un temporaire residuel — signe d'une ecriture
    interrompue ou d'une manœuvre — n'est jamais ecrase ; l'ecriture echoue et
    l'appelant doit alors s'abstenir de toute suppression. Il est synchronise
    (fsync) avant le remplacement, puis le repertoire l'est a son tour lorsque
    la plateforme le permet. Un echec de synchronisation leve : l'appelant doit
    alors s'abstenir de toute suppression.
    """
    contenu["mis_a_jour_le"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    temporaire = chemin.with_name(chemin.name + ".tmp")
    drapeaux = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    drapeaux |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descripteur = os.open(temporaire, drapeaux, 0o600)
    except FileExistsError as exc:
        raise OSError(
            f"journal temporaire deja present, ecriture refusee : {temporaire.name}"
        ) from exc
    except OSError as exc:
        raise OSError(
            f"creation exclusive du journal temporaire impossible : {exc}"
        ) from exc
    try:
        with os.fdopen(descripteur, "w", encoding="utf-8") as flux:
            flux.write(json.dumps(contenu, ensure_ascii=False, indent=2))
            flux.flush()
            os.fsync(flux.fileno())
    except BaseException:
        try:
            temporaire.unlink()
        except OSError:
            pass
        raise
    os.replace(temporaire, chemin)
    erreur = _synchroniser_repertoire(chemin.parent)
    if erreur is not None:
        raise OSError(f"repertoire non synchronise apres le journal : {erreur}")


def valider_journal(dossier: Path, chemin: Path) -> dict:
    """Validation stricte d'un journal de rotation ; ne devine jamais.

    Refuse, avec un motif nomme : un lien symbolique, un nom qui ne correspond
    pas aux fichiers annonces, un chemin absolu ou remontant, un contenu
    illisible, incomplet, surdimensionne, de mauvais type, une empreinte qui
    n'est pas un SHA-256 hexacdecimal, des indicateurs contradictoires, ou un
    fichier present alors que le journal le declare supprime.

    Retourne ``{"etat": "ok"|"refuse", "contenu", "motifs", "detail"}``.
    """
    dossier = Path(dossier)
    chemin = Path(chemin)
    detail: dict = {}

    def refus(*motifs: str) -> dict:
        return {"etat": "refuse", "contenu": None, "motifs": list(motifs), "detail": detail}

    if chemin.is_symlink():
        return refus("lien_symbolique")
    nom = chemin.name
    if not nom.startswith(".") or not nom.endswith(SUFFIXE_JOURNAL):
        return refus("nom_non_correspondant")
    tige = nom[1 : -len(SUFFIXE_JOURNAL)]
    attendu_base = f"{tige}.db"
    attendus = {
        "base": attendu_base,
        "manifeste": f"{tige}.json",
        "archive": f"{tige}_snapshots.tar.gz",
    }

    # La taille est verifiee sur les metadonnees **avant** toute lecture, puis la
    # lecture est bornee : un fichier surdimensionne n'est jamais charge en
    # memoire, meme si sa taille change entre le stat et l'ouverture.
    try:
        information = chemin.lstat()
    except OSError as exc:
        detail["erreur"] = f"{type(exc).__name__}: {exc}"
        return refus("illisible")
    if information.st_size > TAILLE_MAX_JOURNAL:
        detail["taille"] = information.st_size
        return refus("surdimensionne")
    try:
        with chemin.open("rb") as flux:
            brut = flux.read(TAILLE_MAX_JOURNAL + 1)
    except OSError as exc:
        detail["erreur"] = f"{type(exc).__name__}: {exc}"
        return refus("illisible")
    if len(brut) > TAILLE_MAX_JOURNAL:
        detail["taille"] = f"superieure a {TAILLE_MAX_JOURNAL} octets"
        return refus("surdimensionne")
    try:
        contenu = json.loads(brut.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return refus("illisible")
    if not isinstance(contenu, dict):
        return refus("type_invalide")

    inconnus = sorted(set(contenu) - set(CHAMPS_JOURNAL))
    if inconnus:
        detail["champs_inconnus"] = inconnus
        return refus("champ_inconnu")
    manquants = [champ for champ in CHAMPS_JOURNAL_REQUIS if champ not in contenu]
    if manquants:
        detail["champs_manquants"] = manquants
        return refus("incomplet")

    version = contenu["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version != VERSION_JOURNAL:
        detail["version"] = version
        return refus("version_invalide")

    for champ, attendu in attendus.items():
        valeur = contenu[champ]
        if not isinstance(valeur, str) or not valeur:
            return refus("type_invalide")
        morceaux = Path(valeur).parts
        if (
            Path(valeur).name != valeur
            or "/" in valeur
            or "\\" in valeur
            or ".." in morceaux
            or Path(valeur).is_absolute()
        ):
            detail[champ] = valeur
            return refus("chemin_invalide")
        if valeur != attendu:
            detail[champ] = {"journal": valeur, "attendu": attendu}
            return refus("nom_non_correspondant")

    for champ in ("sha256_base", "sha256_manifeste"):
        valeur = contenu[champ]
        if not isinstance(valeur, str) or re.fullmatch(r"[0-9a-f]{64}", valeur) is None:
            detail[champ] = valeur if isinstance(valeur, str) else type(valeur).__name__
            return refus("empreinte_invalide")
    if "sha256_archive" in contenu:
        valeur = contenu["sha256_archive"]
        if not isinstance(valeur, str) or (
            valeur and re.fullmatch(r"[0-9a-f]{64}", valeur) is None
        ):
            detail["sha256_archive"] = valeur if isinstance(valeur, str) else type(valeur).__name__
            return refus("empreinte_invalide")

    for champ in ("archive_supprimee", "base_supprimee"):
        if not isinstance(contenu[champ], bool):
            detail[champ] = type(contenu[champ]).__name__
            return refus("type_invalide")
    if contenu["base_supprimee"] and not contenu["archive_supprimee"]:
        return refus("indicateurs_incoherents")

    for champ in ("commence_le", "mis_a_jour_le"):
        if champ in contenu and (
            not isinstance(contenu[champ], str) or not contenu[champ]
        ):
            return refus("type_invalide")

    for champ, drapeau in (("base", "base_supprimee"), ("archive", "archive_supprimee")):
        cible = dossier / contenu[champ]
        if cible.is_symlink():
            detail[champ] = "lien symbolique"
            return refus("lien_symbolique")
        if contenu[drapeau] and cible.exists():
            detail[champ] = "present alors que le journal le declare supprime"
            return refus("indicateur_contredit")

    return {"etat": "ok", "contenu": contenu, "motifs": [], "detail": {}}


def _lire_journal_rotation(chemin: Path) -> dict | None:
    """Compatibilite : contenu d'un journal strictement valide, sinon ``None``."""
    chemin = Path(chemin)
    analyse = valider_journal(chemin.parent, chemin)
    return analyse["contenu"] if analyse["etat"] == "ok" else None


def _acquerir_verrou(dossier: Path, rapport: dict) -> Path | None:
    """Verrou exclusif de dossier : une seule rotation a la fois.

    Ce verrou est un **signal**, pas une securite : un verrou present, meme
    ancien, interdit toute suppression et exige un examen manuel. Aucun
    processus n'est interroge (``os.kill(pid, 0)`` tue un processus sous
    Windows) : l'age du verrou est la seule information exploitee.
    """
    dossier = Path(dossier)
    chemin = dossier / VERROU_ROTATION
    try:
        descripteur = os.open(chemin, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            age: float | None = max(0.0, time.time() - chemin.stat().st_mtime)
        except OSError:
            age = None
        ancien = age is not None and age > DUREE_VERROU_S
        rapport["anomalies"].append(
            {
                "fichier": VERROU_ROTATION,
                "motif": (
                    "verrou de rotation ancien : aucune suppression, verifier qu'aucune rotation ne tourne avant de le retirer"
                    if ancien
                    else "rotation concurrente detectee : aucune suppression"
                ),
                "detail": {"age_secondes": None if age is None else round(age, 1)},
            }
        )
        return None
    except OSError as exc:
        rapport["erreurs"].append(
            {"fichier": VERROU_ROTATION, "motif": f"{type(exc).__name__}: {exc}"}
        )
        return None
    try:
        with os.fdopen(descripteur, "w", encoding="utf-8") as flux:
            flux.write(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "commence_le": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    }
                )
            )
            flux.flush()
            os.fsync(flux.fileno())
    except OSError as exc:
        rapport["erreurs"].append(
            {"fichier": VERROU_ROTATION, "motif": f"{type(exc).__name__}: {exc}"}
        )
        try:
            chemin.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return chemin


def _relacher_verrou(chemin: Path, rapport: dict) -> None:
    """Retire le verrou ; un echec est signale, jamais masque."""
    try:
        chemin.unlink(missing_ok=True)
    except OSError as exc:
        rapport["erreurs"].append(
            {"fichier": chemin.name, "motif": f"{type(exc).__name__}: {exc}"}
        )
        return
    erreur = _synchroniser_repertoire(chemin.parent)
    if erreur is not None:
        rapport["erreurs"].append(
            {"fichier": chemin.name, "motif": f"repertoire non synchronise : {erreur}"}
        )


def _effacer_journal(chemin: Path, rapport: dict) -> None:
    """Retire un journal devenu inutile ; un echec est signale, jamais masque."""
    try:
        chemin.unlink(missing_ok=True)
    except OSError as exc:
        rapport["erreurs"].append(
            {"fichier": chemin.name, "motif": f"{type(exc).__name__}: {exc}"}
        )
        return
    erreur = _synchroniser_repertoire(chemin.parent)
    if erreur is not None:
        rapport["erreurs"].append(
            {"fichier": chemin.name, "motif": f"repertoire non synchronise : {erreur}"}
        )


def _reprendre_residus(dossier: Path, rapport: dict) -> dict[str, dict]:
    """Traite les journaux de rotation laisses par une interruption (R-02, R-03).

    Trois issues, jamais plus :

    * **reprise automatique** quand l'origine est demontree — l'archive a bien
      ete supprimee par nous (indicateur du journal) et les empreintes du
      manifeste et de la base concordent avec celles enregistrees ;
    * **conservation par prudence** quand un residu existe mais que son origine
      n'est pas demontrable : il est signale, jamais supprime ;
    * **effacement du journal** quand plus rien ne reste a reprendre.

    Une entree dont la base existe encore est retournee pour que la decision
    normale s'applique avec la connaissance du journal.
    """
    journaux: dict[str, dict] = {}
    revendications: dict[str, str] = {}
    bilan = rapport.setdefault("journaux", [])

    # Un fichier temporaire signale une ecriture interrompue : il est conserve
    # pour analyse, jamais applique.
    for reste in sorted(dossier.glob(f".*{SUFFIXE_JOURNAL}.tmp")):
        bilan.append({"fichier": reste.name, "etat": "temporaire", "motifs": ["ecriture interrompue"]})
        rapport["anomalies"].append(
            {
                "fichier": reste.name,
                "motif": "journal temporaire laisse par une interruption : conserve pour analyse",
            }
        )

    for chemin in sorted(dossier.glob(f".*{SUFFIXE_JOURNAL}")):
        analyse = valider_journal(dossier, chemin)
        bilan.append(
            {
                "fichier": chemin.name,
                "etat": analyse["etat"],
                "motifs": analyse["motifs"],
                "detail": analyse["detail"],
            }
        )
        if analyse["etat"] != "ok":
            rapport["anomalies"].append(
                {
                    "fichier": chemin.name,
                    "motif": "journal de rotation refuse : conserve, aucune suppression",
                    "detail": {"motifs": analyse["motifs"], "detail": analyse["detail"]},
                }
            )
            continue
        contenu = analyse["contenu"]
        if contenu["base"] in revendications:
            rapport["anomalies"].append(
                {
                    "fichier": chemin.name,
                    "motif": "deux journaux revendiquent la meme entree : aucun n'est applique",
                    "detail": {"autre": revendications[contenu["base"]]},
                }
            )
            journaux.pop(contenu["base"], None)
            continue
        revendications[contenu["base"]] = chemin.name
        base = dossier / contenu["base"]
        manifeste = dossier / contenu["manifeste"]
        archive = dossier / contenu["archive"]
        if archive.exists():
            # Rien n'a encore ete supprime, ou l'archive a ete recreee : les
            # regles normales s'appliquent.
            continue
        if not base.exists() and not manifeste.exists():
            _effacer_journal(chemin, rapport)
            rapport["reprises"].append(
                {"sauvegarde": contenu["base"], "etape": "journal", "mode": "automatique", "resultat": "journal obsolete efface"}
            )
            continue
        if not base.exists() and manifeste.exists():
            demontre = (
                contenu.get("base_supprimee") is True
                and _sha256(manifeste) == contenu["sha256_manifeste"]
            )
            if not demontre:
                if contenu.get("base_supprimee") is not True:
                    motif = (
                        "interruption entre la suppression de la base et la mise a jour du journal : "
                        "manifeste conserve, reprise manuelle requise"
                    )
                else:
                    motif = (
                        "manifeste orphelin d'origine non demontree : conserve, reprise manuelle requise"
                    )
                rapport["anomalies"].append({"fichier": manifeste.name, "motif": motif})
                continue
            if _supprimer(manifeste, rapport, False):
                _effacer_journal(chemin, rapport)
                rapport["reprises"].append(
                    {
                        "sauvegarde": contenu["base"],
                        "etape": "manifeste orphelin",
                        "mode": "automatique",
                        "resultat": "supprime",
                    }
                )
            continue
        # La base existe encore : la reprise est decidee avec le journal.
        demontre = (
            contenu.get("archive_supprimee") is True
            and _sha256(base) == contenu["sha256_base"]
            and _sha256(manifeste) == contenu["sha256_manifeste"]
        )
        if demontre:
            journaux[base.name] = contenu
        elif contenu.get("archive_supprimee") is not True:
            rapport["anomalies"].append(
                {
                    "fichier": base.name,
                    "motif": (
                        "interruption entre la suppression de l'archive et la mise a jour du journal : "
                        "aucune suppression, reprise manuelle requise"
                    ),
                }
            )
        else:
            rapport["anomalies"].append(
                {
                    "fichier": base.name,
                    "motif": "journal de rotation non concordant : reprise automatique refusee",
                }
            )
    return journaux


def _supprimer(chemin: Path, rapport: dict, simulation: bool) -> bool:
    """Supprime un fichier en consignant tout echec, sans jamais lever."""
    chemin = Path(chemin)
    if not chemin.exists():
        return False
    if est_annexe_sqlite(chemin):
        rapport["anomalies"].append(
            {
                "fichier": chemin.name,
                "motif": "annexe SQLite : jamais supprimee par une rotation",
            }
        )
        return False
    if simulation:
        rapport["a_supprimer"].append(chemin.name)
        return True
    try:
        _unlink(chemin)
    except OSError as exc:
        rapport["erreurs"].append(
            {"fichier": chemin.name, "motif": f"{type(exc).__name__}: {exc}"}
        )
        return False
    rapport["supprimes"].append(chemin.name)
    erreur = _synchroniser_repertoire(chemin.parent)
    if erreur is not None:
        rapport["erreurs"].append(
            {
                "fichier": chemin.name,
                "motif": f"repertoire non synchronise apres suppression : {erreur}",
            }
        )
    return True


def _conserver(rapport: dict, sauvegarde: Path, archive: Path, motif: str, **detail) -> None:
    entree = {"sauvegarde": sauvegarde.name, "archive": archive.name, "motif": motif}
    entree.update(detail)
    rapport["conservees"].append(entree)


def _annonce_archive(snapshots: Any) -> bool:
    """Le manifeste designe-t-il une archive de preuves, meme absente ?"""
    if isinstance(snapshots, dict):
        return bool(
            snapshots.get("fichier")
            or snapshots.get("sha256")
            or snapshots.get("inventaire")
            or snapshots.get("fichiers")
        )
    return bool(snapshots)


def _verifier_base(contenu: dict, ancienne: Path) -> tuple[str, dict] | None:
    """Verifie que le manifeste decrit bien cette base (nom, taille, empreinte)."""
    if contenu.get("fichier") != ancienne.name:
        return (
            "manifeste ne decrit pas cet instantane",
            {"fichier_manifeste": contenu.get("fichier"), "fichier_reel": ancienne.name},
        )
    if contenu.get("taille_octets") != ancienne.stat().st_size:
        return (
            "taille de l'instantane differente du manifeste",
            {
                "taille_manifeste": contenu.get("taille_octets"),
                "taille_reelle": ancienne.stat().st_size,
            },
        )
    empreinte = _sha256(ancienne)
    if contenu.get("sha256") != empreinte:
        return (
            "empreinte de l'instantane differente du manifeste",
            {"sha256_manifeste": contenu.get("sha256"), "sha256_calcule": empreinte},
        )
    return None


def _decider_entree(
    ancienne: Path,
    analyse: dict,
    archive: Path,
    archives: dict[str, dict],
    supports: dict,
    journal: dict | None = None,
) -> dict:
    """Decide si une entree (base, manifeste, archive) peut etre supprimee.

    Toute incertitude se traduit par ``supprimer=False`` et un motif explicite.
    """
    etat = analyse["etat"]
    contenu = analyse["contenu"] if isinstance(analyse.get("contenu"), dict) else {}

    # Un manifeste qu'on ne sait pas interpreter peut annoncer une archive
    # dont on ignore le nom : aucune suppression n'est autorisee.
    if etat in ("illisible", "incoherent", "incomplet"):
        motifs = {
            "illisible": "manifeste illisible : association archive/instantane non demontree",
            "incoherent": "manifeste incoherent : association archive/instantane non demontree",
            "incomplet": "manifeste incomplet : association archive/instantane non demontree",
        }
        return {
            "supprimer": False,
            "motif": motifs[etat],
            "detail": {"etat_manifeste": etat, "motifs": analyse["motifs"]},
        }

    jetons = {
        "base": _jeton(ancienne),
        "manifeste": _jeton(ancienne.with_suffix(".json")),
        "archive": None,
    }
    snapshots = contenu.get("snapshots")

    if not archive.exists():
        # Reprise d'une rotation interrompue (R-02) : l'archive a ete supprimee
        # par nous et l'origine est demontree par le journal. Sans cette trace,
        # la regle ROT-03 conserverait l'entree et rendrait la reprise
        # impossible — c'est precisement ce que le journal evite.
        if journal is not None and journal.get("archive_supprimee") is True:
            if etat != "absent":
                probleme = _verifier_base(contenu, ancienne)
                if probleme is not None:
                    return {"supprimer": False, "motif": probleme[0], "detail": probleme[1]}
            return {
                "supprimer": True,
                "archive_presente": False,
                "support_archive": None,
                "cles": [],
                "jetons": jetons,
                "motif": None,
                "reprise": "base et manifeste apres suppression de l'archive",
                "journal": journal,
                "sha256_archive": journal.get("sha256_archive"),
            }

        # Aucune archive dans le dossier : l'entree est purement technique.
        # Le manifeste, s'il existe, doit quand meme decrire cette base, et ne
        # doit annoncer aucune preuve disparue (ROT-03).
        if etat != "absent":
            probleme = _verifier_base(contenu, ancienne)
            if probleme is not None:
                return {"supprimer": False, "motif": probleme[0], "detail": probleme[1]}
            if _annonce_archive(snapshots):
                return {
                    "supprimer": False,
                    "motif": "archive annoncee par le manifeste mais absente : entree conservee",
                    "anomalie": "archive annoncee absente",
                    "detail": {"snapshots": snapshots},
                }
        return {
            "supprimer": True,
            "archive_presente": False,
            "support_archive": None,
            "cles": [],
            "jetons": jetons,
            "motif": None,
        }

    # Une archive existe : seule une association demontree autorise la
    # suppression de l'ensemble (ROT-05).
    if etat != "valide":
        motifs = {
            "absent": "manifeste absent : association archive/instantane non demontree",
            "historique": "manifeste historique : association archive/instantane non verifiable",
        }
        return {
            "supprimer": False,
            "motif": motifs.get(etat, "manifeste non valide"),
            "detail": {"etat_manifeste": etat, "motifs": analyse["motifs"]},
        }

    probleme = _verifier_base(contenu, ancienne)
    if probleme is not None:
        return {"supprimer": False, "motif": probleme[0], "detail": probleme[1]}

    if not isinstance(snapshots, dict) or not snapshots:
        return {
            "supprimer": False,
            "motif": "archive presente mais non decrite par le manifeste",
            "detail": {"snapshots": snapshots},
        }
    info = archives.get(archive.name)
    if info is None:
        info = {
            "inventaire": inventaire_archive(archive),
            "jeton": _jeton(archive),
            "support": _support(archive),
        }
    inventaire = info["inventaire"]
    if not inventaire.get("ok"):
        return {
            "supprimer": False,
            "motif": "archive illisible : conservation par prudence",
            "detail": {"erreur": inventaire.get("erreur")},
        }
    if inventaire.get("ambigu"):
        return {
            "supprimer": False,
            "motif": "archive ambigue (liens ou collision de chemins) : conservation par prudence",
            "detail": {
                "non_standard": inventaire.get("non_standard"),
                "collisions": inventaire.get("collisions"),
            },
        }
    if snapshots.get("fichier") != archive.name:
        return {
            "supprimer": False,
            "motif": "manifeste associe une autre archive",
            "detail": {"archive_manifeste": snapshots.get("fichier"), "archive_reelle": archive.name},
        }
    empreinte_archive = _sha256(archive)
    if snapshots.get("sha256") != empreinte_archive:
        return {
            "supprimer": False,
            "motif": "empreinte de l'archive differente du manifeste",
            "detail": {
                "sha256_manifeste": snapshots.get("sha256"),
                "sha256_calcule": empreinte_archive,
            },
        }
    if snapshots.get("fichiers") != inventaire["fichiers"]:
        return {
            "supprimer": False,
            "motif": "nombre de preuves different du manifeste",
            "detail": {
                "fichiers_manifeste": snapshots.get("fichiers"),
                "fichiers_reels": inventaire["fichiers"],
            },
        }
    if "inventaire" not in snapshots:
        return {
            "supprimer": False,
            "motif": "inventaire absent du manifeste : archive non verifiable",
            "detail": {"fichiers": inventaire["fichiers"]},
        }
    comparaison = comparer_inventaires(snapshots.get("inventaire"), inventaire)
    if not comparaison["conforme"]:
        return {
            "supprimer": False,
            "motif": "inventaire du manifeste different de l'archive",
            "detail": {"ecarts": comparaison["ecarts"][:10]},
        }

    if inventaire["fichiers"]:
        autres = {
            cle: sorted(supports.get(cle, set()) - {info["support"]}) for cle in comparaison["cles"]
        }
        sans_copie = [cle for cle, identifiants in autres.items() if not identifiants]
        if sans_copie:
            return {
                "supprimer": False,
                "motif": "preuve unique ou conservation non demontree",
                "detail": {
                    "nombre_preuves_sans_copie": len(sans_copie),
                    "exemples": sorted({cle[0] for cle in sans_copie})[:5],
                },
            }

    jetons["archive"] = info["jeton"]
    return {
        "supprimer": True,
        "archive_presente": True,
        "support_archive": info["support"],
        "cles": comparaison["cles"],
        "jetons": jetons,
        "motif": None,
        "sha256_archive": empreinte_archive,
    }


def rotation(
    directory: Path,
    kind: str,
    keep: int,
    *,
    snapshot_dir: Path | None = None,
    simulation: bool = False,
) -> dict:
    """Rotation technique, conservation prouvee des preuves.

    Une entree (base, manifeste, archive) n'est supprimee que si son manifeste
    est structurellement valide, si l'association archive/base/manifeste est
    demontree et si chaque preuve possede un **autre support** verifie. Sinon
    l'entree entiere est conservee et motivee.
    """
    dossier = Path(directory)
    rapport: dict[str, Any] = {
        "supprimes": [],
        "a_supprimer": [],
        "conservees": [],
        "preuves_conservees": [],
        "preuves_supprimees": [],
        "anomalies": [],
        "erreurs": [],
        "etats_intermediaires": [],
        "reprises": [],
        "journaux": [],
        "durabilite": DURABILITE_JOURNAUX,
        "simulation": bool(simulation),
    }
    if keep <= 0:
        return rapport
    if simulation:
        return _rotation_interne(dossier, kind, keep, snapshot_dir, simulation, rapport)

    # Une seule rotation a la fois : le verrou est pose avant toute lecture
    # d'etat et retire dans tous les cas. Un verrou present interdit toute
    # suppression et laisse un diagnostic, sans jamais etre casse seul.
    verrou = _acquerir_verrou(dossier, rapport)
    if verrou is None:
        return rapport
    try:
        return _rotation_interne(dossier, kind, keep, snapshot_dir, simulation, rapport)
    finally:
        _relacher_verrou(verrou, rapport)


def _rotation_interne(
    dossier: Path,
    kind: str,
    keep: int,
    snapshot_dir: Path | None,
    simulation: bool,
    rapport: dict,
) -> dict:
    """Corps de la rotation : verrou deja acquis, ou simulation explicite."""
    # Reprise des residus AVANT de chercher des candidats : un manifeste
    # orphelin n'a plus de base, donc plus aucun candidat ne le designe.
    # Une simulation ne supprime jamais rien, pas meme un residu demontre.
    journaux = {} if simulation else _reprendre_residus(dossier, rapport)
    sauvegardes = sorted(dossier.glob(f"atlas_{kind}_*.db"))
    candidats = sauvegardes[:-keep] if keep < len(sauvegardes) else []
    if not candidats:
        return rapport

    archives: dict[str, dict] = {}
    for archive in sorted(dossier.glob("atlas_*_snapshots.tar.gz")):
        inventaire = inventaire_archive(archive)
        archives[archive.name] = {
            "inventaire": inventaire,
            "jeton": _jeton(archive),
            "support": _support(archive),
        }
        if not inventaire["ok"]:
            rapport["anomalies"].append(
                {
                    "archive": archive.name,
                    "motif": "archive illisible : conservee par prudence",
                    "detail": inventaire.get("erreur"),
                }
            )
        elif inventaire["ambigu"]:
            rapport["anomalies"].append(
                {
                    "archive": archive.name,
                    "motif": "archive ambigue : conservee par prudence",
                    "detail": {
                        "non_standard": inventaire["non_standard"],
                        "collisions": inventaire["collisions"],
                    },
                }
            )

    supports = supports_preuves(snapshot_dir, archives)

    for ancienne in candidats:
        manifeste = ancienne.with_suffix(".json")
        archive = ancienne.with_name(f"{ancienne.stem}_snapshots.tar.gz")
        analyse = charger_manifeste(manifeste)
        decision = _decider_entree(
            ancienne, analyse, archive, archives, supports, journaux.get(ancienne.name)
        )
        if decision.get("anomalie"):
            rapport["anomalies"].append(
                {
                    "archive": archive.name,
                    "sauvegarde": ancienne.name,
                    "motif": "archive annoncee par le manifeste mais absente du dossier",
                }
            )
        if not decision["supprimer"]:
            _conserver(
                rapport,
                ancienne,
                archive,
                decision["motif"],
                **(decision.get("detail") or {}),
            )
            continue

        if simulation:
            if archive.exists():
                rapport["a_supprimer"].append(archive.name)
            rapport["a_supprimer"].extend([ancienne.name, manifeste.name])
            continue

        _supprimer_entree(
            ancienne, manifeste, archive, decision, rapport, supports
        )

    return rapport


def _supprimer_entree(
    ancienne: Path,
    manifeste: Path,
    archive: Path,
    decision: dict,
    rapport: dict,
    supports: dict,
) -> None:
    """Supprime une entree dans un ordre qui preserve toujours l'association.

    archive -> base -> manifeste : a chaque etape, les fichiers restants
    forment encore un ensemble documente. Un echec arrete la sequence, l'etat
    intermediaire est nomme et la rotation pourra etre rejouee.
    """
    jetons = decision["jetons"]

    # R-01 : coherence de **tous** les jetons avant la premiere operation
    # destructive. Un fichier modifie entre la decision et l'action interrompt
    # l'entree entiere : rien n'est supprime.
    incoherents = [
        nom
        for nom, cible in (("base", ancienne), ("manifeste", manifeste), ("archive", archive))
        if jetons.get(nom) is not None and _jeton(cible) != jetons[nom]
    ]
    if incoherents:
        rapport["etats_intermediaires"].append(
            {
                "sauvegarde": ancienne.name,
                "archive": archive.name,
                "etape": "verification",
                "etat": "jetons incoherents",
                "jetons_modifies": incoherents,
                "suite": "aucune suppression",
            }
        )
        _conserver(
            rapport,
            ancienne,
            archive,
            "etat modifie avant suppression : entree conservee",
            jetons_modifies=incoherents,
        )
        return

    # Journal d'etat durable : il ne remplace aucune preuve, il permet
    # seulement de distinguer une interruption connue d'un residu inconnu.
    journal_chemin = chemin_journal(ancienne)
    journal: dict | None = None
    if (decision.get("archive_presente") or decision.get("journal")) and manifeste.exists():
        journal = dict(decision.get("journal") or {})
        journal.update(
            {
                "version": VERSION_JOURNAL,
                "base": ancienne.name,
                "manifeste": manifeste.name,
                "archive": archive.name,
                "sha256_base": _sha256(ancienne),
                "sha256_manifeste": _sha256(manifeste),
                "sha256_archive": decision.get("sha256_archive")
                or journal.get("sha256_archive")
                or "",
                "archive_supprimee": bool(journal.get("archive_supprimee"))
                and not archive.exists(),
                "base_supprimee": False,
            }
        )
        journal.setdefault(
            "commence_le", datetime.now(timezone.utc).isoformat(timespec="seconds")
        )
        try:
            _ecrire_journal_rotation(journal_chemin, journal)
        except OSError as exc:
            rapport["erreurs"].append(
                {"fichier": journal_chemin.name, "motif": f"{type(exc).__name__}: {exc}"}
            )
            rapport["etats_intermediaires"].append(
                {
                    "sauvegarde": ancienne.name,
                    "archive": archive.name,
                    "etape": "journal",
                    "etat": "ecriture impossible",
                    "suite": "aucune suppression",
                }
            )
            _conserver(
                rapport,
                ancienne,
                archive,
                "journal de rotation impossible : entree conservee",
            )
            return

    if decision.get("archive_presente"):
        if _jeton(archive) != jetons["archive"]:
            rapport["etats_intermediaires"].append(
                {
                    "sauvegarde": ancienne.name,
                    "archive": archive.name,
                    "etape": "archive",
                    "etat": "modifiee pendant la rotation",
                    "suite": "aucune suppression",
                }
            )
            _conserver(
                rapport,
                ancienne,
                archive,
                "archive modifiee pendant la rotation : entree conservee",
            )
            return
        if not _supprimer(archive, rapport, False):
            rapport["etats_intermediaires"].append(
                {
                    "sauvegarde": ancienne.name,
                    "archive": archive.name,
                    "etape": "archive",
                    "etat": "suppression impossible",
                    "suite": "base et manifeste conserves",
                }
            )
            _conserver(
                rapport,
                ancienne,
                archive,
                "echec de suppression de l'archive : entree entiere conservee",
                etape="archive",
            )
            return
        rapport["preuves_supprimees"].append(archive.name)
        if decision.get("support_archive"):
            _retirer_support(supports, decision["support_archive"])
        if journal is not None:
            journal["archive_supprimee"] = True
            try:
                _ecrire_journal_rotation(journal_chemin, journal)
            except OSError as exc:
                rapport["erreurs"].append(
                    {"fichier": journal_chemin.name, "motif": f"{type(exc).__name__}: {exc}"}
                )
                # Sans journal durable, l'etat devient ambigu : on n'avance pas.
                rapport["etats_intermediaires"].append(
                    {
                        "sauvegarde": ancienne.name,
                        "archive": archive.name,
                        "etape": "journal",
                        "etat": "mise a jour durable impossible apres suppression de l'archive",
                        "suite": "base et manifeste conserves",
                    }
                )
                _conserver(
                    rapport,
                    ancienne,
                    archive,
                    "journal non mis a jour apres suppression de l'archive : base et manifeste conserves",
                    etape="journal",
                )
                return

    if _jeton(ancienne) != jetons["base"]:
        rapport["etats_intermediaires"].append(
            {
                "sauvegarde": ancienne.name,
                "archive": archive.name,
                "etape": "base",
                "etat": "modifiee pendant la rotation",
                "suite": "base et manifeste conserves",
            }
        )
        _conserver(
            rapport,
            ancienne,
            archive,
            "instantane modifie pendant la rotation : entree conservee",
            etape="base",
        )
        return
    if not _supprimer(ancienne, rapport, False):
        rapport["etats_intermediaires"].append(
            {
                "sauvegarde": ancienne.name,
                "archive": archive.name,
                "etape": "base",
                "etat": "suppression impossible",
                "suite": "manifeste conserve pour documenter le residu",
            }
        )
        _conserver(
            rapport,
            ancienne,
            archive,
            "echec de suppression de la base : manifeste conserve",
            etape="base",
        )
        return

    if journal is not None:
        journal["base_supprimee"] = True
        try:
            _ecrire_journal_rotation(journal_chemin, journal)
        except OSError as exc:
            rapport["erreurs"].append(
                {"fichier": journal_chemin.name, "motif": f"{type(exc).__name__}: {exc}"}
            )
            rapport["etats_intermediaires"].append(
                {
                    "sauvegarde": ancienne.name,
                    "archive": archive.name,
                    "etape": "journal",
                    "etat": "mise a jour durable impossible apres suppression de la base",
                    "suite": "manifeste conserve",
                }
            )
            rapport["anomalies"].append(
                {
                    "fichier": journal_chemin.name,
                    "motif": "journal non mis a jour apres suppression de la base : manifeste conserve",
                }
            )
            return

    # R-01 : le manifeste est le dernier fichier detruit ; son jeton est
    # reverifie immediatement avant l'appel.
    if manifeste.exists() and _jeton(manifeste) != jetons["manifeste"]:
        rapport["etats_intermediaires"].append(
            {
                "sauvegarde": ancienne.name,
                "archive": archive.name,
                "etape": "manifeste",
                "etat": "modifie pendant la rotation",
                "suite": "manifeste conserve ; reprise manuelle requise",
            }
        )
        rapport["anomalies"].append(
            {
                "fichier": manifeste.name,
                "motif": "manifeste modifie avant suppression : conserve, origine non demontrable",
            }
        )
        return

    if manifeste.exists() and not _supprimer(manifeste, rapport, False):
        rapport["etats_intermediaires"].append(
            {
                "sauvegarde": ancienne.name,
                "archive": archive.name,
                "etape": "manifeste",
                "etat": "suppression impossible",
                "suite": "manifeste orphelin, signale pour investigation",
            }
        )
        rapport["anomalies"].append(
            {
                "fichier": manifeste.name,
                "motif": "manifeste orphelin apres suppression de l'archive et de la base",
            }
        )
        return

    if journal is not None:
        _effacer_journal(journal_chemin, rapport)


# ---------------------------------------------------------------------------
# verification d'un manifeste
# ---------------------------------------------------------------------------
def _controles_sqlite(db_path: Path) -> dict:
    connection = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign = connection.execute("PRAGMA foreign_key_check").fetchall()
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {
            table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }
        return {"integrity_check": integrity, "foreign_key_violations": len(foreign), "tables": counts}
    finally:
        connection.close()


def restauration_autorisee(verdict: dict) -> bool:
    """Seule une conformite **complete** autorise une restauration (MAN-04).

    ``ok`` signifie « aucun controle demontrable n'a echoue » : une conformite
    partielle le laisse a vrai, et ne doit donc jamais servir d'autorisation.
    """
    return bool(verdict) and verdict.get("conformite") == "complete" and not verdict.get("erreurs")


def verifier_manifeste(
    manifeste: dict,
    db_path: Path | None = None,
    *,
    racine_code: Path | None = None,
) -> dict:
    """Verifie un manifeste sans jamais transformer un champ absent en succes.

    Chaque controle porte ``demontrable`` : un champ absent du manifeste donne
    ``demontrable=False`` et contribue a une conformite **partielle**, jamais a
    une conformite complete. C'est la difference entre « rien a signaler » et
    « rien n'a pu etre verifie ».
    """
    controles: dict[str, dict] = {}
    non_demontrables: list[str] = []

    def enregistrer(nom: str, demontrable: bool, conforme: bool | None, detail: Any = None) -> None:
        controles[nom] = {
            "demontrable": bool(demontrable),
            "conforme": (bool(conforme) if demontrable else None),
            "detail": detail,
        }
        if not demontrable:
            non_demontrables.append(nom)

    if not isinstance(manifeste, dict):
        return {
            "manifeste_version": None,
            "conformite": "echouee",
            "conformite_complete": False,
            "restauration_autorisee": False,
            "controles": {},
            "non_demontrables": ["manifeste"],
            "erreurs": ["manifeste illisible ou de type inattendu"],
            "limites": list(LIMITES_VERIFICATION),
        }

    version = manifeste.get("manifeste_version")
    enregistrer(
        "version_manifeste",
        version is not None,
        (version in MANIFESTE_VERSIONS_SUPPORTEES) if version is not None else None,
        version,
    )

    analyse = analyser_manifeste(manifeste)
    if version == 2:
        enregistrer(
            "structure_v2",
            True,
            analyse["etat"] == "valide",
            analyse["motifs"] or "champs obligatoires presents et correctement types",
        )
    else:
        enregistrer("structure_v2", False, None, f"format {analyse['etat']}")

    chemin_db = Path(db_path) if db_path is not None else None
    existe = chemin_db is not None and chemin_db.is_file()
    enregistrer("fichier_present", True, existe, str(chemin_db) if chemin_db else None)

    nom_attendu = manifeste.get("fichier")
    if nom_attendu is not None and chemin_db is not None:
        enregistrer("nom_fichier", True, nom_attendu == chemin_db.name, nom_attendu)
    else:
        enregistrer("nom_fichier", False, None, "champ 'fichier' absent")

    attendu = manifeste.get("sha256")
    enregistrer("empreinte_fichier", bool(attendu) and existe, None, attendu)
    if attendu and existe:
        calcule = _sha256(chemin_db)
        controles["empreinte_fichier"]["conforme"] = calcule == attendu
        controles["empreinte_fichier"]["detail"] = {"attendu": attendu, "calcule": calcule}

    taille_attendue = manifeste.get("taille_octets")
    if taille_attendue is not None and existe:
        reelle = chemin_db.stat().st_size
        enregistrer(
            "taille_fichier",
            True,
            taille_attendue == reelle,
            {"attendu": taille_attendue, "calcule": reelle},
        )
    else:
        enregistrer("taille_fichier", False, None, "taille_octets absent ou fichier absent")

    sqlite_state = _controles_sqlite(chemin_db) if existe else None
    if sqlite_state is not None:
        enregistrer(
            "integrite",
            True,
            sqlite_state["integrity_check"] == "ok",
            sqlite_state["integrity_check"],
        )
        enregistrer(
            "cles_etrangeres",
            True,
            sqlite_state["foreign_key_violations"] == 0,
            sqlite_state["foreign_key_violations"],
        )
        comptages = manifeste.get("tables")
        if isinstance(comptages, dict) and comptages:
            attendues = set(comptages)
            reelles = set(sqlite_state["tables"])
            ecarts: dict[str, dict] = {}
            for table in sorted(attendues | reelles):
                if table not in reelles:
                    ecarts[table] = {
                        "attendu": comptages[table],
                        "obtenu": None,
                        "motif": "table declaree absente de la base",
                    }
                elif table not in attendues:
                    ecarts[table] = {
                        "attendu": None,
                        "obtenu": sqlite_state["tables"][table],
                        "motif": "table presente non declaree",
                    }
                elif sqlite_state["tables"][table] != comptages[table]:
                    ecarts[table] = {
                        "attendu": comptages[table],
                        "obtenu": sqlite_state["tables"][table],
                    }
            enregistrer("comptages", True, not ecarts, ecarts or len(comptages))
        elif isinstance(comptages, dict):
            enregistrer("comptages", True, False, "aucun comptage declare : exhaustivite non verifiable")
        else:
            enregistrer("comptages", False, None)

        schema_attendu = manifeste.get("schema_digest")
        if schema_attendu:
            schema_calcule = _database_schema_digest(chemin_db)
            enregistrer(
                "schema", True, schema_calcule == schema_attendu,
                {"attendu": schema_attendu, "calcule": schema_calcule},
            )
        else:
            enregistrer("schema", False, None, "schema_digest absent (manifeste v1)")

        fidelite_attendue = manifeste.get("fidelite_v3")
        if fidelite_attendue:
            fidelite_calculee = _database_fidelite_digest(chemin_db)
            enregistrer(
                "fidelite",
                True,
                fidelite_calculee == fidelite_attendue,
                {"attendu": fidelite_attendue, "calcule": fidelite_calculee},
            )
        else:
            enregistrer("fidelite", False, None, "fidelite_v3 absent")

        digest_attendu = manifeste.get("digest")
        if digest_attendu:
            digest_calcule = _database_digest(chemin_db)
            enregistrer(
                "contenu_v2",
                True,
                digest_calcule == digest_attendu,
                {"attendu": digest_attendu, "calcule": digest_calcule},
            )
        else:
            enregistrer("contenu_v2", False, None, "digest absent")
    else:
        for nom in (
            "integrite",
            "cles_etrangeres",
            "comptages",
            "schema",
            "fidelite",
            "contenu_v2",
        ):
            enregistrer(nom, False, None, "fichier de sauvegarde absent")

    code = manifeste.get("code")
    if code and racine_code is not None:
        resultat = verifier_identite_code(code, racine_code)
        enregistrer("code", resultat.get("demontrable", False), resultat.get("identique"), resultat)
    elif code:
        enregistrer("code", False, None, "racine de code non fournie")
    else:
        enregistrer("code", False, None, "identite de code absente (manifeste v1)")

    snapshots = manifeste.get("snapshots")
    preuves = snapshots if isinstance(snapshots, dict) else manifeste.get("preuves")
    if isinstance(preuves, dict) and preuves:
        if chemin_db is None:
            enregistrer("preuves", False, None, "chemin de sauvegarde inconnu")
        else:
            archive = chemin_db.with_name(f"{chemin_db.stem}_snapshots.tar.gz")
            if not archive.is_file():
                enregistrer("preuves", True, False, f"archive annoncee absente : {archive.name}")
            else:
                conforme = True
                calcule = _sha256(archive)
                detail: Any = {
                    "sha256_attendu": preuves.get("sha256"),
                    "sha256_calcule": calcule,
                }
                if calcule != preuves.get("sha256"):
                    conforme = False
                reel = inventaire_archive(archive)
                if not reel["ok"]:
                    detail["inventaire_illisible"] = reel.get("erreur")
                    conforme = False
                elif reel.get("ambigu"):
                    detail["inventaire_ambigu"] = {
                        "non_standard": reel.get("non_standard"),
                        "collisions": reel.get("collisions"),
                    }
                    conforme = False
                elif "inventaire" not in preuves:
                    enregistrer(
                        "inventaire_preuves",
                        True,
                        False,
                        "inventaire absent : les preuves annoncees ne sont pas verifiables",
                    )
                    conforme = False
                else:
                    comparaison = comparer_inventaires(preuves.get("inventaire"), reel)
                    detail["ecarts_inventaire"] = comparaison["ecarts"][:10]
                    enregistrer(
                        "inventaire_preuves",
                        True,
                        comparaison["conforme"],
                        {
                            "membres": reel["fichiers"],
                            "uniques": reel["uniques"],
                            "ecarts": comparaison["ecarts"][:10],
                        },
                    )
                    conforme = conforme and comparaison["conforme"]
                if "inventaire_preuves" not in controles:
                    enregistrer(
                        "inventaire_preuves",
                        True,
                        False,
                        "inventaire non verifiable (archive illisible ou ambigue)",
                    )
                enregistrer("preuves", True, conforme, detail)
    elif isinstance(snapshots, dict) or version == 2:
        # Aucune preuve annoncee : ce n'est un succes que si le manifeste le dit.
        enregistrer("preuves", True, True, "aucune preuve annoncee (snapshots nul)")
    else:
        enregistrer("preuves", False, None, "aucune preuve decrite dans le manifeste")

    erreurs = [
        nom
        for nom, controle in controles.items()
        if controle["demontrable"] and controle["conforme"] is False
    ]
    if erreurs:
        conformite = "echouee"
    elif non_demontrables:
        conformite = "partielle"
    else:
        conformite = "complete"

    return {
        "manifeste_version": version,
        "conformite": conformite,
        # ``ok`` reste le verdict des controles de contenu : une conformite
        # partielle n'est pas un echec, mais elle n'est jamais presentee comme
        # complete. Elle n'autorise ni restauration ni operation l'exigeant.
        "ok": conformite in ("complete", "partielle"),
        "conformite_complete": conformite == "complete",
        "restauration_autorisee": conformite == "complete" and not erreurs,
        "controles": controles,
        "non_demontrables": non_demontrables,
        "erreurs": erreurs,
        "limites": list(LIMITES_VERIFICATION),
    }
