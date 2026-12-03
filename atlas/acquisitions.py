"""Acquisitions documentaires : plans bornes, execution sous budget.

Le module ne declenche **aucune** emission HTTP par lui-meme. Il decrit les six
acquisitions preparees en PROD11 avec leur URL, leurs champs cibles, leurs
volumes et leur budget ; l'execution exige un transport injecte et un plafond
d'emissions explicite.

Une acquisition reussie n'est pas une proposition : les documents sont stockes
avec leur empreinte, puis un extracteur dedie produit des propositions citees.
Aucune fonction n'ecrit dans ``data/atlas.db``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.autocomplete import Evidence, evaluate_field, normalize_historical_designator
from atlas.audit.psatcat import launch_prefix, parse_gcat_date, parse_psatcat
from atlas.journal import EtatCorrompu, JournalCorrompu, append_jsonl, load_json_object, read_jsonl
from atlas.models import Mission, SpaceObject
from atlas.text import normalize_name

NSSDCA_TEMPLATE = "https://nssdc.gsfc.nasa.gov/nmc/spacecraft/display.action?id={nmc_id}"
SATCAT_URL = "https://celestrak.org/pub/satcat.csv"
GCAT_PSATCAT_URL = "https://planet4589.org/space/gcat/tsv/cat/psatcat.tsv"
NSSDCA_CHRONOLOGY_URL = "https://nssdc.gsfc.nasa.gov/planetary/chronology.html"

#: Les six couples entite/champ prepares en PROD11, avec une cible concrete.
ACQUISITION_SPECS: tuple[dict, ...] = (
    {
        "id": "ACQ-01",
        "entity_type": "space_object",
        "field_name": "norad_id",
        "missing_observed": 78,
        "applicable_observed": 76,
        "source": {
            "title": "CelesTrak SATCAT",
            "organisation": "CelesTrak",
            "level": "B",
            "url": SATCAT_URL,
        },
        "urls": [SATCAT_URL],
        "methode": "GET unique, CSV, catalogue terrestre complet",
        "volume_entites": 78,
        "volume_estime_octets": 9_000_000,
        "emissions_max": 1,
        "extraction": "NORAD_CAT_ID par OBJECT_ID (COSPAR) exact, sinon nom exact",
        "limite": "aucun appariement par ressemblance ; un homonyme reste ambigu",
    },
    {
        "id": "ACQ-02",
        "entity_type": "space_object",
        "field_name": "cospar_id",
        "missing_observed": 10,
        "applicable_observed": 8,
        "source": {
            "title": "CelesTrak SATCAT + fiches NSSDCA des atterrisseurs",
            "organisation": "CelesTrak / NASA NSSDCA",
            "level": "B",
            "url": SATCAT_URL,
        },
        "urls": [SATCAT_URL, NSSDCA_TEMPLATE.format(nmc_id="LUNAR-A")],
        "methode": "SATCAT deja acquise par ACQ-01 ; 3 fiches NSSDCA pour les objets non terrestres",
        "volume_entites": 10,
        "volume_estime_octets": 600_000,
        "emissions_max": 3,
        "extraction": "OBJECT_ID exact ; aucune promotion d'un format ou d'une annee",
        "limite": "2 objets suborbitaux declares non applicables ; 5 propositions locales deja produites",
    },
    {
        "id": "ACQ-03",
        "entity_type": "mission",
        "field_name": "launch_actual_at",
        "missing_observed": 23,
        "applicable_observed": 22,
        "source": {
            "title": "GCAT psatcat + chronologie NSSDCA",
            "organisation": "Jonathan McDowell / NASA NSSDCA",
            "level": "A",
            "url": GCAT_PSATCAT_URL,
        },
        "urls": [GCAT_PSATCAT_URL, NSSDCA_CHRONOLOGY_URL],
        "methode": "GET conditionnel psatcat + une page de chronologie",
        "volume_entites": 23,
        "volume_estime_octets": 3_000_000,
        "emissions_max": 2,
        "extraction": "date de vol par groupe AAAA-NNN ; un essai au sol est exclu",
        "limite": "Pioneer P-1 n'a qu'un essai au sol : date non applicable, pas manquante",
    },
    {
        "id": "ACQ-04",
        "entity_type": "space_object",
        "field_name": "mass_kg",
        "missing_observed": 34,
        "applicable_observed": 34,
        "source": {
            "title": "Fiches NSSDCA NMC",
            "organisation": "NASA NSSDCA",
            "level": "A",
            "url": NSSDCA_TEMPLATE.format(nmc_id="<identifiant NMC>"),
        },
        "urls": [],
        "url_template": NSSDCA_TEMPLATE,
        "methode": "une fiche par objet, identifiant NMC resolu par nom exact",
        "volume_entites": 34,
        "volume_estime_octets": 4_000_000,
        "emissions_max": 34,
        "extraction": "masse explicite avec unite ; aucune conversion implicite",
        "limite": "aucune emission tant que l'identifiant NMC n'est pas etabli",
    },
    {
        "id": "ACQ-05",
        "entity_type": "mission",
        "field_name": "official_name",
        "missing_observed": 22,
        "applicable_observed": 22,
        "source": {
            "title": "Fiches NSSDCA NMC et pages d'agence",
            "organisation": "NASA NSSDCA / agences",
            "level": "A",
            "url": NSSDCA_TEMPLATE.format(nmc_id="<identifiant NMC>"),
        },
        "urls": [],
        "url_template": NSSDCA_TEMPLATE,
        "methode": "une fiche par mission, URL deja presente dans le registre des sources quand elle existe",
        "volume_entites": 22,
        "volume_estime_octets": 4_000_000,
        "emissions_max": 22,
        "extraction": "nom officiel dans le titre de la fiche ; le nom courant n'est pas ecrase",
        "limite": "les 22 missions n'ont pas toutes une URL NSSDCA connue",
    },
    {
        "id": "ACQ-06",
        "entity_type": "mission",
        "field_name": "acronym",
        "missing_observed": 149,
        "applicable_observed": 149,
        "source": {
            "title": "Pages d'agence et fiches de programme",
            "organisation": "NASA / ESA / JAXA / autres",
            "level": "A",
            "url": "https://science.nasa.gov/mission/",
        },
        "urls": [],
        "methode": "premiere vague bornee a 20 missions prioritaires, pas les 149",
        "volume_entites": 149,
        "volume_entites_premiere_vague": 20,
        "volume_estime_octets": 3_000_000,
        "emissions_max": 20,
        "extraction": "acronyme explicite seulement ; jamais derive des initiales du nom",
        "limite": "aucune source d'index unique ; 129 missions resteraient non couvertes",
    },
)


def build_acquisition_plan(missing_counts: dict | None = None) -> dict:
    """Assemble les six plans et leurs totaux, sans executer d'emission."""
    specs = []
    total_emissions = 0
    total_bytes = 0
    for spec in ACQUISITION_SPECS:
        item = json.loads(json.dumps(spec))
        if missing_counts and spec["field_name"] in missing_counts:
            item["missing_observed"] = int(missing_counts[spec["field_name"]])
        total_emissions += int(item["emissions_max"])
        total_bytes += int(item["volume_estime_octets"])
        item["statut"] = "a_autoriser"
        item["emission_http"] = 0
        specs.append(item)
    return {
        "format": "atlas/prod12/acquisitions/1",
        "date": "2026-11-28",
        "execute": False,
        "emissions_http": 0,
        "autorisation_requise": True,
        "six_acquisitions": specs,
        "totaux": {
            "emissions_max": total_emissions,
            "volume_estime_octets": total_bytes,
            "volume_estime_mo": round(total_bytes / 1_000_000, 1),
            "entites_ciblees": sum(int(item["volume_entites"]) for item in specs),
        },
        "vague_minimale": {
            "acquisitions": ["ACQ-01", "ACQ-02", "ACQ-03"],
            "emissions_max": 6,
            "argument": "SATCAT couvre NORAD et COSPAR ; psatcat et la chronologie couvrent les dates",
        },
        "conditions": [
            "autorisation explicite et budget par acquisition",
            "GET conditionnel si ETag ou Last-Modified connu",
            "arret au plafond d'emissions, sans report implicite",
            "stockage des documents avec empreinte ; aucune ecriture BDD",
            "aucune proposition sans citation et sans revue",
        ],
    }


class BudgetDepasse(RuntimeError):
    """Le plafond d'emissions serait depasse : l'appel est refuse."""


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _safe_name(url: str) -> str:
    parsed = urlparse(url)
    base = (parsed.netloc + parsed.path).strip("/") or "document"
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in base)[:100]


def execute_acquisition(
    spec: dict,
    *,
    fetch,
    out_dir: Path,
    state_path: Path,
    max_emissions: int | None = None,
    max_bytes: int = 20_000_000,
    timeout: float = 60.0,
) -> dict:
    """Execute une acquisition avec plafond strict et transport injecte.

    ``fetch(url, headers=..., timeout=...)`` doit retourner un objet avec
    ``status_code``, ``content`` et ``headers`` (compatible ``requests``).
    Aucun transport par defaut : sans fonction injectee, rien ne sort.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = Path(state_path)
    state = load_json_object(state_path, default={})
    if not isinstance(state, dict):
        raise EtatCorrompu(state_path, "etat d'acquisition qui n'est pas un objet")
    urls = list(spec.get("urls") or [])
    budget = int(max_emissions if max_emissions is not None else spec.get("emissions_max", 0))
    emissions = 0
    saved: list[dict] = []
    not_modified = 0
    failures: list[dict] = []
    for url in urls:
        if emissions >= budget:
            raise BudgetDepasse(
                f"plafond de {budget} emissions atteint avant {url}"
            )
        previous = state.get(url) if isinstance(state.get(url), dict) else {}
        headers = {}
        if previous.get("etag"):
            headers["If-None-Match"] = previous["etag"]
        if previous.get("last_modified"):
            headers["If-Modified-Since"] = previous["last_modified"]
        emissions += 1
        response = fetch(url, headers=headers, timeout=timeout)
        status = int(getattr(response, "status_code", 0) or 0)
        response_headers = {
            str(key).lower(): str(value)
            for key, value in dict(getattr(response, "headers", {}) or {}).items()
        }
        if status == 304:
            not_modified += 1
            state[url] = {**previous, "last_status": 304, "checked_at": _now()}
            continue
        if status < 200 or status >= 300:
            failures.append({"url": url, "status": status, "motif": "statut HTTP non exploitable"})
            state[url] = {**previous, "last_status": status, "checked_at": _now()}
            continue
        content = getattr(response, "content", b"") or b""
        if not isinstance(content, (bytes, bytearray)):
            failures.append({"url": url, "status": status, "motif": "contenu non binaire"})
            continue
        if len(content) > max_bytes:
            failures.append(
                {
                    "url": url,
                    "status": status,
                    "motif": f"volume {len(content)} superieur au plafond {max_bytes}",
                }
            )
            continue
        digest = _sha256(bytes(content))
        name = f"{digest[:16]}_{_safe_name(url)}"
        path = out_dir / "snapshots" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(bytes(content))
        record = {
            "url": url,
            "status": status,
            "sha256": digest,
            "octets": len(content),
            "chemin": str(path),
            "acquis_le": _now(),
            "source_title": spec.get("source", {}).get("title"),
            "source_level": spec.get("source", {}).get("level"),
        }
        append_jsonl(out_dir / "acquisitions.jsonl", record)
        saved.append(record)
        state[url] = {
            "etag": response_headers.get("etag"),
            "last_modified": response_headers.get("last-modified"),
            "sha256": digest,
            "chemin": str(path),
            "last_status": status,
            "checked_at": _now(),
        }
    from atlas.journal import write_json_atomic

    write_json_atomic(state_path, state)
    return {
        "format": "atlas/prod12/acquisition_execution/1",
        "acquisition": spec.get("id"),
        "emissions": emissions,
        "budget": budget,
        "documents_enregistres": saved,
        "non_modifies": not_modified,
        "echecs": failures,
        "aucune_ecriture_bdd": True,
    }


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_satcat_csv(text: str) -> list[dict]:
    """Lit un SATCAT CSV sans supposer l'ordre ni la casse des colonnes.

    Deux schemas publics coexistent : l'ancien ``SATNAME``/``INTLDES`` et le
    nouveau ``OBJECT_NAME``/``OBJECT_ID``. Les deux sont acceptes, mais les
    trois identifiants (NORAD, nom, COSPAR) restent obligatoires.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("SATCAT sans en-tete")
    fields = {name.strip().upper(): name for name in reader.fieldnames}
    if {"NORAD_CAT_ID", "OBJECT_NAME", "OBJECT_ID"} <= set(fields):
        name_field, cospar_field = "OBJECT_NAME", "OBJECT_ID"
    elif {"NORAD_CAT_ID", "SATNAME", "INTLDES"} <= set(fields):
        name_field, cospar_field = "SATNAME", "INTLDES"
    else:
        required = {"NORAD_CAT_ID", "SATNAME", "INTLDES"}
        raise ValueError(
            "colonnes SATCAT manquantes : "
            + ", ".join(sorted(required - set(fields)))
            + " (ou OBJECT_NAME/OBJECT_ID)"
        )
    rows: list[dict] = []
    for raw in reader:
        norad = (raw.get(fields["NORAD_CAT_ID"]) or "").strip()
        name = (raw.get(fields[name_field]) or "").strip()
        cospar = (raw.get(fields[cospar_field]) or "").strip()
        if not norad or not name:
            continue
        row = {"norad_id": norad, "name": name, "cospar_id": cospar}
        if "LAUNCH_DATE" in fields:
            row["launch_date"] = (raw.get(fields["LAUNCH_DATE"]) or "").strip()
        if "OBJECT_TYPE" in fields:
            row["object_type"] = (raw.get(fields["OBJECT_TYPE"]) or "").strip()
        rows.append(row)
    return rows


def proposals_from_satcat(
    session: Session,
    rows: list[dict],
    *,
    source_title: str,
    source_url: str,
    retrieved_at: str = "",
) -> list[dict]:
    """Produit des propositions NORAD/COSPAR depuis un SATCAT deja acquis.

    L'appariement est exact : COSPAR identique, ou nom normalise identique. Un
    homonyme n'est jamais tranche ; une valeur existante n'est jamais ecrasee.
    """
    by_cospar: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("cospar_id"):
            by_cospar.setdefault(row["cospar_id"], []).append(row)
    proposals: list[dict] = []
    for obj in session.scalars(select(SpaceObject).order_by(SpaceObject.id)):
        # Ancrage strict : COSPAR deja stocke, ou designation historique
        # normalisee. Un nom exact ne suffit pas a etablir une identite.
        key = (obj.cospar_id or "").strip()
        if not key:
            conversion = normalize_historical_designator(obj.intl_designator)
            key = conversion["value"] if conversion["ok"] else ""
        candidates = by_cospar.get(key, []) if key else []
        if len(candidates) != 1:
            continue
        row = candidates[0]
        quote = (
            f"SATCAT : NORAD_CAT_ID={row['norad_id']} ; "
            f"identifiant={row.get('cospar_id') or ''} ; nom={row['name']}"
        )
        for field_name, value in (("norad_id", row["norad_id"]), ("cospar_id", row.get("cospar_id"))):
            if not value:
                continue
            if field_name == "norad_id" and obj.norad_id:
                continue
            if field_name == "cospar_id" and obj.cospar_id:
                continue
            evidence = Evidence(
                entity_type="space_object",
                entity_id=obj.id,
                field_name=field_name,
                value=value,
                source_title=source_title,
                source_url=source_url,
                source_level="B",
                quote=quote,
                citation=f"ligne SATCAT : {row['name']}",
                quote_status="extrait",
                source_family="CELESTRAK",
                source_relation="primaire",
                source_origin="CelesTrak",
                retrieved_at=retrieved_at,
                derivation="appariement SATCAT par COSPAR exact",
            )
            proposals.append(
                evaluate_field(
                    entity_type="space_object",
                    entity_id=obj.id,
                    field_name=field_name,
                    current_value=getattr(obj, field_name),
                    evidence=[evidence],
                )
            )
    return proposals


def _mission_labels(mission: Mission) -> list[str]:
    labels = [mission.name, mission.official_name, mission.acronym]
    if mission.aliases_json:
        try:
            aliases = json.loads(mission.aliases_json)
        except (TypeError, ValueError):
            aliases = []
        if isinstance(aliases, list):
            labels.extend(str(alias) for alias in aliases)
    return [normalize_name(label) for label in labels if label and normalize_name(label)]


def proposals_from_gcat(
    session: Session,
    catalogue_text: str,
    *,
    source_title: str = "GCAT psatcat",
    source_url: str = GCAT_PSATCAT_URL,
    retrieved_at: str = "",
) -> list[dict]:
    """Propose des dates de lancement depuis un psatcat deja acquis.

    L'appariement n'est jamais un simple nom : un designateur de lancement
    exact est prioritaire ; a defaut, un nom normalise doit etre unique dans
    le catalogue **et** ne designer qu'un seul groupe de lancement. Un groupe
    dont la date n'est pas au jour, ou dont les dates divergent, est ecarte.
    """
    catalogue = parse_psatcat(catalogue_text)
    groups: dict[str, list] = {}
    for row in catalogue.rows:
        prefix = launch_prefix(row.piece)
        if prefix:
            groups.setdefault(prefix, []).append(row)

    by_name: dict[str, set[str]] = {}
    for prefix, rows in groups.items():
        for row in rows:
            key = normalize_name(row.name)
            if key:
                by_name.setdefault(key, set()).add(prefix)

    proposals: list[dict] = []
    missions = list(
        session.scalars(
            select(Mission).where(Mission.launch_actual_at.is_(None)).order_by(Mission.id)
        )
    )
    for mission in missions:
        # Une mission sans vol ne recoit jamais une date par homonymie de nom.
        # Les statuts futurs, annules ou inconnus sont exclus avant tout
        # appariement, meme si le nom est unique dans le catalogue.
        if (mission.status or "").strip().casefold() in {
            "en-developpement", "annulee", "inconnu"
        }:
            continue
        if (mission.phase or "").strip().casefold() in {
            "developpement", "annulee", "inconnue"
        }:
            continue
        designators = [
            launch.designator
            for launch in mission.launches
            if launch.designator
        ]
        candidates = {
            prefix
            for designator in designators
            if (prefix := launch_prefix(designator)) and prefix in groups
        }
        anchor = "designateur de lancement exact"
        if not candidates:
            labels = _mission_labels(mission)
            candidates = {
                prefix
                for label in labels
                for prefix in by_name.get(label, set())
            }
            anchor = "nom normalise exact et unique"
        if len(candidates) != 1:
            continue
        prefix = next(iter(candidates))
        rows = groups[prefix]
        parsed_dates = {parse_gcat_date(row.get("LDate"))["iso"] for row in rows}
        parsed_dates.discard(None)
        if len(parsed_dates) != 1:
            continue
        iso = next(iter(parsed_dates))
        parsed = parse_gcat_date(rows[0].get("LDate"))
        if parsed.get("precision") != "jour" or parsed.get("state") not in {"renseigne"}:
            continue
        representative = next(
            (row for row in rows if normalize_name(row.name) in set(_mission_labels(mission))),
            rows[0],
        )
        quote = (
            f"GCAT {representative.jcat} : Piece={representative.piece} ; "
            f"Name={representative.name} ; LDate={representative.get('LDate')}"
        )
        evidence = Evidence(
            entity_type="mission",
            entity_id=mission.id,
            field_name="launch_actual_at",
            value=iso,
            source_title=source_title,
            source_url=source_url,
            source_level="B",
            quote=quote,
            citation=f"ligne GCAT {representative.jcat}",
            quote_status="extrait",
            source_family="GCAT",
            source_relation="primaire",
            source_origin="Jonathan McDowell",
            retrieved_at=retrieved_at,
            derivation=f"groupe de lancement {prefix} ({anchor})",
        )
        proposal = evaluate_field(
            entity_type="mission",
            entity_id=mission.id,
            field_name="launch_actual_at",
            current_value=mission.launch_actual_at,
            evidence=[evidence],
        )
        proposal["warnings"] = [
            "appariement de catalogue a confirmer : une ligne GCAT n'est pas une mission"
            if anchor.startswith("nom")
            else ""
        ]
        proposal["warnings"] = [warning for warning in proposal["warnings"] if warning]
        proposals.append(proposal)
    return proposals
