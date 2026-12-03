"""Pilotage historique : analyse des 50 dossiers PROD10 sans integration.

Le module ne lit la base qu'en lecture seule et ne modifie aucun dossier. Il
distingue :

* l'objet de catalogue, ancre par ``JCAT`` et une ligne GCAT ;
* le lancement, ancre par le groupe ``AAAA-NNN`` ;
* la mission, qui reste une *proposition* documentaire ;
* le composant eventuel et le regroupement multi-objets.

Une ligne peut etre validee en lot seulement pour son identite d'objet
``JCAT`` et sa date brute : la mission, la categorie Atlas et la COSPAR restent
des propositions a revoir. Aucun lot n'est presente comme une revue humaine.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from atlas.text import normalize_name, slugify

PILOT_PATH = Path("tmp_validation/freebuff/PROD10/sorties/PILOTE_50.csv")
PSATCAT_PATH = Path(
    "tmp_validation/freebuff/PROD09/EXECUTION-2026-11-27/preuves/bruts/"
    "102783bb0a2ab8f98fa6189edbbc54df3a4a60a00429aa2a2adf43dcbb588371.bin"
)

COMPONENT_PATTERNS = (
    "upper stage", "etage superieur", "booster", "fusee auxiliaire", "akm",
    "payload adapter", "adaptateur charge", "dispenser", "systeme de deploiement",
    "fairing", "coiffe", "mass simulator", "simulateur de masse", "dummy",
    "structural test", "test structure", "boilerplate", "ballast", "tank",
    "reservoir", "nozzle", "tuyere", "motor", "moteur", "cable", "cable harness",
    "pallet", "support structure", "container", "conteneur", "cover", "shield",
    "bouclier", "subsatellite deployment", "deployable", "deploye",
)
BRACKET_RE = re.compile(r"^\s*[\[(].*[\])]\s*$")


def _read_pilot(path: Path = PILOT_PATH) -> list[dict]:
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return [dict(row) for row in csv.DictReader(stream)]


def _db_index(db_path: Path) -> dict:
    con = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        missions = [dict(row) for row in con.execute(
            "select id, slug, name, official_name, acronym, launch_actual_at from missions"
        )]
        objects = [dict(row) for row in con.execute(
            "select id, slug, name, cospar_id, norad_id, launch_date, mission_id, launch_id from space_objects"
        )]
        launches = [dict(row) for row in con.execute(
            "select id, slug, name, designator, external_id, launch_datetime_utc, mission_id from launches"
        )]
    finally:
        con.close()
    for collection in (missions, objects, launches):
        for row in collection:
            row["_labels"] = {
                normalize_name(value)
                for value in (row.get("name"), row.get("official_name"), row.get("acronym"))
                if value
            }
    return {"missions": missions, "objects": objects, "launches": launches}


def _neutral_notices(root: Path) -> dict[str, dict]:
    path = root / "tmp_validation" / "codex" / "C007" / "DOSSIERS_NEUTRES_GPT004A.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    result: dict[str, dict] = {}
    for dossier in payload.get("dossiers", []):
        candidate_id = dossier.get("candidate_id")
        notice = dossier.get("notice_v1") or {}
        if candidate_id:
            result[candidate_id] = {
                "nom": notice.get("nom") or notice.get("designation"),
                "date": notice.get("date"),
                "lancement": notice.get("lancement"),
                "identifiant_externe": notice.get("identifiant_externe"),
            }
    return result


def _experimental_corpora(root: Path) -> list[dict]:
    """Charge uniquement les corpus experimentaux BENCH-01..04 et C008.

    Aucun fichier GPT-004B n'est ouvert. Les notices BENCH-01 sont resolues
    dans le corpus neutre C007, sans modifier ce corpus.
    """
    root = Path(root)
    entries: list[dict] = []
    for name, rel in (
        ("BENCH02", "tmp_validation/freebuff/GPT004A_BENCH02/SELECTION_BENCH02.csv"),
        ("BENCH03", "tmp_validation/freebuff/BENCH03/SELECTION_BENCH03.csv"),
        ("BENCH04", "tmp_validation/freebuff/BENCH04/SELECTION_BENCH04.csv"),
    ):
        path = root / rel
        if not path.exists():
            continue
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                entries.append({"corpus": name, **row})
    notices = _neutral_notices(root)
    bench01 = root / "tmp_validation/freebuff/GPT004A_EXPLOITATION/LOT_PILOTE_20.json"
    if bench01.exists():
        payload = json.loads(bench01.read_text(encoding="utf-8"))
        for dossier in payload.get("dossiers", []):
            candidate_id = dossier.get("candidate_id")
            notice = notices.get(candidate_id, {})
            entries.append(
                {
                    "corpus": "BENCH01",
                    "candidate_id": candidate_id,
                    "nom": notice.get("nom"),
                    "date": notice.get("date"),
                    "lancement": notice.get("lancement"),
                    "identifiant_externe": notice.get("identifiant_externe"),
                }
            )
    c008 = root / "tmp_validation/freebuff/C008_REPRISE/CORPUS_PILOTE_C008.json"
    if c008.exists():
        for dossier in json.loads(c008.read_text(encoding="utf-8")):
            entries.append(
                {
                    "corpus": "C008",
                    "candidate_id": dossier.get("id"),
                    "nom": dossier.get("designation"),
                    "lancement": (dossier.get("lancements") or [None])[0],
                    "identifiant_externe": (dossier.get("objets") or [None])[0],
                }
            )
    return entries


def _db_matches(row: dict, index: dict) -> dict:
    name = normalize_name(row.get("nom", ""))
    piece = (row.get("piece") or "").strip()
    group = (row.get("groupe_lancement") or "").strip()
    date = (row.get("date_iso") or "").strip()
    objects_cospar = [
        item for item in index["objects"] if piece and (item.get("cospar_id") or "") == piece
    ]
    objects_name = [
        item for item in index["objects"] if name and name in item["_labels"]
    ]
    missions_name = [
        item for item in index["missions"] if name and name in item["_labels"]
    ]
    launches = [
        item for item in index["launches"] if group and (item.get("designator") or "") == group
    ]
    date_name = [
        item for item in index["objects"] if name and name in item["_labels"]
        and (item.get("launch_date") or "") == date
    ]
    return {
        "objet_cospar_candidat_egal_bdd": [
            {"id": item["id"], "slug": item["slug"], "cospar_id": item["cospar_id"]}
            for item in objects_cospar
        ],
        "objet_nom_exact": [
            {"id": item["id"], "slug": item["slug"], "cospar_id": item["cospar_id"]}
            for item in objects_name
        ],
        "mission_nom_exact": [
            {"id": item["id"], "slug": item["slug"], "launch_actual_at": item["launch_actual_at"]}
            for item in missions_name
        ],
        "lancement_designateur_exact": [
            {"id": item["id"], "slug": item["slug"], "designator": item["designator"]}
            for item in launches
        ],
        "objet_nom_date_exact": [
            {"id": item["id"], "slug": item["slug"]}
            for item in date_name
        ],
        "statut": "aucun" if not (objects_cospar or objects_name or missions_name or launches) else "partiel",
    }


def _corpus_matches(row: dict, entries: list[dict]) -> list[dict]:
    name = normalize_name(row.get("nom", ""))
    group = (row.get("groupe_lancement") or "").strip()
    date = (row.get("date_iso") or "").strip()
    jcat = (row.get("jcat") or "").strip()
    matches: list[dict] = []
    for entry in entries:
        entry_name = normalize_name(entry.get("nom") or entry.get("designation") or "")
        reasons: list[str] = []
        if name and entry_name and name == entry_name:
            reasons.append("nom")
        if group and (entry.get("lancement") or "").strip() == group:
            reasons.append("lancement")
        external = str(entry.get("identifiant_externe") or "")
        if jcat and jcat in external:
            reasons.append("identifiant_externe")
        if date and (entry.get("date") or "") == date:
            reasons.append("date")
        if reasons:
            matches.append(
                {
                    "corpus": entry.get("corpus"),
                    "candidate_id": entry.get("candidate_id"),
                    "raisons": reasons,
                    "nom": entry.get("nom"),
                    "lancement": entry.get("lancement"),
                    "date": entry.get("date"),
                    "date_identique": bool(date and entry.get("date") == date),
                }
            )
    return matches


def _component_probable(row: dict) -> bool:
    text = " ".join(
        str(row.get(key) or "")
        for key in ("nom", "programme_gcat", "categorie_gcat")
    ).casefold()
    return any(pattern in text for pattern in COMPONENT_PATTERNS)


def _decade(row: dict) -> str:
    year = (row.get("date_iso") or "0000")[:4]
    try:
        return f"{int(year) // 10 * 10}s"
    except ValueError:
        return "inconnue"


def _is_bracket_name(name: str) -> bool:
    return bool(BRACKET_RE.match(name or ""))


def _lot_id(key: str) -> str:
    return "LOT-P11-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]


def _batch_and_exception(row: dict, db: dict, corpus: list[dict], duplicate_names: set[str]) -> dict:
    reasons: list[str] = []
    name = row.get("nom") or ""
    if row.get("mission_candidate") != "probable":
        reasons.append("mission_" + str(row.get("mission_candidate") or "inconnue"))
    if str(row.get("composant_probable")).lower() == "true":
        reasons.append("composant_probable")
    if _component_probable(row):
        reasons.append("composant_lexical")
    if int(row.get("taille_groupe") or 0) != 1:
        reasons.append("groupe_multi_objets")
    if _is_bracket_name(name):
        reasons.append("nom_entre_crochets")
    if (row.get("precision_date") or "") != "jour":
        reasons.append("date_non_jour")
    if (row.get("cospar_statut") or "") != "candidate_format_valide_non_confirmee":
        reasons.append("cospar_non_candidate")
    if normalize_name(name) in duplicate_names:
        reasons.append("nom_duplique_pilote")
    if db["statut"] != "aucun":
        reasons.append("recouvrement_bdd")
    if corpus:
        reasons.append("recouvrement_corpus")
    simple = not reasons
    return {
        "mode": "lot_simple" if simple else "individuel",
        "lot_id": None,
        "raisons": reasons,
        "revue_humaine_effectuee": False,
        "statut": "a_valider",
    }


def _citations(row: dict) -> list[dict]:
    return [
        {
            "source": "GCAT psatcat PROD09 (preuve scellee)",
            "chemin": PSATCAT_PATH.as_posix(),
            "jcat": row.get("jcat"),
            "champs": {
                "JCAT": row.get("jcat"),
                "Piece": row.get("piece"),
                "Name": row.get("nom"),
                "LDate": row.get("date_brute"),
                "Program": row.get("programme_gcat"),
                "Category": row.get("categorie_gcat"),
            },
            "valeur_brute": row.get("date_brute"),
            "precision": row.get("precision_date"),
            "incertitude": "COSPAR candidate non validee" if row.get("cospar_statut") else "non renseignee",
        }
    ]


def _proposal(row: dict, db: dict, corpus: list[dict], batch: dict) -> dict:
    name = (row.get("nom") or "").strip()
    slug = slugify(name)
    mission_status = row.get("mission_candidate")
    is_cluster = int(row.get("taille_groupe") or 0) > 1
    entities: dict[str, Any] = {
        "objet_spatial": {
            "nom_brut": name,
            "nom_propose": name.strip("[] "),
            "slug_propose": f"objet-{slug}",
            "jcat": row.get("jcat"),
            "cospar_candidate": row.get("piece"),
            "cospar_statut": row.get("cospar_statut"),
            "date_lancement": row.get("date_iso"),
            "precision_date": row.get("precision_date"),
            "confiance": "C",
            "a_valider": True,
        },
        "lancement": {
            "designateur_propose": row.get("groupe_lancement"),
            "date_lancement": row.get("date_iso"),
            "vehicule": None,
            "site": None,
            "statut": "inconnu",
            "confiance": "C",
            "a_valider": True,
        },
        "mission": (
            {
                "nom_propose": name.strip("[] "),
                "slug_propose": slug,
                "categorie_gcat": row.get("categorie_gcat"),
                "programme_gcat": row.get("programme_gcat"),
                "date_lancement_proposee": row.get("date_iso"),
                "statut_propose": "inconnu",
                "confiance": "C",
                "a_valider": True,
                "motif": "mission candidate probable ; identite et statut a documenter",
            }
            if mission_status == "probable"
            else None
        ),
        "composant": (
            {"nom_brut": name, "raison": "filtre lexical", "a_valider": True}
            if _component_probable(row)
            else None
        ),
        "regroupement": (
            {
                "designateur": row.get("groupe_lancement"),
                "taille": int(row.get("taille_groupe") or 0),
                "regle": "ne jamais fusionner les objets du groupe",
            }
            if is_cluster
            else None
        ),
    }
    return {
        "jcat": row.get("jcat"),
        "rang": int(row.get("rang") or 0),
        "nom_catalogue": name,
        "date_iso": row.get("date_iso"),
        "date_brute": row.get("date_brute"),
        "piece": row.get("piece"),
        "cospar": {
            "statut": row.get("cospar_statut"),
            "annee_coherente": str(row.get("cospar_annee_coherente")).lower() == "true",
            "regle": "candidate de format et d'annee ; jamais une preuve d'identite",
        },
        "entites": entities,
        "recouvrement": {"bdd": db, "corpus_experimentaux": corpus},
        "validation": batch,
        "citations": _citations(row),
        "incertitudes": [
            "aucune correspondance exacte en base" if db["statut"] == "aucun" else "recouvrement BDD a examiner",
            "COSPAR candidate non validee" if row.get("cospar_statut") else "COSPAR non candidate",
            "mission proposee, non confirmee" if mission_status == "probable" else "mission non etablie",
        ],
        "champs_absents_de_la_source": ["masse", "NORAD", "statut", "operateur"],
        "aucune_integration": True,
    }


def analyze_pilot(
    *,
    pilot_path: Path = PILOT_PATH,
    db_path: Path = Path("data/atlas.db"),
    root: Path = Path("."),
) -> dict:
    started = time.perf_counter()
    rows = _read_pilot(pilot_path)
    index = _db_index(db_path)
    entries = _experimental_corpora(root)
    name_counts = Counter(normalize_name(row.get("nom") or "") for row in rows)
    duplicates = {name for name, count in name_counts.items() if count > 1}
    proposals: list[dict] = []
    lots: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        db = _db_matches(row, index)
        corpus = _corpus_matches(row, entries)
        batch = _batch_and_exception(row, db, corpus, duplicates)
        proposal = _proposal(row, db, corpus, batch)
        if batch["mode"] == "lot_simple":
            lot_key = f"{_decade(row)}|{row.get('categorie_gcat') or 'inconnue'}"
            lot_id = _lot_id(lot_key)
            batch["lot_id"] = lot_id
            proposal["validation"]["lot_id"] = lot_id
            lots[lot_id].append(row["jcat"])
        proposals.append(proposal)
    elapsed = round(time.perf_counter() - started, 6)
    simple = [item for item in proposals if item["validation"]["mode"] == "lot_simple"]
    exceptions = [item for item in proposals if item["validation"]["mode"] == "individuel"]
    return {
        "format": "atlas/prod11/pilot/1",
        "date": "2026-11-27",
        "source": {
            "pilot": pilot_path.as_posix(),
            "database": db_path.as_posix(),
            "psatcat": PSATCAT_PATH.as_posix(),
            "corpus_experimentaux": ["BENCH01", "BENCH02", "BENCH03", "BENCH04", "C008"],
        },
        "mesures": {
            "dossiers": len(proposals),
            "traitement_automatique_s": elapsed,
            "traitement_automatique_moyen_ms": round(elapsed / max(1, len(proposals)) * 1000, 3),
            "revue_assistee_agent_s": elapsed,
            "revue_humaine_s": None,
            "revue_humaine_effectuee": False,
            "note_duree": "duree reelle du calcul automatique ; aucune revue humaine chronometree",
        },
        "lots_simples": {
            "nombre": len({item['validation']['lot_id'] for item in simple}),
            "dossiers": len(simple),
            "regle": "objet JCAT + date au jour + groupe singleton + aucun recouvrement + mission probable",
            "avertissement": "un lot est une file de revue, pas une validation humaine",
        },
        "exceptions": {
            "nombre": len(exceptions),
            "raisons": dict(Counter(reason for item in exceptions for reason in item["validation"]["raisons"])),
        },
        "propositions": proposals,
    }


def build_review_batches(result: dict) -> dict:
    """Prepare les lots de revue sans executer de revue humaine.

    Chaque case du lot verifie des invariants mecaniques (citation, date au
    jour, absence de promotion COSPAR, absence d'integration). Le statut reste
    ``a_revoir`` : ces contrôles ne sont pas une validation scientifique.
    """
    lots: dict[str, list[dict]] = defaultdict(list)
    for item in result["propositions"]:
        lot_id = item["validation"].get("lot_id")
        if lot_id:
            lots[lot_id].append(item)
    batches = []
    for lot_id, items in sorted(lots.items()):
        checks = {
            "citation_presente": all(bool(item["citations"]) for item in items),
            "date_au_jour": all(item["date_iso"] for item in items),
            "cospar_non_promue": all(
                item["entites"]["objet_spatial"].get("cospar_candidate")
                and not item["entites"]["objet_spatial"].get("cospar_id")
                for item in items
            ),
            "aucune_integration": all(item["aucune_integration"] for item in items),
            "mission_non_confirmee": all(
                not item["entites"]["mission"] or item["entites"]["mission"]["a_valider"]
                for item in items
            ),
        }
        batches.append(
            {
                "lot_id": lot_id,
                "dossiers": len(items),
                "jcats": [item["jcat"] for item in items],
                "controles": checks,
                "statut": "a_revoir" if all(checks.values()) else "a_arbitrer",
                "revue_humaine_effectuee": False,
            }
        )
    return {
        "format": "atlas/prod11/revue_lots/1",
        "lots": batches,
        "avertissement": "dossier de revue assistee ; aucune revue humaine effectuee",
        "revue_humaine_effectuee": False,
    }


def write_outputs(result: dict, out_dir: Path) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "PILOTE_50_PROPOSITIONS.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    fields = [
        "jcat", "rang", "nom_catalogue", "date_iso", "piece", "cospar_statut",
        "mission_mode", "lot_id", "raisons", "recouvrement_bdd", "recouvrement_corpus",
    ]
    with (out_dir / "PILOTE_50_PROPOSITIONS.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for item in result["propositions"]:
            writer.writerow(
                {
                    "jcat": item["jcat"],
                    "rang": item["rang"],
                    "nom_catalogue": item["nom_catalogue"],
                    "date_iso": item["date_iso"],
                    "piece": item["piece"],
                    "cospar_statut": item["cospar"]["statut"],
                    "mission_mode": item["validation"]["mode"],
                    "lot_id": item["validation"].get("lot_id") or "",
                    "raisons": "|".join(item["validation"]["raisons"]),
                    "recouvrement_bdd": item["recouvrement"]["bdd"]["statut"],
                    "recouvrement_corpus": "|".join(
                        match["corpus"] for match in item["recouvrement"]["corpus_experimentaux"]
                    ),
                }
            )
    with (out_dir / "LOTS_REVUE_SIMPLE.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["lot_id", "jcat", "nom_catalogue", "date_iso"])
        writer.writeheader()
        for item in result["propositions"]:
            if item["validation"]["mode"] == "lot_simple":
                writer.writerow(
                    {
                        "lot_id": item["validation"]["lot_id"],
                        "jcat": item["jcat"],
                        "nom_catalogue": item["nom_catalogue"],
                        "date_iso": item["date_iso"],
                    }
                )
    with (out_dir / "EXCEPTIONS_INDIVIDUELLES.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["jcat", "nom_catalogue", "raisons"])
        writer.writeheader()
        for item in result["propositions"]:
            if item["validation"]["mode"] == "individuel":
                writer.writerow(
                    {
                        "jcat": item["jcat"],
                        "nom_catalogue": item["nom_catalogue"],
                        "raisons": "|".join(item["validation"]["raisons"]),
                    }
                )
    review = build_review_batches(result)
    (out_dir / "REVUE_LOTS.json").write_text(
        json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with (out_dir / "REVUE_LOTS.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=["lot_id", "dossiers", "statut", "revue_humaine_effectuee", "controles"],
        )
        writer.writeheader()
        for batch in review["lots"]:
            writer.writerow(
                {
                    "lot_id": batch["lot_id"],
                    "dossiers": batch["dossiers"],
                    "statut": batch["statut"],
                    "revue_humaine_effectuee": batch["revue_humaine_effectuee"],
                    "controles": "|".join(
                        f"{key}={str(value).lower()}" for key, value in batch["controles"].items()
                    ),
                }
            )
    return {
        "json": str(out_dir / "PILOTE_50_PROPOSITIONS.json"),
        "csv": str(out_dir / "PILOTE_50_PROPOSITIONS.csv"),
        "lots": str(out_dir / "LOTS_REVUE_SIMPLE.csv"),
        "exceptions": str(out_dir / "EXCEPTIONS_INDIVIDUELLES.csv"),
        "revue_lots": str(out_dir / "REVUE_LOTS.json"),
        "revue_lots_csv": str(out_dir / "REVUE_LOTS.csv"),
    }
