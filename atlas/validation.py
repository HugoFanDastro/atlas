"""Parcours de validation humaine des candidats.

Un candidat collecte n'est jamais une mission : il reste dans la file
``candidates`` tant qu'une decision humaine n'a pas ete prise. Ce module
implemente les trois decisions prevues par le modele, sans nouvelle table :

* **rapprochement** (``link_candidate``) : le candidat correspond a une entite
  deja au catalogue ; la fiche n'est pas dupliquee ;
* **rejet** (``reject_candidate``) : le candidat ne doit pas entrer au
  catalogue, avec justification ;
* **reouverture** (``reopen_candidate``) : une decision peut etre revue ; la
  decision precedente reste dans le journal.

Regles appliquees :

* une justification ecrite est obligatoire (aucune decision muette) ;
* un candidat deja decide ne peut pas etre decide une seconde fois sans
  reouverture explicite ;
* une decision est journalisee dans ``change_log`` (append-only) avec
  l'ancien et le nouveau statut : la tracabilite ne depend pas de la note,
  qui elle est reecrite a chaque decision ;
* les conflits sont signales : missions portant le meme nom normalise et
  autres candidats en attente au nom identique.

Garde de type (P0)
------------------
Le type de la cible n'est jamais choisi librement : il est deduit du
``candidate.kind`` par la matrice ``CANDIDATE_KIND_TARGETS``. Un type de
candidat inconnu est refuse par defaut, et un type cible explicitement demande
mais incompatible est refuse. Les rapprochements non definis (lancement,
actualite) restent fermes : on ne devine pas une correspondance entre types.

Garde de nom (P0)
-----------------
Le nom du candidat est compare a l'ensemble des libelles connus de la cible
(``name``, ``official_name``, ``acronym``, alias documentes) apres
normalisation (accents, casse, ponctuation, parentheses, prefixes
« mission/programme »). Quatre verdicts :

* ``exact``  : egalite normalisee avec ``name`` ;
* ``alias``  : egalite normalisee avec un nom officiel, un acronyme ou un alias ;
* ``proche`` : ressemblance forte (>= ``NAME_PROXIMITY_THRESHOLD``) mais non
  identique — typographie, translitteration, variante ;
* ``aucun``  : aucune correspondance suffisante.

Seuls ``exact`` et ``alias`` autorisent un rapprochement direct. ``proche`` et
``aucun`` exigent ``force_name_mismatch=True`` et inscrivent le verdict, le
score et le meilleur libelle dans la note : l'ecart n'est jamais silencieux.
Plusieurs missions portant le nom du candidat constituent une ambiguite :
refus par defaut, acquittement explicite requis (``acknowledge_homonyms``).

Aucune fonction ne cree ni ne modifie une entite du catalogue : la creation
d'une mission historique reste une operation editoriale documentee. Les
fonctions ne valident pas la transaction ; l'appelant decide du commit.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import Candidate, ChangeLog, Mission
from atlas.text import normalize_name

PENDING = "en-attente"
INTEGRE = "integre"
REJETE = "rejete"
DECIDED = (INTEGRE, REJETE)

#: Longueur minimale d'une justification. Une decision sans motif verifiable
#: n'est pas une revue humaine.
MIN_JUSTIFICATION = 10

#: Seuil de ressemblance au-dela duquel deux noms sont dits « proches ».
#: Volontairement eleve : une variante proche reste soumise a acquittement.
NAME_PROXIMITY_THRESHOLD = 0.80

#: Types d'entites du catalogue pouvant servir de cible.
CATALOG_TARGET_TYPES = frozenset({"mission", "space_object", "event", "launch"})

#: Matrice candidat -> cibles autorisees. Elle est volontairement restrictive :
#: aucun type inconnu n'est accepte, et aucun rapprochement n'est invente.
#: * ``mission``   : un candidat mission se rapproche d'une mission ;
#: * ``lancement`` : la correspondance avec un ``Launch`` n'est pas definie
#:   (designation, NET, operateur) ; le rapprochement reste donc ferme ;
#: * ``actualite`` : article de presse, jamais une entite du catalogue.
CANDIDATE_KIND_TARGETS: dict[str, frozenset[str]] = {
    "mission": frozenset({"mission"}),
    "lancement": frozenset(),
    "actualite": frozenset(),
}

#: Modeles resolus par type cible. Seul ``mission`` est implemente ; ajouter
#: une entree ici est une decision produit, pas une consequence automatique.
TARGET_MODELS = {"mission": Mission}

TARGET_LABELS = {"mission": "mission"}


class ValidationError(Exception):
    """Erreur de parcours de validation, sans effet en base."""


class CandidateNotFound(ValidationError):
    pass


class DuplicateConflict(ValidationError):
    """Un conflit de nom doit etre traite explicitement avant la decision."""


class IncompatibleTargetType(ValidationError):
    """Le type de candidat et le type de cible ne sont pas compatibles."""


class AmbiguousTarget(ValidationError):
    """Plusieurs entites portent le nom du candidat : la cible est ambigue."""


class NameMismatch(ValidationError):
    """Le nom du candidat ne correspond pas raisonnablement a la cible."""


def _utcnow() -> datetime:
    return datetime.utcnow().replace(microsecond=0)


def _candidate(session: Session, candidate_id: int) -> Candidate:
    candidate = session.get(Candidate, candidate_id)
    if candidate is None:
        raise CandidateNotFound(f"Candidat #{candidate_id} introuvable.")
    return candidate


def _justification(text: str | None, action: str) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) < MIN_JUSTIFICATION:
        raise ValidationError(
            f"Justification obligatoire pour {action} "
            f"({MIN_JUSTIFICATION} caracteres minimum, recu {len(cleaned)})."
        )
    return cleaned


def _require_pending(candidate: Candidate) -> None:
    if candidate.status != PENDING:
        raise ValidationError(
            f"Candidat #{candidate.id} deja decide (statut « {candidate.status} ») : "
            "utiliser reopen_candidate avant une nouvelle decision."
        )


def _record_decision(
    session: Session,
    candidate: Candidate,
    new_status: str,
    note: str,
    justification: str,
    reviewed_by: str,
) -> ChangeLog:
    old_status = candidate.status
    now = _utcnow()
    candidate.status = new_status
    candidate.review_note = note
    candidate.reviewed_at = None if new_status == PENDING else now
    entry = ChangeLog(
        entity_type="candidate",
        entity_id=candidate.id,
        field_name="status",
        old_value=old_status,
        new_value=new_status,
        change_type="validation-candidat",
        detected_at=now,
        confidence="C",
        applied_by=reviewed_by,
        review_status="valide",
        note=justification,
    )
    session.add(entry)
    session.flush()
    return entry


# --------------------------------------------------------------------------
# Garde 1 — compatibilite des types
# --------------------------------------------------------------------------


def resolve_target_type(candidate: Candidate, target_type: str | None = None) -> str:
    """Deduit le type de cible autorise pour un candidat.

    Le type n'est jamais choisi librement : il decoule du ``kind``. Un type
    inconnu, un type sans cible definie ou un type explicitement incompatible
    sont refuses avec un message explicite.
    """
    kind = (candidate.kind or "").strip().lower()
    if kind not in CANDIDATE_KIND_TARGETS:
        raise IncompatibleTargetType(
            f"Type de candidat inconnu « {kind or '(vide)'} » : aucun rapprochement autorise."
        )
    allowed = CANDIDATE_KIND_TARGETS[kind]
    if not allowed:
        raise IncompatibleTargetType(
            f"Un candidat de type « {kind} » n'a aucune cible de rapprochement definie "
            "dans Atlas : decision refusee (utiliser un rejet documente, ou definir "
            "d'abord la regle de correspondance)."
        )
    if target_type is None:
        if len(allowed) > 1:
            raise IncompatibleTargetType(
                f"Candidat « {kind} » : type cible ambigu, preciser parmi "
                f"{', '.join(sorted(allowed))}."
            )
        return next(iter(allowed))
    requested = target_type.strip().lower()
    if requested not in CATALOG_TARGET_TYPES:
        raise IncompatibleTargetType(
            f"Type cible inconnu « {requested} » : aucun rapprochement autorise."
        )
    if requested not in allowed:
        raise IncompatibleTargetType(
            f"Type cible « {requested} » incompatible avec le candidat « {kind} » "
            f"(autorise : {', '.join(sorted(allowed))})."
        )
    return requested


# --------------------------------------------------------------------------
# Garde 2 — coherence du nom
# --------------------------------------------------------------------------


def _aliases(mission: Mission) -> list[str]:
    if not mission.aliases_json:
        return []
    try:
        values = json.loads(mission.aliases_json)
    except (ValueError, TypeError):
        return []
    if not isinstance(values, list):
        return []
    return [str(value) for value in values if str(value).strip()]


def mission_name_labels(mission: Mission) -> dict[str, tuple[str, str]]:
    """Libelles connus d'une mission : forme normalisee -> (libelle, champ)."""
    labels: dict[str, tuple[str, str]] = {}
    for field_name, value in (
        ("name", mission.name),
        ("official_name", mission.official_name),
        ("acronym", mission.acronym),
    ):
        if value and value.strip():
            labels.setdefault(normalize_name(value), (value, field_name))
    for alias in _aliases(mission):
        labels.setdefault(normalize_name(alias), (alias, "alias"))
    return labels


@dataclass(frozen=True)
class NameMatch:
    """Resultat de la comparaison d'un nom de candidat a une cible."""

    verdict: str  # exact | alias | proche | aucun
    score: float
    matched_label: str | None = None
    matched_field: str | None = None
    best_label: str | None = None
    best_score: float = 0.0

    @property
    def accepted_by_default(self) -> bool:
        return self.verdict in {"exact", "alias"}

    @property
    def summary(self) -> str:
        score = f"{round(self.score * 100)} %"
        if self.verdict == "exact":
            return f"exacte ({score}, champ « {self.matched_field} »)"
        if self.verdict == "alias":
            return f"alias reconnu ({score}, champ « {self.matched_field} »)"
        best = f", meilleur libelle « {self.best_label} »" if self.best_label else ""
        if self.verdict == "proche":
            return f"proche mais non identique ({score}{best})"
        return f"aucune correspondance ({score}{best})"


def compare_names(candidate_name: str, mission: Mission) -> NameMatch:
    """Compare un nom de candidat aux libelles d'une mission (fonction pure)."""
    needle = normalize_name(candidate_name or "")
    labels = mission_name_labels(mission)
    if needle and needle in labels:
        label, field_name = labels[needle]
        return NameMatch(
            verdict="exact" if field_name == "name" else "alias",
            score=1.0,
            matched_label=label,
            matched_field=field_name,
            best_label=label,
            best_score=1.0,
        )
    best_label: str | None = None
    best_score = 0.0
    for normalized, (label, _field) in labels.items():
        ratio = difflib.SequenceMatcher(None, needle, normalized).ratio()
        if ratio > best_score:
            best_score, best_label = ratio, label
    verdict = "proche" if best_score >= NAME_PROXIMITY_THRESHOLD else "aucun"
    return NameMatch(
        verdict=verdict,
        score=best_score,
        best_label=best_label,
        best_score=best_score,
    )


def _matching_missions(session: Session, candidate_name: str) -> list[Mission]:
    """Missions dont un libelle egale exactement le nom normalise du candidat."""
    needle = normalize_name(candidate_name or "")
    if not needle:
        return []
    return [
        mission
        for mission in session.scalars(select(Mission))
        if needle in mission_name_labels(mission)
    ]


def candidate_conflicts(session: Session, candidate_id: int) -> dict[str, list[dict]]:
    """Conflits connus : missions homonymes et autres candidats en attente.

    Lecture seule. Sert a documenter une decision, pas a fusionner quoi que ce
    soit automatiquement.
    """
    candidate = _candidate(session, candidate_id)
    needle = normalize_name(candidate.name)
    missions = [
        {
            "id": mission.id,
            "slug": mission.slug,
            "name": mission.name,
            "status": mission.status,
        }
        for mission in _matching_missions(session, candidate.name)
    ]
    pending = [
        {"id": other.id, "name": other.name, "detected_at": other.detected_at.isoformat()}
        for other in session.scalars(select(Candidate).where(Candidate.status == PENDING))
        if other.id != candidate.id and normalize_name(other.name) == needle
    ]
    return {"missions": missions, "candidats_en_attente": pending}


def link_candidate(
    session: Session,
    candidate_id: int,
    target_slug: str,
    justification: str,
    target_type: str | None = None,
    reviewed_by: str = "revue-humaine",
    acknowledge_conflicts: bool = False,
    acknowledge_homonyms: bool = False,
    force_name_mismatch: bool = False,
) -> Candidate:
    """Rapproche un candidat d'une entite existante compatible.

    Le type de cible est deduit du ``candidate.kind`` (garde 1). Le nom du
    candidat doit correspondre exactement a un libelle connu de la cible, ou a
    un alias/acronyme documente (garde 2) ; sinon l'ecart est refuse par defaut
    et doit etre assume explicitement (``force_name_mismatch``) pour figurer
    dans la note.
    """
    candidate = _candidate(session, candidate_id)
    _require_pending(candidate)
    entity_type = resolve_target_type(candidate, target_type)
    reason = _justification(justification, "un rapprochement")

    model = TARGET_MODELS.get(entity_type)
    if model is None:
        raise IncompatibleTargetType(
            f"Aucun rapprochement n'est implemente pour le type cible « {entity_type} »."
        )
    target = session.scalar(select(model).where(model.slug == target_slug))
    if target is None:
        raise ValidationError(
            f"{TARGET_LABELS.get(entity_type, entity_type).capitalize()} inconnue : "
            f"{target_slug}. Aucune decision enregistree."
        )

    conflicts = candidate_conflicts(session, candidate_id)
    if conflicts["candidats_en_attente"] and not acknowledge_conflicts:
        ids = ", ".join(str(row["id"]) for row in conflicts["candidats_en_attente"])
        raise DuplicateConflict(
            f"Autres candidats en attente au meme nom : {ids}. "
            "Reprendre avec acknowledge_conflicts=True pour l'assumer explicitement."
        )

    homonyms = conflicts["missions"]
    if len(homonyms) > 1 and not acknowledge_homonyms:
        labels = ", ".join(f"#{row['id']} {row['slug']}" for row in homonyms)
        raise AmbiguousTarget(
            f"Plusieurs missions portent le nom du candidat : {labels}. "
            "La cible est ambigue : lever l'homonymie ou reprendre avec "
            "acknowledge_homonyms=True en le justifiant."
        )

    match = compare_names(candidate.name, target)
    if not match.accepted_by_default and not force_name_mismatch:
        other = ""
        if homonyms:
            other = " Candidat correspondant a : " + ", ".join(
                f"#{row['id']} {row['slug']}" for row in homonyms
            ) + "."
        raise NameMismatch(
            f"Nom du candidat « {candidate.name} » et cible « {target.name} » : "
            f"correspondance {match.summary}. Rapprochement refuse par defaut ; "
            "corriger la cible, ou reprendre avec force_name_mismatch=True et une "
            f"justification explicite.{other}"
        )

    note = (
        f"Rapprochement avec la {TARGET_LABELS.get(entity_type, entity_type)} "
        f"{target.slug} (#{target.id}). Correspondance de nom : {match.summary}. {reason}"
    )
    if conflicts["candidats_en_attente"]:
        note += " Conflit de candidats homonymes assume explicitement."
    if len(homonyms) > 1:
        note += (
            " Homonymes assumes explicitement : "
            + ", ".join(f"#{row['id']} {row['slug']}" for row in homonyms)
            + "."
        )
    if not match.accepted_by_default:
        note += " Ecart de nom assume explicitement (force_name_mismatch)."
    _record_decision(session, candidate, INTEGRE, note, reason, reviewed_by)
    return candidate


def reject_candidate(
    session: Session,
    candidate_id: int,
    justification: str,
    reviewed_by: str = "revue-humaine",
) -> Candidate:
    """Rejette un candidat avec justification ; aucune donnee n'est supprimee."""
    candidate = _candidate(session, candidate_id)
    _require_pending(candidate)
    reason = _justification(justification, "un rejet")
    _record_decision(session, candidate, REJETE, f"Rejet. {reason}", reason, reviewed_by)
    return candidate


def reopen_candidate(
    session: Session,
    candidate_id: int,
    justification: str,
    reviewed_by: str = "revue-humaine",
) -> Candidate:
    """Remet un candidat en attente ; la decision precedente reste au journal."""
    candidate = _candidate(session, candidate_id)
    if candidate.status not in DECIDED:
        raise ValidationError(
            f"Candidat #{candidate.id} deja en attente : aucune reouverture necessaire."
        )
    reason = _justification(justification, "une reouverture")
    previous = candidate.status
    note = (
        f"Reouverture (decision precedente : {previous}, conservee dans le journal). "
        f"{reason}"
    )
    _record_decision(session, candidate, PENDING, note, reason, reviewed_by)
    return candidate


def candidate_history(session: Session, candidate_id: int) -> list[ChangeLog]:
    """Historique append-only des decisions prises sur un candidat."""
    return list(
        session.scalars(
            select(ChangeLog)
            .where(
                ChangeLog.entity_type == "candidate",
                ChangeLog.entity_id == candidate_id,
            )
            .order_by(ChangeLog.detected_at, ChangeLog.id)
        )
    )
