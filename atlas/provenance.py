"""Traçabilite : citations, journal de modifications, anomalies.

Regle absolue : aucune donnee importante sans source. Les fonctions de ce
module ne « remplissent » jamais un champ : elles enregistrent qui l'affirme.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Iterable

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from atlas.config import (
    ANOMALY_REVIEW_TERMINAL,
    MISSION_DATE_KINDS,
    MISSION_FORECAST_STATUSES,
)
from atlas.dates import validate_precision
from atlas.models import (
    Anomaly,
    ChangeLog,
    Citation,
    Event,
    EventDateHistory,
    Launch,
    Mission,
    MissionLaunchDateHistory,
    MissionPhase,
    MissionStatusHistory,
    Source,
    SpaceObject,
)
from atlas.text import fingerprint


def iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def get_source(session: Session, slug: str) -> Source:
    source = session.scalar(select(Source).where(Source.slug == slug))
    if source is None:
        raise KeyError(f"Source inconnue : {slug}. Enregistrez-la d'abord dans le registre.")
    return source


def cite(
    session: Session,
    entity_type: str,
    entity_id: int,
    source_slug: str,
    field_name: str = "*",
    note: str | None = None,
    confidence: str | None = None,
) -> Citation:
    """Relie un champ d'une entite a une source. Idempotent par (entite, champ, source)."""
    source = get_source(session, source_slug)
    existing = session.scalar(
        select(Citation).where(
            Citation.entity_type == entity_type,
            Citation.entity_id == entity_id,
            Citation.field_name == field_name,
            Citation.source_id == source.id,
        )
    )
    if existing:
        if note:
            existing.note = note
        return existing
    citation = Citation(
        entity_type=entity_type,
        entity_id=entity_id,
        field_name=field_name,
        source_id=source.id,
        note=note,
        confidence=confidence or source.level,
        retrieved_at=datetime.utcnow().replace(microsecond=0),
    )
    session.add(citation)
    session.flush()
    return citation


def citations_for(session: Session, entity_type: str, entity_id: int) -> list[Citation]:
    return list(
        session.scalars(
            select(Citation).where(
                Citation.entity_type == entity_type, Citation.entity_id == entity_id
            )
        )
    )


def record_change(
    session: Session,
    entity_type: str,
    entity_id: int,
    field_name: str,
    old_value: Any,
    new_value: Any,
    change_type: str = "modification",
    source_slug: str | None = None,
    confidence: str = "D",
    applied_by: str = "system",
    review_status: str = "a-valider",
    note: str | None = None,
) -> ChangeLog:
    """Journalise une modification sans jamais l'appliquer implicitement."""
    source_id = None
    if source_slug:
        source_id = get_source(session, source_slug).id
    entry = ChangeLog(
        entity_type=entity_type,
        entity_id=entity_id,
        field_name=field_name,
        old_value=iso(old_value),
        new_value=iso(new_value),
        change_type=change_type,
        detected_at=datetime.utcnow().replace(microsecond=0),
        source_id=source_id,
        confidence=confidence,
        applied_by=applied_by,
        review_status=review_status,
        note=note,
    )
    session.add(entry)
    session.flush()
    return entry


def record_event_date_change(
    session: Session,
    event: Event,
    field_name: str,
    new_value: Any,
    source_slug: str | None = None,
    confidence: str = "D",
    reason: str | None = None,
) -> EventDateHistory:
    """Conserve l'ancienne date avant d'appliquer la nouvelle (section 5)."""
    old_value = getattr(event, field_name)
    history = EventDateHistory(
        event_id=event.id,
        field_name=field_name,
        old_value=iso(old_value),
        new_value=iso(new_value),
        detected_at=datetime.utcnow().replace(microsecond=0),
        source_id=get_source(session, source_slug).id if source_slug else None,
        confidence=confidence,
        reason=reason,
    )
    session.add(history)
    setattr(event, field_name, new_value)
    session.flush()
    return history


def upsert_anomaly(
    session: Session,
    kind: str,
    title: str,
    detail: str | None = None,
    evidence: str | None = None,
    priority: str = "moyenne",
    entity_type: str | None = None,
    entity_id: int | None = None,
    related_entity_id: int | None = None,
    source_slug: str | None = None,
) -> Anomaly:
    """Cree ou met a jour une anomalie identifiee par son empreinte.

    Une anomalie existante n'est jamais supprimee ; son statut peut passer a
    « resolue » par une action humaine documentee.
    """
    fp = fingerprint(kind, entity_type or "", entity_id or "", title)
    anomaly = session.scalar(select(Anomaly).where(Anomaly.fingerprint == fp))
    now = datetime.utcnow().replace(microsecond=0)
    source_id = get_source(session, source_slug).id if source_slug else None
    if anomaly:
        anomaly.last_analyzed_at = now
        anomaly.detail = detail or anomaly.detail
        if related_entity_id is not None:
            anomaly.related_entity_id = related_entity_id
        # Une alerte de similarite deja tranchee sur pieces ne doit pas etre
        # rouverte par une simple passe algorithmique. Les anomalies non
        # revues, elles, sont rouvertes des que le controle les retrouve.
        if anomaly.status == "resolue" and anomaly.review_status not in ANOMALY_REVIEW_TERMINAL:
            anomaly.status = "ouverte"
        return anomaly
    anomaly = Anomaly(
        fingerprint=fp,
        kind=kind,
        priority=priority,
        entity_type=entity_type,
        entity_id=entity_id,
        related_entity_id=related_entity_id,
        title=title,
        detail=detail,
        evidence=evidence,
        source_id=source_id,
        status="ouverte",
        detected_at=now,
        last_analyzed_at=now,
    )
    session.add(anomaly)
    session.flush()
    return anomaly


def unresolved_anomalies(session: Session) -> list[Anomaly]:
    return list(
        session.scalars(select(Anomaly).where(Anomaly.status != "resolue").order_by(Anomaly.priority))
    )


def record_mission_status_change(
    session: Session,
    mission: Mission,
    new_status: str,
    reason: str,
    source_slug: str | None = None,
    confidence: str = "C",
    changed_at: datetime | None = None,
) -> MissionStatusHistory:
    """Conserve l'ancien statut, le nouveau et la raison documentee."""
    old_status = mission.status
    when = changed_at or datetime.utcnow().replace(microsecond=0)
    source = get_source(session, source_slug) if source_slug else None
    history = MissionStatusHistory(
        mission_id=mission.id,
        old_status=old_status,
        new_status=new_status,
        changed_at=when,
        reason=reason,
        source_id=source.id if source else None,
        confidence=confidence,
    )
    session.add(history)
    session.add(
        ChangeLog(
            entity_type="mission",
            entity_id=mission.id,
            field_name="status",
            old_value=old_status,
            new_value=new_status,
            change_type="statut",
            detected_at=when,
            source_id=source.id if source else None,
            confidence=confidence,
            applied_by="revue-humaine",
            review_status="valide",
            note=reason,
        )
    )
    mission.status = new_status
    session.flush()
    return history


def record_mission_date(
    session: Session,
    mission: Mission,
    date_value: date | None,
    date_kind: str,
    reason: str,
    source_slug: str,
    published_at: date | None = None,
    qualifier: str = "previsionnelle",
    confidence: str = "C",
    precision: str = "jour",
    status: str | None = None,
) -> MissionLaunchDateHistory:
    """Enregistre une annonce, une prevision ou un report avec sa source.

    Une date ne peut pas etre enregistree sans source. ``published_at`` est la
    date de publication de la source (nullable si elle n'est pas documentee,
    mais alors signalable par l'audit). Les valeurs successives ne sont jamais
    ecrasees : l'ancienne ligne reste avec ``superseded_at``.
    """
    if date_kind not in MISSION_DATE_KINDS:
        raise ValueError(f"Type de date inconnu : {date_kind}")
    if not source_slug:
        raise ValueError("Une date historique doit citer une source (source_slug).")
    if date_value is None:
        raise ValueError("Une date historique ne peut pas etre nulle.")
    precision = validate_precision(precision)
    if status is None:
        status = {
            "annonce-initiale": "annoncee",
            "date-reelle": "realisee",
            "report": "reportee",
        }.get(date_kind, "previsionnelle")
    if status not in MISSION_FORECAST_STATUSES:
        raise ValueError(f"Statut de prevision inconnu : {status}")

    if date_kind == "annonce-initiale":
        active_kinds = ("annonce-initiale",)
    elif date_kind == "date-reelle":
        active_kinds = ("date-reelle",)
    else:
        active_kinds = ("previsionnelle", "report")
    previous = session.scalars(
        select(MissionLaunchDateHistory).where(
            MissionLaunchDateHistory.mission_id == mission.id,
            MissionLaunchDateHistory.superseded_at.is_(None),
            MissionLaunchDateHistory.date_kind.in_(active_kinds),
        )
    ).all()
    now = datetime.utcnow().replace(microsecond=0)
    for row in previous:
        row.superseded_at = now

    source = get_source(session, source_slug)
    if date_kind == "annonce-initiale":
        field_name = "announced_at"
    elif date_kind == "date-reelle":
        field_name = "launch_actual_at"
    else:
        field_name = "launch_planned_at"
    old_value = getattr(mission, field_name)
    history = MissionLaunchDateHistory(
        mission_id=mission.id,
        planned_date=date_value,
        date_precision=precision,
        status=status,
        date_qualifier=qualifier,
        date_kind=date_kind,
        source_id=source.id,
        published_at=published_at,
        confidence=confidence,
        recorded_at=now,
        reason=reason,
    )
    session.add(history)
    session.add(
        ChangeLog(
            entity_type="mission",
            entity_id=mission.id,
            field_name=field_name,
            old_value=iso(old_value),
            new_value=iso(date_value),
            change_type=f"date-{date_kind}",
            detected_at=now,
            source_id=source.id,
            confidence=confidence,
            applied_by="revue-humaine",
            review_status="valide",
            note=reason,
        )
    )
    setattr(mission, field_name, date_value)
    if date_kind == "date-reelle":
        mission.launch_actual_precision = precision
    elif date_kind != "annonce-initiale":
        mission.launch_planned_precision = precision
    session.flush()
    return history


def record_mission_launch_date(
    session: Session,
    mission: Mission,
    planned_date: date | None,
    reason: str,
    source_slug: str | None = None,
    qualifier: str = "previsionnelle",
    confidence: str = "C",
    published_at: date | None = None,
    date_kind: str = "previsionnelle",
    precision: str = "jour",
    status: str | None = None,
) -> MissionLaunchDateHistory:
    """Compatibilite : enregistre une date previsionnelle sourcee."""
    return record_mission_date(
        session,
        mission,
        planned_date,
        date_kind=date_kind,
        reason=reason,
        source_slug=source_slug or "",
        published_at=published_at,
        qualifier=qualifier,
        confidence=confidence,
        precision=precision,
        status=status,
    )


def mission_history(session: Session, mission_id: int) -> dict[str, list]:
    """Historique complet consultable : statuts, dates previsionnelles, phases."""
    statuses = list(
        session.scalars(
            select(MissionStatusHistory)
            .where(MissionStatusHistory.mission_id == mission_id)
            .order_by(MissionStatusHistory.changed_at)
        )
    )
    dates = list(
        session.scalars(
            select(MissionLaunchDateHistory)
            .where(MissionLaunchDateHistory.mission_id == mission_id)
            .order_by(MissionLaunchDateHistory.recorded_at)
        )
    )
    phases = list(
        session.scalars(
            select(MissionPhase)
            .where(MissionPhase.mission_id == mission_id)
            .order_by(MissionPhase.start_date)
        )
    )
    return {"statuts": statuses, "dates_previsionnelles": dates, "phases": phases}


def _delete_polymorphic_citations(mapper, connection, target):
    """Empeche les citations de survivre a la suppression de leur entite."""
    entity_type = {
        Mission: "mission",
        SpaceObject: "space_object",
        Event: "event",
        Launch: "launch",
    }.get(type(target))
    if not entity_type:
        return
    connection.execute(
        Citation.__table__.delete().where(
            Citation.entity_type == entity_type,
            Citation.entity_id == target.id,
        )
    )


def _move_polymorphic_citations(mapper, connection, target):
    """Suit une entite si son identifiant change, pour ne pas casser ses citations."""
    history = inspect(target).attrs.id.history
    if not history.has_changes() or not history.deleted:
        return
    entity_type = {
        Mission: "mission",
        SpaceObject: "space_object",
        Event: "event",
        Launch: "launch",
    }.get(type(target))
    if not entity_type:
        return
    old_id = history.deleted[0]
    connection.execute(
        Citation.__table__.update()
        .where(Citation.entity_type == entity_type, Citation.entity_id == old_id)
        .values(entity_id=target.id)
    )


for _model in (Mission, SpaceObject, Event, Launch):
    event.listen(_model, "before_delete", _delete_polymorphic_citations)
    event.listen(_model, "before_update", _move_polymorphic_citations)


def missing_source_fields(
    session: Session, entity_type: str, entity_id: int, required_fields: Iterable[str]
) -> list[str]:
    """Liste les champs obligatoires non couverts par au moins une citation."""
    covered = {
        c.field_name
        for c in citations_for(session, entity_type, entity_id)
    }
    if "*" in covered:
        return []
    return [f for f in required_fields if f not in covered]


def citations_dump(session: Session, entity_type: str, entity_id: int) -> str:
    rows = [
        {
            "source": c.source.slug,
            "level": c.source.level,
            "field": c.field_name,
            "note": c.note,
            "url": c.source.url,
        }
        for c in citations_for(session, entity_type, entity_id)
    ]
    return json.dumps(rows, ensure_ascii=False, indent=2)
