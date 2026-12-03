"""Notation et evaluation de la fiabilite des sources.

Le niveau A-D qualifie une source ; le verdict qualifie une **information**
selon les sources qui la soutiennent. Les deux ne doivent pas etre confondus.

Regles appliquees (cahier des charges, section 13) :

* A — source primaire officielle (agence, operateur, registre intergouvernemental) ;
* B — archive institutionnelle ou publication scientifique ;
* C — source independante specialisee, a recouper ;
* D — information provisoire ou non verifiee.

Verdicts d'une information :
* ``confirme``    : au moins une source A ou B ;
* ``corrobore``   : au moins deux sources C independantes ;
* ``provisoire``  : une seule source C ;
* ``insuffisant`` : uniquement des sources D ;
* ``sans-source`` : aucune citation.

Une source D ne confirme jamais rien, meme repetee.

Deux echelles sont volontairement separees :

1. le verdict global de l'entite (``Assessment.verdict``) resume l'ensemble de
   ses citations ;
2. l'etat documentaire de **chaque champ critique** (``Assessment.fields``).

Un verdict global positif ne vaut jamais acquittement d'un champ critique non
documente : ``is_acceptable`` refuse une entite dont un champ critique porte
une valeur sans citation, une documentation faible (C isolee ou D) ou une
contradiction signalee. En revanche une absence **qualifiee** (statut
pre-lancement, lacune consignee, date explicitement inconnue) n'est jamais
traitee comme une faute : elle est listee separement.

Le module est en lecture seule.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import (
    Citation,
    Event,
    Launch,
    Mission,
    MissionLaunchDateHistory,
    SpaceObject,
)

LEVEL_LABEL = {
    "A": "Source primaire officielle",
    "B": "Archive institutionnelle ou publication scientifique",
    "C": "Source independante specialisee (a recouper)",
    "D": "Information provisoire ou non verifiee",
}

VERDICT_LABEL = {
    "confirme": "Confirme",
    "corrobore": "Corrobore par plusieurs sources independantes",
    "provisoire": "Provisoire (une seule source independante)",
    "insuffisant": "Insuffisant (sources provisoires uniquement)",
    "sans-source": "Sans source",
}

#: Etats documentaires d'un champ. Ils sont distincts des verdicts : un champ
#: peut etre absent sans que cela constitue une faute documentaire.
FIELD_STATE_LABEL = {
    "documente": "Documente par une source suffisante",
    "documentation-faible": "Documentation faible (source provisoire ou non verifiee)",
    "sans-citation": "Valeur presente mais aucune citation sur ce champ",
    "contradictoire": "Sources en contradiction sur ce champ",
    "absent-justifie": "Absence qualifiee et justifiee",
    "absent-non-justifie": "Absence constatee, motif non documente",
}

#: Etats qui interdisent de declarer l'entite acceptable. Une absence
#: non justifiee n'y figure pas : elle est signalee, pas sanctionnee, afin de
#: ne pas rejeter une entite pour une information qui n'est pas affirmee.
BLOCKING_STATES = frozenset({"sans-citation", "documentation-faible", "contradictoire"})

#: Champs dont une valeur affirmee doit etre citee. ``event.name`` n'y figure
#: pas : c'est un libelle editorial (250 evenements, 250 libelles distincts),
#: pas un fait que la source enonce. Le nom reste obligatoire dans le modele et
#: conserve ses citations eventuelles ; seule l'exigence de citation par champ
#: est levee pour ce libelle par convention.
CRITICAL_FIELDS = {
    "mission": ("name", "status", "launch_actual_at"),
    "space_object": ("name", "cospar_id"),
    "event": ("actual_datetime_utc",),
    "launch": ("launch_datetime_utc", "status"),
}

#: Champs dates dont la qualification (confirmee, previsionnelle, inconnue,
#: contradictoire) doit etre prise en compte dans le diagnostic.
DATE_FIELDS = frozenset({"launch_actual_at", "actual_datetime_utc", "launch_datetime_utc"})

#: Champ libre ou l'absence d'une donnee est explicitement consignee.
GAP_NOTE_FIELDS = {
    "mission": "information_gaps",
    "space_object": "notes",
    "event": "notes",
    "launch": "notes",
}

#: Statuts pour lesquels l'absence de date de lancement reelle est normale :
#: la mission n'a pas encore vole (ou a ete abandonnee avant le tir).
PRE_LAUNCH_STATUSES = frozenset(
    {
        "proposee",
        "annoncee",
        "selectionnee",
        "approuvee",
        "financee",
        "en-developpement",
        "en-attente-de-lancement",
        "reportee",
    }
)
NEVER_LAUNCHED_STATUSES = frozenset({"annulee", "abandonnee"})

#: Qualifications de date qui expliquent une absence de date reelle.
NON_ACTUAL_DATE_QUALIFIERS = frozenset(
    {
        "previsionnelle",
        "annoncee-officiellement",
        "fenetre-de-lancement",
        "indicative",
        "inconnue",
    }
)


@dataclass
class FieldAssessment:
    """Etat documentaire d'un champ critique, sans modifier la donnee."""

    field_name: str
    present: bool
    state: str
    verdict: str
    citations: int = 0
    levels: dict[str, int] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    qualification: str | None = None
    reason: str | None = None

    @property
    def blocking(self) -> bool:
        return self.state in BLOCKING_STATES

    @property
    def label(self) -> str:
        return FIELD_STATE_LABEL[self.state]


@dataclass
class Assessment:
    entity_type: str
    entity_id: int
    verdict: str
    levels: dict[str, int] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)
    fields: dict[str, FieldAssessment] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return VERDICT_LABEL[self.verdict]

    @property
    def blocking_fields(self) -> list[str]:
        return [name for name, item in self.fields.items() if item.blocking]

    @property
    def justified_absences(self) -> list[str]:
        return [
            name
            for name, item in self.fields.items()
            if item.state == "absent-justifie"
        ]

    @property
    def unjustified_absences(self) -> list[str]:
        return [
            name
            for name, item in self.fields.items()
            if item.state == "absent-non-justifie"
        ]

    @property
    def acceptable(self) -> bool:
        """Verdict global positif **et** aucun champ critique bloquant."""
        return self.verdict in {"confirme", "corrobore"} and not self.blocking_fields


MODELS = {
    "mission": Mission,
    "space_object": SpaceObject,
    "event": Event,
    "launch": Launch,
}


def assess_citations(citations: list[Citation]) -> str:
    if not citations:
        return "sans-source"
    levels = [c.source.level for c in citations]
    if "A" in levels:
        return "confirme"
    # Une archive institutionnelle (B) vaut confirmation : c'est un fonds
    # documentaire de reference (GCAT, CelesTrak, publication a comite).
    if "B" in levels:
        return "confirme"
    c_sources = {c.source_id for c in citations if c.source.level == "C"}
    if len(c_sources) >= 2:
        return "corrobore"
    if len(c_sources) == 1:
        return "provisoire"
    return "insuffisant"


def _field_citations(citations: list[Citation], field_name: str) -> list[Citation]:
    """Citations portant explicitement sur le champ, ou sur l'entite entiere."""
    return [c for c in citations if c.field_name in (field_name, "*")]


def _is_present(entity: object, field_name: str) -> bool:
    value = getattr(entity, field_name, None)
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _gap_note(entity_type: str, entity: object) -> str | None:
    note_field = GAP_NOTE_FIELDS.get(entity_type)
    if not note_field:
        return None
    value = getattr(entity, note_field, None)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _date_qualification(
    session: Session, entity_type: str, entity: object, field_name: str
) -> str | None:
    if field_name not in DATE_FIELDS:
        return None
    if entity_type == "event":
        return getattr(entity, "date_qualifier", None)
    if entity_type == "launch":
        return getattr(entity, "date_qualifier", None)
    if entity_type == "mission" and field_name == "launch_actual_at":
        row = session.scalars(
            select(MissionLaunchDateHistory)
            .where(
                MissionLaunchDateHistory.mission_id == entity.id,
                MissionLaunchDateHistory.superseded_at.is_(None),
            )
            .order_by(MissionLaunchDateHistory.recorded_at.desc())
        ).first()
        return row.date_qualifier if row else None
    return None


def _absence_reason(
    session: Session, entity_type: str, entity: object, field_name: str
) -> str | None:
    """Motif documente d'une absence. ``None`` signifie « motif non etabli »."""
    if field_name == "launch_actual_at":
        status = (getattr(entity, "status", "") or "").strip()
        if status in PRE_LAUNCH_STATUSES:
            return f"aucun tir realise (statut « {status} »)"
        if status in NEVER_LAUNCHED_STATUSES:
            return f"mission jamais lancee (statut « {status} »)"
        if _gap_note(entity_type, entity):
            return "lacune consignee dans la fiche"
        return None
    if field_name == "actual_datetime_utc":
        planned = getattr(entity, "planned_date_current", None)
        if planned is not None:
            return "date prevue seulement, realisation non etablie"
        qualifier = (getattr(entity, "date_qualifier", "") or "").strip()
        if qualifier in NON_ACTUAL_DATE_QUALIFIERS:
            return f"date qualifiee « {qualifier} »"
        if _gap_note(entity_type, entity):
            return "lacune consignee dans la fiche"
        return None
    if field_name == "launch_datetime_utc":
        if getattr(entity, "window_start_utc", None) or getattr(entity, "window_end_utc", None):
            return "fenetre de lancement seulement, instant non etabli"
        if _gap_note(entity_type, entity):
            return "lacune consignee dans la fiche"
        return None
    if field_name == "cospar_id":
        if _gap_note(entity_type, entity):
            return "absence d'identifiant consignee dans la fiche"
        qualifier = _date_qualification(session, entity_type, entity, field_name)
        if qualifier:
            return f"qualification « {qualifier} »"
        return None
    if _gap_note(entity_type, entity):
        return "lacune consignee dans la fiche"
    return None


def assess_field(
    session: Session,
    entity_type: str,
    entity: object,
    field_name: str,
    citations: list[Citation],
) -> FieldAssessment:
    """Evalue un champ critique : valeur, citation, qualification, confiance."""
    present = _is_present(entity, field_name)
    scoped = _field_citations(citations, field_name)
    levels: dict[str, int] = {}
    for citation in scoped:
        level = citation.source.level
        levels[level] = levels.get(level, 0) + 1
    sources = sorted({c.source.slug for c in scoped})
    qualification = _date_qualification(session, entity_type, entity, field_name)

    if present and qualification == "contradictoire":
        return FieldAssessment(
            field_name=field_name,
            present=True,
            state="contradictoire",
            verdict=assess_citations(scoped),
            citations=len(scoped),
            levels=levels,
            sources=sources,
            qualification=qualification,
            reason="les sources divergent sur ce champ ; aucune valeur n'est presentee comme certaine",
        )

    if not present:
        reason = _absence_reason(session, entity_type, entity, field_name)
        return FieldAssessment(
            field_name=field_name,
            present=False,
            state="absent-justifie" if reason else "absent-non-justifie",
            verdict="absent",
            citations=len(scoped),
            levels=levels,
            sources=sources,
            qualification=qualification,
            reason=reason,
        )

    if not scoped:
        return FieldAssessment(
            field_name=field_name,
            present=True,
            state="sans-citation",
            verdict="sans-source",
            qualification=qualification,
            reason="valeur affirmee sans citation rattachee a ce champ",
        )

    verdict = assess_citations(scoped)
    state = "documente" if verdict in {"confirme", "corrobore"} else "documentation-faible"
    return FieldAssessment(
        field_name=field_name,
        present=True,
        state=state,
        verdict=verdict,
        citations=len(scoped),
        levels=levels,
        sources=sources,
        qualification=qualification,
        reason=None if state == "documente" else VERDICT_LABEL[verdict],
    )


def assess_entity(session: Session, entity_type: str, entity_id: int) -> Assessment:
    """Evalue une entite globalement **et** champ critique par champ critique."""
    model = MODELS.get(entity_type)
    if model is None:
        raise ValueError(f"Type d'entite inconnu : {entity_type}")
    entity = session.get(model, entity_id)
    if entity is None:
        raise LookupError(f"{entity_type} #{entity_id} introuvable")

    citations = list(
        session.scalars(
            select(Citation).where(
                Citation.entity_type == entity_type, Citation.entity_id == entity_id
            )
        )
    )
    levels: dict[str, int] = {}
    for citation in citations:
        levels[citation.source.level] = levels.get(citation.source.level, 0) + 1

    required = CRITICAL_FIELDS.get(entity_type, ())
    fields = {
        name: assess_field(session, entity_type, entity, name, citations)
        for name in required
    }
    missing = [name for name, item in fields.items() if item.citations == 0]
    return Assessment(
        entity_type=entity_type,
        entity_id=entity_id,
        verdict=assess_citations(citations),
        levels=levels,
        sources=sorted({c.source.slug for c in citations}),
        missing_fields=missing,
        fields=fields,
    )


def is_acceptable(
    verdict: Assessment | str,
    critical: bool = True,
    fields: dict[str, FieldAssessment] | None = None,
) -> bool:
    """Une information critique doit etre confirmee ; le reste tolere le provisoire.

    Un verdict global positif ne suffit jamais : lorsque l'evaluation complote
    (``Assessment``) ou les champs (``fields``) sont fournis, tout champ critique
    non documente, faiblement documente ou contradictoire rend l'entite
    inacceptable. Une absence qualifiee ne bloque pas.
    """
    if isinstance(verdict, Assessment):
        if critical:
            return verdict.acceptable
        return verdict.verdict != "sans-source" and not verdict.blocking_fields

    acceptable_verdict = (
        verdict in {"confirme", "corrobore"} if critical else verdict != "sans-source"
    )
    if not acceptable_verdict:
        return False
    if critical and fields:
        return not any(item.blocking for item in fields.values())
    return True


def entity_summary(session: Session, entity_type: str) -> list[Assessment]:
    model = MODELS[entity_type]
    return [assess_entity(session, entity_type, obj.id) for obj in session.scalars(select(model))]
