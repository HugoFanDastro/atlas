"""Couche de lecture partagee par l'interface web, Excel et les rapports.

Aucune logique d'ecriture ici : ces fonctions ne font que restituer la base,
ce qui garantit que l'interface et les exports montrent la meme verite.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from atlas.models import (
    Alert,
    Anomaly,
    Candidate,
    ChangeLog,
    Citation,
    CollectionRun,
    Country,
    Destination,
    Event,
    ExternalLink,
    Instrument,
    InstrumentOrganisation,
    Launch,
    Mission,
    MissionInstrument,
    MissionLaunchDateHistory,
    MissionObjective,
    MissionOrganisation,
    MissionPhase,
    MissionStatusHistory,
    ObjectMission,
    Organisation,
    Programme,
    Source,
    SpaceObject,
)
from atlas.config import INSTRUMENT_CLASS_LABELS
from atlas.dates import format_date


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _event_date_value(value: Any, precision: str | None) -> str | None:
    """Valeur brute lisible sans inventer de minuit ni de jour certain.

    La base conserve une date canonique complete pour trier. Les sorties, elles,
    ne doivent pas transformer un jour calendaire inconnu en instant UTC a
    00:00, ni un mois en 1er du mois. Pour ``heure``, l'instant complet est
    conserve ; sinon la valeur est ramenee au niveau de precision annonce.
    """
    if value is None or precision == "inconnue":
        return None
    if precision == "heure":
        return _iso(value)
    if precision == "mois":
        return f"{value.year:04d}-{value.month:02d}"
    if precision == "annee":
        return f"{value.year:04d}"
    if isinstance(value, datetime):
        return value.date().isoformat()
    return value.isoformat()


def dashboard_metrics(session: Session, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.utcnow()
    missions = list(session.scalars(select(Mission)))
    status_counts: dict[str, int] = {}
    for mission in missions:
        status_counts[mission.status] = status_counts.get(mission.status, 0) + 1

    def count(*statuses: str) -> int:
        return sum(status_counts.get(s, 0) for s in statuses)

    upcoming = session.scalar(
        select(func.count())
        .select_from(Event)
        .where(Event.planned_date_current.is_not(None), Event.planned_date_current >= now.date())
    ) or 0
    recent_changes = session.scalar(
        select(func.count())
        .select_from(ChangeLog)
        .where(ChangeLog.detected_at >= now - timedelta(days=30))
    ) or 0
    open_anomalies = session.scalar(
        select(func.count()).select_from(Anomaly).where(Anomaly.status != "resolue")
    ) or 0
    pending_candidates = session.scalar(
        select(func.count()).select_from(Candidate).where(Candidate.status == "en-attente")
    ) or 0
    broken_sources = session.scalar(
        select(func.count())
        .select_from(Source)
        .where(Source.last_checked_at.is_not(None), Source.last_http_status.is_(None))
    ) or 0
    history_start = datetime(1957, 10, 4)
    history_end = datetime(1964, 12, 31, 23, 59, 59)
    historical_orbital = session.scalar(
        select(func.count()).select_from(Launch).where(
            Launch.launch_type == "tir-orbital",
            Launch.launch_datetime_utc >= history_start,
            Launch.launch_datetime_utc <= history_end,
        )
    ) or 0
    historical_suborbital = session.scalar(
        select(func.count()).select_from(Launch).where(
            Launch.launch_type == "tir-suborbital",
            Launch.launch_datetime_utc >= history_start,
            Launch.launch_datetime_utc <= history_end,
        )
    ) or 0
    historical_ground = session.scalar(
        select(func.count()).select_from(Launch).where(
            Launch.launch_type == "essai-au-sol",
            Launch.launch_datetime_utc >= history_start,
            Launch.launch_datetime_utc <= history_end,
        )
    ) or 0
    # Le perimetre des evenements suit celui des lots : une mission de
    # 1957-1964 peut avoir un evenement posterieur (fin de mission), qui reste
    # rattache au lot. Un simple filtre sur la date de l'evenement fausserait
    # le total de 215 evenements historiques.
    from atlas.audit.coverage import mission_reference_date
    history_start_date = date(1957, 10, 4)
    history_end_date = date(1964, 12, 31)
    historical_events = sum(
        1
        for event in session.scalars(select(Event))
        if event.mission is not None
        and (reference := mission_reference_date(event.mission)) is not None
        and history_start_date <= reference <= history_end_date
    )
    return {
        "missions_total": len(missions),
        "missions_actives": count("en-cours", "en-vol", "prolongee"),
        "missions_futures": count(
            "proposee", "annoncee", "selectionnee", "approuvee", "financee",
            "en-developpement", "en-attente-de-lancement", "reportee",
        ),
        "missions_terminees": count("terminee"),
        "missions_annulees": count("annulee", "abandonnee"),
        "missions_echecs": count("echec", "echec-partiel"),
        "missions_sans_date": sum(
            1 for m in missions if not m.launch_actual_at and not m.launch_planned_at
        ),
        "status_counts": status_counts,
        "objects_total": session.scalar(select(func.count()).select_from(SpaceObject)) or 0,
        "launches_total": session.scalar(select(func.count()).select_from(Launch)) or 0,
        "orbital_launches": session.scalar(
            select(func.count()).select_from(Launch).where(Launch.launch_type == "tir-orbital")
        ) or 0,
        "suborbital_launches": session.scalar(
            select(func.count()).select_from(Launch).where(Launch.launch_type == "tir-suborbital")
        ) or 0,
        "ground_tests": session.scalar(
            select(func.count()).select_from(Launch).where(Launch.launch_type == "essai-au-sol")
        ) or 0,
        # Périmètre explicite : les deux lots historiques 1957-1959 et
        # 1960-1964, distincts des missions préexistantes hors période.
        "orbital_launches_1957_1964": historical_orbital,
        "suborbital_launches_1957_1964": historical_suborbital,
        "ground_tests_1957_1964": historical_ground,
        "events_1957_1964": historical_events,
        "events_total": session.scalar(select(func.count()).select_from(Event)) or 0,
        "events_sans_date": session.scalar(
            select(func.count())
            .select_from(Event)
            .where(Event.actual_datetime_utc.is_(None), Event.planned_date_current.is_(None))
        )
        or 0,
        "sources_total": session.scalar(select(func.count()).select_from(Source)) or 0,
        "sources_checked": session.scalar(
            select(func.count()).select_from(Source).where(Source.last_checked_at.is_not(None))
        ) or 0,
        "sources_broken": broken_sources,
        "upcoming_events": upcoming,
        "recent_changes_30d": recent_changes,
        "open_anomalies": open_anomalies,
        "pending_candidates": pending_candidates,
        "pending_alerts": session.scalar(
            select(func.count()).select_from(Alert).where(Alert.status == "planifiee")
        ) or 0,
        "citations_total": session.scalar(select(func.count()).select_from(Citation)) or 0,
    }


def mission_rows(
    session: Session,
    search: str | None = None,
    status: str | None = None,
    agency: str | None = None,
    country: str | None = None,
    category: str | None = None,
    programme: str | None = None,
    destination: str | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
) -> list[dict[str, Any]]:
    stmt = (
        select(
            Mission,
            Programme.name.label("programme_name"),
            Organisation.name.label("agency_name"),
            Organisation.acronym.label("agency_acronym"),
            Country.name_fr.label("country_name"),
            Destination.name.label("destination_name"),
        )
        .outerjoin(Programme, Mission.programme_id == Programme.id)
        .outerjoin(Organisation, Mission.lead_organisation_id == Organisation.id)
        .outerjoin(Country, Organisation.country_id == Country.id)
        .outerjoin(Destination, Mission.destination_id == Destination.id)
        .order_by(Mission.launch_actual_at.is_(None), Mission.launch_actual_at, Mission.name)
    )
    if search:
        pattern = f"%{search.lower()}%"
        stmt = stmt.where(
            func.lower(Mission.name).like(pattern)
            | func.lower(func.coalesce(Mission.official_name, "")).like(pattern)
            | func.lower(func.coalesce(Mission.acronym, "")).like(pattern)
            | func.lower(func.coalesce(Mission.aliases_json, "")).like(pattern)
        )
    if status:
        stmt = stmt.where(Mission.status == status)
    if agency:
        stmt = stmt.where(Organisation.slug == agency)
    if country:
        stmt = stmt.where(Country.iso2 == country)
    if category:
        stmt = stmt.where(Mission.category == category)
    if programme:
        stmt = stmt.where(Programme.slug == programme)
    if destination:
        stmt = stmt.where(Destination.slug == destination)
    if year_min:
        stmt = stmt.where(Mission.launch_actual_at >= date(year_min, 1, 1))
    if year_max:
        stmt = stmt.where(Mission.launch_actual_at <= date(year_max, 12, 31))

    rows = []
    for mission, programme_name, agency_name, agency_acronym, country_name, destination_name in session.execute(stmt):
        rows.append(
            {
                "id": mission.id,
                "slug": mission.slug,
                "nom": mission.name,
                "nom_officiel": mission.official_name,
                "acronyme": mission.acronym,
                "programme": programme_name,
                "agence": agency_name,
                "agence_sigle": agency_acronym,
                "pays": country_name,
                "categorie": mission.category,
                "sous_categorie": mission.subcategory,
                "type": mission.mission_type,
                "destination": destination_name,
                "statut": mission.status,
                "issue": mission.outcome,
                "phase": mission.phase,
                "lancement": _iso(mission.launch_actual_at),
                "lancement_prevu": _iso(mission.launch_planned_at),
                "lancement_prevu_affiche": format_date(
                    mission.launch_planned_at, mission.launch_planned_precision
                ),
                "precision_lancement_prevu": mission.launch_planned_precision,
                "lancement_affiche": format_date(
                    mission.launch_actual_at, mission.launch_actual_precision
                ),
                "precision_lancement": mission.launch_actual_precision,
                "fin": _iso(mission.end_actual_at),
                "fin_affichee": format_date(mission.end_actual_at, mission.end_actual_precision),
                "precision_fin": mission.end_actual_precision,
                "confiance": mission.confidence,
                "derniere_verification": _iso(mission.last_verified_at),
                "description": mission.description,
                "objectifs": mission.objectives_primary,
                "objectif_principal": mission.objectives_primary,
                "objectif_secondaire": mission.objectives_secondary,
                "questions": mission.science_questions,
                "questions_scientifiques": mission.science_questions,
                "operations": mission.operations_summary,
                "resultats_attendus": mission.expected_results,
                "resultats": mission.results,
                "resultats_obtenus": mission.results,
                "architecture": mission.architecture_summary,
                "lacunes": mission.information_gaps,
                "sans_date": not mission.launch_actual_at and not mission.launch_planned_at,
                "motif_absence_objet": mission.object_absence_reason,
                "note_absence_objet": mission.object_absence_note,
            }
        )
    return rows


def missions_without_sources(session: Session) -> list[Mission]:
    cited = {c.entity_id for c in session.scalars(select(Citation).where(Citation.entity_type == "mission"))}
    return [m for m in session.scalars(select(Mission)) if m.id not in cited]


def mission_detail(session: Session, slug: str) -> dict[str, Any] | None:
    mission = session.scalar(select(Mission).where(Mission.slug == slug))
    if mission is None:
        return None
    programme = session.get(Programme, mission.programme_id) if mission.programme_id else None
    agency = session.get(Organisation, mission.lead_organisation_id) if mission.lead_organisation_id else None
    destination = session.get(Destination, mission.destination_id) if mission.destination_id else None

    partners = []
    for link in session.scalars(select(MissionOrganisation).where(MissionOrganisation.mission_id == mission.id)):
        org = session.get(Organisation, link.organisation_id)
        partners.append({"organisation": org.name if org else "?", "role": link.role, "note": link.note})

    objects = []
    for obj in session.scalars(select(SpaceObject).where(SpaceObject.mission_id == mission.id)):
        objects.append(
            {
                "nom": obj.name,
                "type": obj.object_type,
                "cospar": obj.cospar_id,
                "norad": obj.norad_id,
                "statut": obj.status,
                "masse_kg": obj.mass_kg,
                "slug": obj.slug,
            }
        )

    events = []
    for event in sorted(
        session.scalars(select(Event).where(Event.mission_id == mission.id)),
        key=lambda e: (e.actual_datetime_utc or datetime.max),
    ):
        events.append(
            {
                "id": event.id,
                "type": event.event_type,
                "nom": event.name,
                "description": event.description,
                "date": _event_date_value(
                    event.actual_datetime_utc or event.planned_date_current,
                    event.date_precision,
                ),
                "date_affichee": format_date(
                    event.actual_datetime_utc or event.planned_date_current,
                    event.date_precision,
                ),
                "precision": event.date_precision,
                "fuseau": event.timezone,
                "qualification": event.date_qualifier,
                "confirmation": event.confirmation_status,
                "source": event.primary_source.title if event.primary_source else None,
                "source_url": event.primary_source.url if event.primary_source else None,
                "importance": event.importance,
            }
        )

    citations = [
        {
            "champ": c.field_name,
            "source": c.source.title,
            "niveau": c.source.level,
            "url": c.source.url,
            "note": c.note,
        }
        for c in session.scalars(
            select(Citation).where(Citation.entity_type == "mission", Citation.entity_id == mission.id)
        )
    ]
    statuts = [
        {
            "ancien": row.old_status,
            "nouveau": row.new_status,
            "date": _iso(row.changed_at),
            "raison": row.reason,
            "source": row.source.title if row.source else None,
            "confiance": row.confidence,
        }
        for row in session.scalars(
            select(MissionStatusHistory)
            .where(MissionStatusHistory.mission_id == mission.id)
            .order_by(MissionStatusHistory.changed_at)
        )
    ]
    dates_previsionnelles = [
        {
            "date": _iso(row.planned_date),
            "date_affichee": format_date(row.planned_date, row.date_precision),
            "precision": row.date_precision,
            "statut": row.status,
            "type": row.date_kind,
            "qualification": row.date_qualifier,
            "publication_source": _iso(row.published_at),
            "confiance": row.confidence,
            "enregistree": _iso(row.recorded_at),
            "remplacee": _iso(row.superseded_at),
            "raison": row.reason,
            "source": row.source.title if row.source else None,
        }
        for row in session.scalars(
            select(MissionLaunchDateHistory)
            .where(MissionLaunchDateHistory.mission_id == mission.id)
            .order_by(MissionLaunchDateHistory.recorded_at)
        )
    ]
    phases = [
        {
            "phase": row.phase,
            "debut": _iso(row.start_date),
            "fin": _iso(row.end_date),
            "note": row.note,
            "source": row.source.title if row.source else None,
        }
        for row in session.scalars(
            select(MissionPhase).where(MissionPhase.mission_id == mission.id).order_by(MissionPhase.start_date)
        )
    ]
    objectifs = [
        {
            "id": row.id,
            "type": row.objective_type,
            "etape": row.stage,
            "objectif": row.description,
            "source": row.source.title if row.source else None,
            "source_url": row.source.url if row.source else None,
            "confiance": row.confidence,
        }
        for row in session.scalars(
            select(MissionObjective)
            .where(MissionObjective.mission_id == mission.id)
            .order_by(MissionObjective.id)
        )
    ]
    stage_order = {"initial": 0, "revise": 1, "atteint": 2}
    objectifs.sort(key=lambda row: (stage_order.get(row["etape"], 9), row["type"], row["id"]))
    instruments = _mission_instruments(session, mission.id)
    liens = external_link_rows(session, "mission", mission.id)
    return {
        "mission": mission,
        "programme": programme,
        "agence": agency,
        "destination": destination,
        "partenaires": partners,
        "objets": objects,
        "evenements": events,
        "citations": citations,
        "statuts": statuts,
        "dates_previsionnelles": dates_previsionnelles,
        "phases": phases,
        "objectifs": objectifs,
        "instruments": instruments,
        "liens": liens,
    }


def _mission_instruments(session: Session, mission_id: int) -> list[dict[str, Any]]:
    rows = []
    for link in session.scalars(
        select(MissionInstrument).where(MissionInstrument.mission_id == mission_id)
    ):
        instrument = session.get(Instrument, link.instrument_id)
        obj = session.get(SpaceObject, link.space_object_id) if link.space_object_id else None
        developers = []
        for org_link in session.scalars(
            select(InstrumentOrganisation).where(
                InstrumentOrganisation.instrument_id == link.instrument_id
            )
        ):
            org = session.get(Organisation, org_link.organisation_id)
            if org:
                developers.append(f"{org.acronym or org.name} ({org_link.role})")
        rows.append(
            {
                "id": instrument.id if instrument else None,
                "slug": instrument.slug if instrument else None,
                "nom": instrument.name if instrument else None,
                "acronyme": instrument.acronym if instrument else None,
                "type": instrument.instrument_type if instrument else None,
                "classe": instrument.component_class if instrument else None,
                "classe_label": INSTRUMENT_CLASS_LABELS.get(
                    instrument.component_class, instrument.component_class
                ) if instrument else None,
                "parent": instrument.parent.name if instrument and instrument.parent else None,
                "parent_slug": instrument.parent.slug if instrument and instrument.parent else None,
                "statut": instrument.status if instrument else None,
                "plateforme": obj.name if obj else None,
                "role": link.role,
                "principe": instrument.principle if instrument else None,
                "mesure": instrument.measurement if instrument else None,
                "objectif": instrument.science_objective if instrument else None,
                "developpeurs": ", ".join(developers) or "non documente",
                "source": instrument.primary_source.title if instrument and instrument.primary_source else None,
                "source_url": instrument.primary_source.url if instrument and instrument.primary_source else None,
                "note": link.note,
            }
        )
    return sorted(rows, key=lambda r: (r["nom"] or ""))


def external_link_rows(session: Session, entity_type: str, entity_id: int) -> list[dict[str, Any]]:
    rows = []
    for link in session.scalars(
        select(ExternalLink).where(
            ExternalLink.entity_type == entity_type,
            ExternalLink.entity_id == entity_id,
        ).order_by(ExternalLink.link_type, ExternalLink.title)
    ):
        rows.append(
            {
                "id": link.id,
                "titre": link.title,
                "type": link.link_type,
                "url": link.url,
                "editeur": link.publisher,
                "officiel": link.is_official,
                "verifie_le": _iso(link.verified_at),
                "http": link.http_status,
                "resultat": link.verification_result,
                "pertinence": link.relevance,
                "url_finale": link.final_url,
                "type_contenu": link.content_type,
                "pdf": link.is_pdf,
                "source": link.source.title if link.source else None,
            }
        )
    return rows


def instrument_rows(
    session: Session,
    search: str | None = None,
    status: str | None = None,
    component_class: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(Instrument).order_by(Instrument.name)
    if search:
        pattern = f"%{search.lower()}%"
        stmt = stmt.where(
            func.lower(Instrument.name).like(pattern)
            | func.lower(func.coalesce(Instrument.acronym, "")).like(pattern)
            | func.lower(func.coalesce(Instrument.instrument_type, "")).like(pattern)
            | func.lower(func.coalesce(Instrument.component_class, "")).like(pattern)
        )
    if status:
        stmt = stmt.where(Instrument.status == status)
    if component_class:
        stmt = stmt.where(Instrument.component_class == component_class)
    rows = []
    for instrument in session.scalars(stmt):
        links = list(
            session.scalars(
                select(MissionInstrument).where(MissionInstrument.instrument_id == instrument.id)
            )
        )
        missions = []
        platforms = []
        for link in links:
            mission = session.get(Mission, link.mission_id)
            obj = session.get(SpaceObject, link.space_object_id) if link.space_object_id else None
            if mission:
                missions.append(mission.name)
            if obj:
                platforms.append(obj.name)
        developers = []
        for org_link in session.scalars(
            select(InstrumentOrganisation).where(
                InstrumentOrganisation.instrument_id == instrument.id
            )
        ):
            org = session.get(Organisation, org_link.organisation_id)
            if org:
                developers.append(org.acronym or org.name)
        rows.append(
            {
                "id": instrument.id,
                "slug": instrument.slug,
                "nom": instrument.name,
                "acronyme": instrument.acronym,
                "type": instrument.instrument_type,
                "classe": instrument.component_class,
                "classe_label": INSTRUMENT_CLASS_LABELS.get(
                    instrument.component_class, instrument.component_class
                ),
                "parent": instrument.parent.name if instrument.parent else None,
                "parent_slug": instrument.parent.slug if instrument.parent else None,
                "statut": instrument.status,
                "missions": ", ".join(sorted(set(missions))),
                "plateformes": ", ".join(sorted(set(platforms))),
                "developpeurs": ", ".join(sorted(set(developers))),
                "principe": instrument.principle,
                "mesure": instrument.measurement,
                "objectif": instrument.science_objective,
                "source": instrument.primary_source.title if instrument.primary_source else None,
                "source_url": instrument.primary_source.url if instrument.primary_source else None,
            }
        )
    return rows


def agency_rows(session: Session) -> list[dict[str, Any]]:
    rows = []
    for org in session.scalars(select(Organisation).order_by(Organisation.name)):
        lead_ids = set(
            session.scalars(select(Mission.id).where(Mission.lead_organisation_id == org.id))
        )
        partner_ids = set(
            session.scalars(
                select(MissionOrganisation.mission_id).where(
                    MissionOrganisation.organisation_id == org.id
                )
            )
        )
        programmes = session.scalar(
            select(func.count()).select_from(Programme).where(Programme.organisation_id == org.id)
        ) or 0
        rows.append(
            {
                "id": org.id,
                "slug": org.slug,
                "nom": org.name,
                "sigle": org.acronym,
                "type": org.org_type,
                "pays": org.country.name_fr if org.country else None,
                "site": org.website,
                "description": org.description,
                "missions": len(lead_ids | partner_ids),
                "programmes": programmes,
                "liens": external_link_rows(session, "organisation", org.id),
            }
        )
    return rows


def object_rows(session: Session, search: str | None = None, object_type: str | None = None) -> list[dict[str, Any]]:
    stmt = (
        select(SpaceObject, Organisation.acronym, Launch.name, Mission.name)
        .outerjoin(Organisation, SpaceObject.operator_organisation_id == Organisation.id)
        .outerjoin(Launch, SpaceObject.launch_id == Launch.id)
        .outerjoin(Mission, SpaceObject.mission_id == Mission.id)
        .order_by(SpaceObject.name)
    )
    if search:
        pattern = f"%{search.lower()}%"
        stmt = stmt.where(
            func.lower(SpaceObject.name).like(pattern)
            | func.lower(func.coalesce(SpaceObject.cospar_id, "")).like(pattern)
            | func.lower(func.coalesce(SpaceObject.norad_id, "")).like(pattern)
        )
    if object_type:
        stmt = stmt.where(SpaceObject.object_type == object_type)
    rows = []
    for obj, operator, launch_name, mission_name in session.execute(stmt):
        rows.append(
            {
                "id": obj.id,
                "slug": obj.slug,
                "nom": obj.name,
                "type": obj.object_type,
                "cospar": obj.cospar_id,
                "norad": obj.norad_id,
                "operateur": operator,
                "lancement": launch_name,
                "mission": mission_name,
                "masse_kg": obj.mass_kg,
                "orbite": obj.orbit_details or obj.orbit_class,
                "statut": obj.status,
                "lance_le": _iso(obj.launch_date),
                "desintegration": _iso(obj.decay_date),
                "confiance": obj.confidence,
            }
        )
    return rows


def event_rows(session: Session, days: int | None = None, include_past: bool = True) -> list[dict[str, Any]]:
    stmt = (
        select(Event, Mission.name, Mission.slug, Source.level, Source.url, Source.title)
        .outerjoin(Mission, Event.mission_id == Mission.id)
        .outerjoin(Source, Event.primary_source_id == Source.id)
        .order_by(Event.actual_datetime_utc.is_(None), Event.actual_datetime_utc, Event.planned_date_current)
    )
    today = date.today()
    if days is not None:
        stmt = stmt.where(
            func.coalesce(Event.planned_date_current, func.date(Event.actual_datetime_utc)) <= today + timedelta(days=days)
        )
    if not include_past:
        stmt = stmt.where(
            func.coalesce(Event.planned_date_current, func.date(Event.actual_datetime_utc)) >= today
        )
    rows = []
    for event, mission_name, mission_slug, level, url, title in session.execute(stmt):
        rows.append(
            {
                "id": event.id,
                "mission": mission_name,
                "mission_slug": mission_slug,
                "type": event.event_type,
                "evenement": event.name,
                "date": _event_date_value(
                    event.actual_datetime_utc or event.planned_date_current,
                    event.date_precision,
                ),
                "date_affichee": format_date(
                    event.actual_datetime_utc or event.planned_date_current,
                    event.date_precision,
                ),
                "precision": event.date_precision,
                "fuseau": event.timezone,
                "qualification": event.date_qualifier,
                "confirmation": event.confirmation_status,
                "importance": event.importance,
                "source": title,
                "niveau_source": level,
                "lien": url,
            }
        )
    return rows


def upcoming_events(session: Session, days: int = 120, limit: int = 50) -> list[dict[str, Any]]:
    today = date.today()
    stmt = (
        select(Event, Mission.name)
        .join(Mission, Event.mission_id == Mission.id)
        .where(
            Event.actual_datetime_utc.is_(None),
            Event.planned_date_current.is_not(None),
            Event.planned_date_current >= today,
            Event.planned_date_current <= today + timedelta(days=days),
        )
        .order_by(Event.planned_date_current)
        .limit(limit)
    )
    return [
        {
            "date": _iso(event.planned_date_current),
            "evenement": event.name,
            "mission": mission_name,
            "qualification": event.date_qualifier,
            "confirmation": event.confirmation_status,
        }
        for event, mission_name in session.execute(stmt)
    ]


def source_rows(session: Session, only_checked: bool = False) -> list[dict[str, Any]]:
    stmt = select(Source).order_by(Source.level, Source.slug)
    if only_checked:
        stmt = stmt.where(Source.last_checked_at.is_not(None))
    rows = []
    for source in session.scalars(stmt):
        rows.append(
            {
                "id": source.id,
                "slug": source.slug,
                "titre": source.title,
                "organisme": source.organisation,
                "url": source.url,
                "type": source.source_type,
                "niveau": source.level,
                "couverture": source.temporal_coverage,
                "acces": source.access_method,
                "frequence": source.update_frequency,
                "fiabilite": source.reliability_note,
                "limites": source.limitations,
                "derniere_verification": _iso(source.last_checked_at),
                "http": source.last_http_status,
                "etat": source.last_check_note,
            }
        )
    return rows


def anomaly_rows(session: Session) -> list[dict[str, Any]]:
    return [
        {
            "id": a.id,
            "type": a.kind,
            "priorite": a.priority,
            "titre": a.title,
            "detail": a.detail,
            "entite": f"{a.entity_type}:{a.entity_id}" if a.entity_type else None,
            "entite_liee": f"{a.entity_type}:{a.related_entity_id}" if a.related_entity_id else None,
            "statut": a.status,
            "statut_reexamen": a.review_status,
            "methode_reexamen": a.review_method,
            "revu_le": _iso(a.reviewed_at),
            "revu_par": a.reviewed_by,
            "justification": a.review_note,
            "detectee_le": _iso(a.detected_at),
            "derniere_analyse": _iso(a.last_analyzed_at),
        }
        for a in session.scalars(select(Anomaly).order_by(Anomaly.priority, Anomaly.detected_at.desc()))
    ]


def change_rows(session: Session) -> list[dict[str, Any]]:
    return [
        {
            "id": c.id,
            "entite": f"{c.entity_type}:{c.entity_id}",
            "champ": c.field_name,
            "ancienne_valeur": c.old_value,
            "nouvelle_valeur": c.new_value,
            "type": c.change_type,
            "detecte_le": _iso(c.detected_at),
            "source": c.source.title if c.source else None,
            "confiance": c.confidence,
            "revue": c.review_status,
            "note": c.note,
        }
        for c in session.scalars(select(ChangeLog).order_by(ChangeLog.detected_at.desc()))
    ]


def candidate_rows(session: Session) -> list[dict[str, Any]]:
    return [
        {
            "id": c.id,
            "type": c.kind,
            "nom": c.name,
            "source": c.source.title if c.source else None,
            "reference": c.external_ref,
            "detecte_le": _iso(c.detected_at),
            "statut": c.status,
            "revu_le": _iso(c.reviewed_at),
            "note": c.review_note,
        }
        for c in session.scalars(select(Candidate).order_by(Candidate.detected_at.desc()))
    ]


def run_rows(session: Session, limit: int = 100) -> list[dict[str, Any]]:
    stmt = select(CollectionRun).order_by(CollectionRun.started_at.desc()).limit(limit)
    return [
        {
            "id": r.id,
            "collecteur": r.collector,
            "cible": r.target,
            "debut": _iso(r.started_at),
            "fin": _iso(r.finished_at),
            "statut": r.status,
            "http": r.http_status,
            "elements": r.items_seen,
            "changements": r.changes_detected,
            "erreur": r.error,
            "note": r.note,
        }
        for r in session.scalars(stmt)
    ]


def alert_rows(session: Session) -> list[dict[str, Any]]:
    stmt = select(Alert, Event.name, Mission.name).join(Event, Alert.event_id == Event.id).outerjoin(
        Mission, Event.mission_id == Mission.id
    ).order_by(Alert.scheduled_for_utc)
    return [
        {
            "id": a.id,
            "mission": mission_name,
            "evenement": event_name,
            "reperes": a.offset_label,
            "prevue_pour": _iso(a.scheduled_for_utc),
            "salon": a.channel,
            "statut": a.status,
            "envoyee_le": _iso(a.sent_at),
            "erreur": a.error,
        }
        for a, event_name, mission_name in session.execute(stmt)
    ]


def reference_rows(session: Session) -> dict[str, list[dict[str, Any]]]:
    return {
        "programmes": [
            {"id": p.id, "slug": p.slug, "nom": p.name, "categorie": p.category, "statut": p.status}
            for p in session.scalars(select(Programme).order_by(Programme.name))
        ],
        "organismes": [
            {
                "id": o.id,
                "slug": o.slug,
                "nom": o.name,
                "sigle": o.acronym,
                "type": o.org_type,
                "pays": o.country.name_fr if o.country else None,
                "site": o.website,
            }
            for o in session.scalars(select(Organisation).order_by(Organisation.name))
        ],
        "pays": [
            {"id": c.id, "iso2": c.iso2, "nom": c.name_fr, "actuel": c.is_current}
            for c in session.scalars(select(Country).order_by(Country.name_fr))
        ],
        "destinations": [
            {"id": d.id, "slug": d.slug, "nom": d.name, "type": d.body_type}
            for d in session.scalars(select(Destination).order_by(Destination.name))
        ],
    }
