"""Autocompletion documentaire prudente.

Le module ne remplit jamais un champ existant et n'ecrit jamais dans la base.
Il produit des *propositions* citees, ou un refus motive :

* ``deja_presente``    : une valeur existe deja, elle est preservee ;
* ``non_applicable``   : le champ n'a pas de sens pour cette entite ;
* ``identite_ambigue`` : plusieurs entites correspondent au meme libelle ;
* ``insuffisante``     : aucune preuve, preuve sans citation, ou source trop faible ;
* ``conflit``          : plusieurs valeurs incompatibles, aucune n'est retenue ;
* ``proposee``         : une valeur unique et suffisamment etablie, a revoir.

Une source A suffit ; une source B suffit ; deux sources C independantes et
concordantes sont necessaires. Une source D ne suffit jamais. Une proposition
n'est jamais appliquee automatiquement.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import Citation, Launch, Mission, SpaceObject
from atlas.text import normalize_name
from atlas.filiation import Filiation, declarer, evaluer_filiations
from atlas.journal import (
    EtatCorrompu,
    JournalCorrompu,
    append_jsonl,
    load_json_object,
    read_jsonl,
    replace_with_retry,
)

STATUSES = frozenset(
    {
        "proposee",
        "deja_presente",
        "non_applicable",
        "identite_ambigue",
        "insuffisante",
        "conflit",
    }
)

SUPPORTED_LEVELS = frozenset({"A", "B", "C"})
MIN_INDEPENDENT_C = 2

MISSION_FIELDS = ("official_name", "acronym", "launch_actual_at")
OBJECT_FIELDS = ("cospar_id", "norad_id", "mass_kg", "launch_date", "status")

#: Un essai au sol n'est pas un vol : il ne peut jamais produire une date de
#: lancement. Un tir suborbital est un vol, mais sans identifiant COSPAR/NORAD.
FLIGHT_TYPES = frozenset({"tir-orbital", "tir-suborbital"})

#: Nomenclature COSPAR historique (1957-1962) : la lettre grecque designe le
#: numero de lancement de l'annee, le nombre final la piece dans ce lancement.
#: Cette table est verifiee sur les 18 objets qui portent les deux champs ;
#: 16 concordent exactement, 2 divergent (anomalies preexistantes signalees).
GREEK_LAUNCH_SEQUENCE = {
    name: index
    for index, name in enumerate(
        (
            "Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Eta",
            "Theta", "Iota", "Kappa", "Lambda", "Mu", "Nu", "Xi",
            "Omicron", "Pi", "Rho", "Sigma", "Tau", "Upsilon", "Phi",
            "Chi", "Psi", "Omega",
        ),
        1,
    )
}
HISTORICAL_DESIGNATOR_RE = re.compile(r"^(\d{4})\s+([A-Za-z]+)\s+(\d{1,2})$")


@dataclass(frozen=True)
class Evidence:
    """Une assertion localisee, avec sa source, sa citation et son extrait.

    ``quote`` n'est rempli que par un extrait réellement disponible. Une note
    bibliographique generique reste dans ``citation`` et ne peut jamais fonder
    une proposition : ``quote_status`` vaut alors ``citation`` ou ``absent``.
    """

    entity_type: str
    entity_id: int
    field_name: str
    value: Any
    source_title: str
    source_url: str
    source_level: str
    quote: str
    retrieved_at: str = ""
    source_id: int | None = None
    derivation: str | None = None
    citation: str = ""
    quote_status: str = "extrait"
    source_family: str = ""
    source_relation: str = ""
    source_origin: str = ""

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def identity(self) -> str:
        return "|".join(
            [
                self.source_title.strip().lower(),
                self.source_url.strip().lower(),
                str(self.source_id or ""),
            ]
        )


@dataclass
class Proposal:
    proposal_id: str
    entity_type: str
    entity_id: int
    field_name: str
    current_value: Any
    proposed_value: Any
    status: str
    confidence: str | None
    requires_review: bool
    reason: str
    evidence: list[dict] = field(default_factory=list)
    generated_at: str = ""
    independence: str | None = None
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def normalize_historical_designator(raw: str | None) -> dict:
    """Normalise ``1958 Zeta 1`` en ``1958-006A`` sans deviner.

    La fonction ne s'appuie ni sur un nom d'objet ni sur une date : elle
    decode une nomenclature publiee, puis verifie que l'annee, le numero de
    lancement et la piece sont dans les bornes historiques. Elle retourne
    toujours l'etat de la conversion, jamais une valeur seule.
    """
    value = "" if raw is None else str(raw).strip()
    result = {"raw": value, "value": None, "ok": False, "reason": None}
    match = HISTORICAL_DESIGNATOR_RE.match(value)
    if not match:
        result["reason"] = "format_historique_non_reconnu"
        return result
    year = int(match.group(1))
    letter = match.group(2).capitalize()
    piece = int(match.group(3))
    if letter not in GREEK_LAUNCH_SEQUENCE:
        result["reason"] = "lettre_grecque_inconnue"
        return result
    if not 1957 <= year <= 1962:
        result["reason"] = "annee_hors_nomenclature_historique"
        return result
    if not 1 <= piece <= 26:
        result["reason"] = "piece_hors_plage"
        return result
    sequence = GREEK_LAUNCH_SEQUENCE[letter]
    result.update(
        value=f"{year}-{sequence:03d}{chr(64 + piece)}",
        ok=True,
    )
    return result


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value).strip()


def _value_key(value: Any) -> str:
    return _text(value).casefold()


def _proposal_id(
    entity_type: str,
    entity_id: int,
    field_name: str,
    value: Any,
    evidence: Iterable[Evidence],
) -> str:
    parts = [entity_type, str(entity_id), field_name, _value_key(value)]
    parts.extend(sorted(item.identity + "|" + item.quote.strip() for item in evidence))
    return hashlib.sha256("||".join(parts).encode("utf-8")).hexdigest()[:32]


def _filiation(item: Evidence) -> Filiation:
    if item.source_family:
        return Filiation(
            item.source_family,
            item.source_origin,
            item.source_relation or "inconnue",
        )
    return declarer(item.source_url)


def _independence(evidence: Iterable[Evidence]) -> str:
    items = list(evidence)
    if len(items) < 2:
        return "source_unique"
    return str(evaluer_filiations([_filiation(item) for item in items])["etat"])


def _confidence(evidence: Iterable[Evidence]) -> str | None:
    items = list(evidence)
    levels = {item.source_level.strip().upper() for item in items}
    if "A" in levels:
        return "A"
    if "B" in levels:
        return "B"
    if (
        levels == {"C"}
        and len(items) >= MIN_INDEPENDENT_C
        and _independence(items) == "etablie"
    ):
        return "C"
    return None


def _sufficient(evidence: Iterable[Evidence]) -> tuple[bool, str]:
    items = list(evidence)
    if not items:
        return False, "aucune preuve locale"
    verified = [
        item for item in items if item.quote_status == "extrait" and item.quote.strip()
    ]
    if not verified:
        return False, "aucun extrait verifiable (citation ou derivation seulement)"
    if any(not item.source_url.strip() for item in verified):
        return False, "URL de source absente"
    if any(item.source_level.strip().upper() not in SUPPORTED_LEVELS for item in verified):
        return False, "niveau de source insuffisant (D ou inconnu)"
    confidence = _confidence(verified)
    if confidence is None:
        if {item.source_level.strip().upper() for item in verified} == {"C"}:
            if len(verified) < MIN_INDEPENDENT_C:
                return False, "source C unique : corroboration independante requise"
            state = _independence(verified)
            if state != "etablie":
                return False, f"sources C non independantes ({state})"
        return False, "source C unique : corroboration independante requise"
    return True, f"sources de niveau {confidence}"


def _base_proposal(
    *,
    entity_type: str,
    entity_id: int,
    field_name: str,
    current_value: Any,
    status: str,
    reason: str,
    evidence: Iterable[Evidence] = (),
    proposed_value: Any = None,
    confidence: str | None = None,
    requires_review: bool = False,
) -> dict:
    items = list(evidence)
    return Proposal(
        proposal_id=_proposal_id(entity_type, entity_id, field_name, proposed_value, items),
        entity_type=entity_type,
        entity_id=entity_id,
        field_name=field_name,
        current_value=current_value,
        proposed_value=proposed_value,
        status=status,
        confidence=confidence,
        requires_review=requires_review,
        reason=reason,
        evidence=[item.as_dict() for item in items],
        generated_at=_now(),
        independence=_independence(items),
    ).as_dict()


def evaluate_field(
    *,
    entity_type: str,
    entity_id: int,
    field_name: str,
    current_value: Any,
    evidence: Iterable[Evidence] = (),
    applicable: bool = True,
    identity_ambiguous: bool = False,
    not_applicable_reason: str | None = None,
) -> dict:
    """Evalue un champ sans ecrire dans la base.

    L'ordre des refus est volontaire : une identite ambigue ou un champ non
    applicable ne doit jamais etre masque par une proposition de valeur.
    """
    items = list(evidence)
    if not applicable:
        return _base_proposal(
            entity_type=entity_type,
            entity_id=entity_id,
            field_name=field_name,
            current_value=current_value,
            status="non_applicable",
            reason=not_applicable_reason or "champ non applicable a cette entite",
            evidence=items,
        )
    if identity_ambiguous:
        return _base_proposal(
            entity_type=entity_type,
            entity_id=entity_id,
            field_name=field_name,
            current_value=current_value,
            status="identite_ambigue",
            reason="plusieurs entites ou valeurs d'identite correspondent",
            evidence=items,
        )
    if _text(current_value):
        return _base_proposal(
            entity_type=entity_type,
            entity_id=entity_id,
            field_name=field_name,
            current_value=current_value,
            status="deja_presente",
            reason="valeur existante preservee",
            evidence=items,
        )
    verified = [
        item for item in items if item.quote_status == "extrait" and item.quote.strip()
    ]
    values = {_value_key(item.value) for item in verified if _text(item.value)}
    if len(values) > 1:
        return _base_proposal(
            entity_type=entity_type,
            entity_id=entity_id,
            field_name=field_name,
            current_value=current_value,
            status="conflit",
            reason="sources contradictoires : valeurs " + ", ".join(sorted(values)),
            evidence=items,
        )
    ok, why = _sufficient(items)
    if not ok:
        return _base_proposal(
            entity_type=entity_type,
            entity_id=entity_id,
            field_name=field_name,
            current_value=current_value,
            status="insuffisante",
            reason=why,
            evidence=items,
        )
    if not values:
        return _base_proposal(
            entity_type=entity_type,
            entity_id=entity_id,
            field_name=field_name,
            current_value=current_value,
            status="insuffisante",
            reason="aucune valeur exploitable",
            evidence=items,
        )
    value = next(item.value for item in verified if _text(item.value))
    return _base_proposal(
        entity_type=entity_type,
        entity_id=entity_id,
        field_name=field_name,
        current_value=current_value,
        status="proposee",
        reason="valeur unique et source suffisamment etablie",
        evidence=items,
        proposed_value=value,
        confidence=_confidence(items),
        requires_review=True,
    )


def missing_fields(session: Session) -> list[dict]:
    """Inventorie les champs absents, sans supposer qu'ils sont renseignables."""
    result: list[dict] = []
    for mission in session.scalars(select(Mission).order_by(Mission.id)):
        for field_name in MISSION_FIELDS:
            value = getattr(mission, field_name)
            if not _text(value):
                result.append(
                    {
                        "entity_type": "mission",
                        "entity_id": mission.id,
                        "entity_slug": mission.slug,
                        "entity_name": mission.name,
                        "field_name": field_name,
                        "current_value": value,
                        "applicable": field_name != "acronym" or bool(mission.name),
                    }
                )
    for obj in session.scalars(select(SpaceObject).order_by(SpaceObject.id)):
        for field_name in OBJECT_FIELDS:
            value = getattr(obj, field_name)
            if not _text(value):
                result.append(
                    {
                        "entity_type": "space_object",
                        "entity_id": obj.id,
                        "entity_slug": obj.slug,
                        "entity_name": obj.name,
                        "field_name": field_name,
                        "current_value": value,
                        "applicable": True,
                    }
                )
    return result


def _quote_status(note: str) -> str:
    """Classe une note de citation sans la transformer en extrait.

    Une note vide est ``absent``. Une note qui annonce explicitement un extrait
    ou qui est deja entre guillemets est ``extrait``. Toute autre note reste
    une ``citation`` bibliographique : elle ne suffit jamais a elle seule.
    """
    value = note.strip()
    if not value:
        return "absent"
    lowered = value.casefold()
    if lowered.startswith(("extrait", "citation textuelle", "texte :", "texte:")):
        return "extrait"
    if value.startswith(("\"", "«", "“")) or "\n" in value:
        return "extrait"
    return "citation"


def _citation_evidence(
    session: Session,
    *,
    entity_type: str,
    entity_id: int,
    field_name: str,
    value: Any,
    derivation: str,
    quote_detail: str | None = None,
) -> list[Evidence]:
    citations = list(
        session.scalars(
            select(Citation).where(
                Citation.entity_type == entity_type,
                Citation.entity_id == entity_id,
                Citation.field_name == field_name,
            )
        )
    )
    items: list[Evidence] = []
    for citation in citations:
        source = citation.source
        if source is None:
            continue
        note = (citation.note or "").strip()
        filiation = declarer(source.url, source.organisation, source.source_type)
        derivation_text = derivation + (f" ({quote_detail})" if quote_detail else "")
        items.append(
            Evidence(
                entity_type=entity_type,
                entity_id=entity_id,
                field_name=field_name,
                value=value,
                source_id=source.id,
                source_title=source.title,
                source_url=source.url,
                source_level=source.level,
                quote=note,
                citation=f"citation #{citation.id} — {source.title}",
                quote_status=_quote_status(note),
                source_family=filiation.famille,
                source_relation=filiation.relation,
                source_origin=filiation.origine,
                retrieved_at=citation.retrieved_at.isoformat()
                if citation.retrieved_at
                else "",
                derivation=derivation_text,
            )
        )
    return items


def local_evidence(session: Session, item: dict) -> list[Evidence]:
    """Preuves locales disponibles pour un champ absent.

    Trois derivations seulement, toutes ancrees dans une entite citee :

    * date de lancement d'une mission, depuis un **vol** (jamais un essai au
      sol) ou un evenement ``lancement`` cite ;
    * date de lancement d'un objet, depuis son vol ou un evenement cite ;
    * identifiant COSPAR, par normalisation d'une designation historique
      ``intl_designator`` deja citee et coherente avec le vol lie.

    Aucune masse, aucun NORAD et aucun nom officiel n'est deduit d'une simple
    ressemblance ou d'un format. Les champs sans preuve restent refuses.
    """
    entity_type = item["entity_type"]
    entity_id = int(item["entity_id"])
    field_name = item["field_name"]
    items: list[Evidence] = []
    if field_name in {"launch_actual_at", "launch_date"}:
        for launch in _flight_launches(session, entity_type, entity_id):
            if launch.launch_datetime_utc is None:
                continue
            value = launch.launch_datetime_utc.date()
            items.extend(
                _citation_evidence(
                    session,
                    entity_type="launch",
                    entity_id=launch.id,
                    field_name="launch_datetime_utc",
                    value=value,
                    derivation=f"vol #{launch.id} {launch.slug} ({launch.launch_type})",
                )
            )
        for event in _launch_events(session, entity_type, entity_id):
            if event.actual_datetime_utc is None:
                continue
            value = event.actual_datetime_utc.date()
            items.extend(
                _citation_evidence(
                    session,
                    entity_type="event",
                    entity_id=event.id,
                    field_name="actual_datetime_utc",
                    value=value,
                    derivation=f"evenement de lancement #{event.id}",
                )
            )
    if field_name == "cospar_id" and entity_type == "space_object":
        obj = session.get(SpaceObject, entity_id)
        if obj is None or _text(obj.cospar_id):
            return items
        conversion = normalize_historical_designator(obj.intl_designator)
        if not conversion["ok"]:
            return items
        launch = obj.launch
        if launch is None or launch.launch_datetime_utc is None:
            return items
        if launch.launch_datetime_utc.year != int(conversion["value"][:4]):
            return items
        collision = session.scalars(
            select(SpaceObject).where(
                SpaceObject.cospar_id == conversion["value"],
                SpaceObject.id != obj.id,
            )
        ).first()
        if collision is not None:
            return items
        items.extend(
            _citation_evidence(
                session,
                entity_type="space_object",
                entity_id=obj.id,
                field_name="intl_designator",
                value=conversion["value"],
                derivation="normalisation COSPAR de la designation historique",
                quote_detail=f"designation historique « {conversion['raw']} »",
            )
        )
    return items


def _flight_launches(session: Session, entity_type: str, entity_id: int) -> list[Launch]:
    """Vols reels uniquement : type absent n'est jamais suppose orbital."""
    if entity_type == "mission":
        launches = list(session.scalars(select(Launch).where(Launch.mission_id == entity_id)))
    elif entity_type == "space_object":
        obj = session.get(SpaceObject, entity_id)
        launches = [obj.launch] if obj and obj.launch else []
    else:
        return []
    return [
        launch
        for launch in launches
        if launch is not None and (launch.launch_type or "").strip() in FLIGHT_TYPES
    ]


def _launch_events(session: Session, entity_type: str, entity_id: int) -> list:
    """Evenements de lancement dates, sans dependre d'un enregistrement Launch."""
    from atlas.models import Event

    if entity_type == "mission":
        condition = Event.mission_id == entity_id
    elif entity_type == "space_object":
        condition = Event.object_id == entity_id
    else:
        return []
    return list(
        session.scalars(
            select(Event).where(
                condition,
                Event.event_type == "lancement",
                Event.actual_datetime_utc.is_not(None),
            )
        )
    )


def _launch_type_citation(session: Session, launch_id: int) -> Citation | None:
    return session.scalars(
        select(Citation)
        .where(
            Citation.entity_type == "launch",
            Citation.entity_id == launch_id,
            Citation.field_name == "launch_type",
        )
        .order_by(Citation.id)
    ).first()


def applicability(session: Session, item: dict) -> tuple[bool, str]:
    """Distingue un champ reellement manquant d'un champ sans objet.

    Regles adossees a un fait local et a une justification par entite :

    * un objet charge utile d'un vol suborbital cite ne recoit ni designation
      COSPAR ni numero NORAD orbital ; sans citation du type de vol, aucune
      conclusion n'est tiree ;
    * une mission dont le seul enregistrement de ``lancement`` est un essai au
      sol, et dont la phase ou le statut confirme l'absence de vol, n'a pas de
      date de lancement a completer ;
    * une mission sans aucun vol, dont la phase ou le statut confirme qu'elle
      n'a pas encore vole (developpement) ou ne volera pas (annulee), n'a pas
      de date de lancement actualisee a completer.

    L'absence de donnee n'est jamais convertie en non-applicabilite.
    """
    field_name = item["field_name"]
    entity_type = item["entity_type"]
    entity_id = int(item["entity_id"])
    if field_name in {"cospar_id", "norad_id"} and entity_type == "space_object":
        obj = session.get(SpaceObject, entity_id)
        launch = obj.launch if obj else None
        if launch is not None and launch.launch_type == "tir-suborbital":
            citation = _launch_type_citation(session, launch.id)
            if citation is None:
                return True, ""
            label = obj.name if obj is not None else f"objet {entity_id}"
            return False, (
                f"objet {label} (#{entity_id}) : vol suborbital {launch.name} "
                f"(#{launch.id}) cite par {citation.source.title if citation.source else 'source'} ; "
                "aucun identifiant COSPAR/NORAD orbital"
            )
    if field_name == "launch_actual_at" and entity_type == "mission":
        launches = list(session.scalars(select(Launch).where(Launch.mission_id == entity_id)))
        mission = session.get(Mission, entity_id)
        if (
            launches
            and all(launch.launch_type == "essai-au-sol" for launch in launches)
            and mission is not None
            and (mission.phase == "essai-au-sol" or mission.status == "annulee")
        ):
            return False, "aucun vol documente : seuls des essais au sol existent"
        if (
            not launches
            and mission is not None
            and (
                mission.phase in {"annulee", "developpement", "essai-au-sol"}
                or mission.status in {"annulee", "en-developpement"}
            )
        ):
            return False, (
                f"aucun vol a ce jour : statut « {mission.status} », "
                f"phase « {mission.phase} »"
            )
    return True, ""


def applicability_warnings(session: Session, item: dict) -> list[str]:
    """Signale une contradiction locale sans changer le statut du champ."""
    warnings: list[str] = []
    if item.get("field_name") not in {"cospar_id", "norad_id"}:
        return warnings
    if item.get("entity_type") != "space_object":
        return warnings
    obj = session.get(SpaceObject, int(item["entity_id"]))
    launch = obj.launch if obj else None
    if obj is None or launch is None or launch.launch_type != "tir-suborbital":
        return warnings
    orbit = f"{obj.orbit_class or ''} {obj.orbit_details or ''}".casefold()
    if ("orbit" in orbit or "orbite" in orbit) and "suborbit" not in orbit:
        warnings.append(
            f"contradiction locale : l'objet {obj.name} (#{obj.id}) est declare "
            f"« {obj.orbit_class or obj.orbit_details} » alors que son vol est suborbital ; "
            "le champ orbital existant reste a corriger par revue"
        )
    return warnings


def identity_is_ambiguous(session: Session, entity_type: str, name: str) -> bool:
    """Detecte un libelle exact porté par plusieurs entites du meme type."""
    needle = normalize_name(name)
    if not needle:
        return False
    if entity_type == "mission":
        model = Mission
    elif entity_type == "space_object":
        model = SpaceObject
    else:
        return False
    count = 0
    for entity in session.scalars(select(model)):
        labels = {normalize_name(getattr(entity, "name", "") or "")}
        for attr in ("official_name", "acronym"):
            value = getattr(entity, attr, None)
            if value:
                labels.add(normalize_name(value))
        if needle in labels:
            count += 1
    return count > 1


class ProposalStore:
    """Journal JSONL append-only, idempotent par ``proposal_id``."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rows = read_jsonl(self.path, required_key="proposal_id")
        self._ids: set[str] = {row["proposal_id"] for row in rows}

    @property
    def ids(self) -> set[str]:
        return set(self._ids)

    def append(self, proposal: dict) -> bool:
        proposal_id = proposal.get("proposal_id")
        if not proposal_id:
            raise ValueError("proposition sans proposal_id")
        if proposal_id in self._ids:
            return False
        append_jsonl(self.path, proposal)
        self._ids.add(proposal_id)
        return True

    def rows(self) -> list[dict]:
        return read_jsonl(self.path, required_key="proposal_id")


def load_checkpoint(path: Path) -> dict:
    path = Path(path)
    payload = load_json_object(
        path, default={"next_index": 0, "processed": 0, "run_id": None}
    )
    try:
        next_index = int(payload.get("next_index", 0))
        processed = int(payload.get("processed", 0))
    except (TypeError, ValueError) as exc:
        raise EtatCorrompu(path, f"compteur de reprise invalide : {exc}") from exc
    if next_index < 0 or processed < 0:
        raise EtatCorrompu(path, "compteur de reprise negatif")
    return {
        "next_index": next_index,
        "processed": processed,
        "run_id": payload.get("run_id"),
    }


def _replace_with_retry(source: str, destination: Path, attempts: int = 10) -> None:
    """Remplacement atomique tolerant aux verrous transitoires de Windows."""
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def save_checkpoint(path: Path, payload: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def run_queue(
    items: list[dict],
    *,
    evaluate: Callable[[dict], dict],
    store: ProposalStore,
    checkpoint_path: Path,
    run_id: str,
    batch_size: int = 20,
    fail_after: int | None = None,
) -> dict:
    """Traite une file avec reprise ; une coupure ne perd pas le deja-valide.

    ``fail_after`` existe uniquement pour les tests d'interruption : la
    proposition est ecrite et le point de reprise sauve, puis l'exception est
    levee. Un appel ulterieur reprend a ``next_index`` sans doublon.
    """
    checkpoint = load_checkpoint(checkpoint_path)
    if checkpoint.get("run_id") not in (None, run_id):
        raise ValueError(
            f"point de reprise d'une autre execution : {checkpoint.get('run_id')}"
        )
    start = int(checkpoint.get("next_index", 0))
    processed_now = 0
    for index in range(start, len(items)):
        proposal = evaluate(items[index])
        store.append(proposal)
        processed_now += 1
        checkpoint = {
            "next_index": index + 1,
            "processed": int(checkpoint.get("processed", 0)) + 1,
            "run_id": run_id,
        }
        if (
            processed_now % max(1, batch_size) == 0
            or index == len(items) - 1
            or (fail_after is not None and processed_now >= fail_after)
        ):
            save_checkpoint(checkpoint_path, checkpoint)
        if fail_after is not None and processed_now >= fail_after:
            raise RuntimeError("interruption simulee")
    save_checkpoint(checkpoint_path, checkpoint)
    return {
        "run_id": run_id,
        "total": len(items),
        "start_index": start,
        "processed_now": processed_now,
        "next_index": checkpoint["next_index"],
        "store_size": len(store.ids),
        "complete": checkpoint["next_index"] >= len(items),
    }


def evaluate_item(session: Session, item: dict) -> dict:
    """Evaluation standard d'un champ absent avec les preuves locales."""
    evidence = local_evidence(session, item)
    applicable, reason = applicability(session, item)
    proposal = evaluate_field(
        entity_type=item["entity_type"],
        entity_id=int(item["entity_id"]),
        field_name=item["field_name"],
        current_value=item["current_value"],
        evidence=evidence,
        applicable=bool(item.get("applicable", True)) and applicable,
        not_applicable_reason=reason or None,
        identity_ambiguous=identity_is_ambiguous(
            session, item["entity_type"], item.get("entity_name", "")
        ),
    )
    proposal["warnings"] = applicability_warnings(session, item)
    return proposal


def planned_acquisitions(session: Session, items: list[dict]) -> list[dict]:
    """Liste les sources a acquerir plus tard, sans aucune emission HTTP.

    Une acquisition n'est proposee que pour un champ absent qu'aucune preuve
    locale ne couvre. Le budget et l'autorisation restent hors de ce module.
    """
    planned: dict[tuple[str, str], dict] = {}
    for item in items:
        applicable, _reason = applicability(session, item)
        if not applicable:
            continue
        evidence = local_evidence(session, item)
        sufficient, _reason = _sufficient(evidence)
        if sufficient:
            continue
        key = (item["entity_type"], item["field_name"])
        planned.setdefault(
            key,
            {
                "entity_type": item["entity_type"],
                "field_name": item["field_name"],
                "source_candidate": "document officiel ou archive institutionnelle",
                "statut": "a_autoriser",
                "emission_http": 0,
            },
        )
    return list(planned.values())


def _decision_key(row: dict) -> tuple[str, int, str]:
    return (str(row["entity_type"]), int(row["entity_id"]), str(row["field_name"]))


def reevaluate_decisions(previous: list[dict], current: list[dict]) -> dict:
    """Compare deux passes de decisions, sans perdre ni renommer un champ.

    Sert a demontrer qu'un refus anterieur est reevalue lorsque de nouvelles
    preuves locales apparaissent. Aucune decision n'est ecrasee dans le journal
    precedent : la comparaison est un rapport separe.
    """
    before = {_decision_key(row): row for row in previous}
    after = {_decision_key(row): row for row in current}
    transitions: list[dict] = []
    for key, row in after.items():
        old = before.get(key)
        if old is None:
            transitions.append(
                {
                    "type": "nouvelle_decision",
                    "entity_type": key[0],
                    "entity_id": key[1],
                    "field_name": key[2],
                    "apres": row["status"],
                    "motif": row["reason"],
                }
            )
        elif old["status"] != row["status"] or old.get("reason") != row.get("reason"):
            transitions.append(
                {
                    "type": "reevaluation",
                    "entity_type": key[0],
                    "entity_id": key[1],
                    "field_name": key[2],
                    "avant": old["status"],
                    "apres": row["status"],
                    "avant_motif": old.get("reason"),
                    "apres_motif": row.get("reason"),
                    "valeur_proposee": row.get("proposed_value"),
                }
            )
    lost = [
        {
            "entity_type": key[0],
            "entity_id": key[1],
            "field_name": key[2],
            "statut": row["status"],
        }
        for key, row in before.items()
        if key not in after
    ]
    return {
        "format": "atlas/prod12/reevaluation/1",
        "avant": len(before),
        "apres": len(after),
        "identifiants_perdus": lost,
        "nouveaux_identifiants": [
            {
                "entity_type": key[0],
                "entity_id": key[1],
                "field_name": key[2],
            }
            for key in after
            if key not in before
        ],
        "transitions": transitions,
        "nombre_transitions": len(transitions),
    }


def historical_designator_audit(session: Session) -> dict:
    """Controle la normalisation historique sur les objets qui ont les deux champs.

    Un desaccord n'est jamais applique : il est signale. Il mesure la fiabilite
    de la regle avant de l'utiliser sur les objets ou ``cospar_id`` manque.
    """
    agree: list[dict] = []
    mismatch: list[dict] = []
    unparsed: list[dict] = []
    missing_target: list[dict] = []
    for obj in session.scalars(select(SpaceObject).order_by(SpaceObject.id)):
        raw = (obj.intl_designator or "").strip()
        if not raw:
            continue
        conversion = normalize_historical_designator(raw)
        record = {
            "id": obj.id,
            "name": obj.name,
            "intl_designator": raw,
            "normalise": conversion["value"],
        }
        if not conversion["ok"]:
            record["motif"] = conversion["reason"]
            unparsed.append(record)
            continue
        if _text(obj.cospar_id):
            record["cospar_id"] = obj.cospar_id
            if obj.cospar_id == conversion["value"]:
                agree.append(record)
            else:
                mismatch.append(record)
        else:
            missing_target.append(record)
    return {
        "format": "atlas/prod12/designateur_historique/1",
        "regle": "lettre grecque = numero de lancement de l'annee ; nombre final = piece",
        "accord": len(agree),
        "desaccord": len(mismatch),
        "non_parse": len(unparsed),
        "sans_cospar": len(missing_target),
        "fiabilite_observee": round(len(agree) / max(1, len(agree) + len(mismatch)), 4),
        "details": {
            "accords": agree,
            "desaccords": mismatch,
            "non_parse": unparsed,
            "sans_cospar": missing_target,
        },
        "regle_de_conduite": (
            "un desaccord n'est jamais applique ; cospar_id existant preserve ; "
            "aucune conversion sans designation historique citee"
        ),
    }
