"""Controles d'integrite et de tracabilite.

Chaque controle renvoie un resultat explicite (ok, nombre, exemples) : l'audit
ne « corrige » jamais les donnees et ne supprime aucune entree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from atlas.config import (
    ANOMALY_REVIEW_METHODS,
    ANOMALY_REVIEW_STATUSES,
    ANOMALY_REVIEW_TERMINAL,
    DATE_PRECISIONS,
    INSTRUMENT_CLASSES,
    LAUNCH_TYPES,
    INSTRUMENT_STATUSES,
    INSTRUMENT_TYPES,
    LINK_ENTITY_TYPES,
    MISSION_DATE_KINDS,
    MISSION_FORECAST_STATUSES,
    OBJECTIVE_STAGES,
    OBJECTIVE_TYPES,
    OBJECT_ABSENCE_REASONS,
)
from atlas.models import (
    Anomaly,
    Citation,
    Event,
    EventDateHistory,
    ExternalLink,
    Instrument,
    Launch,
    Mission,
    MissionInstrument,
    MissionLaunchDateHistory,
    MissionObjective,
    MissionStatusHistory,
    ObjectMission,
    Organisation,
    Programme,
    Source,
    SpaceObject,
)
from atlas.provenance import upsert_anomaly

SPACE_AGE = date(1957, 10, 4)


@dataclass
class CheckResult:
    key: str
    title: str
    severity: str  # erreur | avertissement | info
    count: int = 0
    details: list[str] = field(default_factory=list)
    method: str = ""

    @property
    def ok(self) -> bool:
        return self.count == 0


def _result(key: str, title: str, severity: str, items: list[str], method: str) -> CheckResult:
    return CheckResult(key=key, title=title, severity=severity, count=len(items), details=items[:25], method=method)


def check_unique_identifiers(session: Session) -> CheckResult:
    problems = []
    cospars = {}
    for obj in session.scalars(select(SpaceObject).where(SpaceObject.cospar_id.is_not(None))):
        cospars.setdefault(obj.cospar_id.strip().upper(), []).append(obj)
    for cospar, objs in cospars.items():
        if len(objs) > 1:
            problems.append(f"COSPAR {cospar} attribue a {len(objs)} objets : " + ", ".join(o.slug for o in objs))
    norads = {}
    for obj in session.scalars(select(SpaceObject).where(SpaceObject.norad_id.is_not(None))):
        norads.setdefault(obj.norad_id.strip(), []).append(obj)
    for norad, objs in norads.items():
        if len(objs) > 1:
            problems.append(f"NORAD {norad} attribue a {len(objs)} objets : " + ", ".join(o.slug for o in objs))
    return _result(
        "identifiants_unicite",
        "Unicite des identifiants internes et spatiaux",
        "erreur",
        problems,
        "Slugs uniques par contrainte ; recherche des COSPAR/NORAD dupliques entre objets distincts.",
    )


def check_relations(session: Session) -> CheckResult:
    rows = session.execute(text("PRAGMA foreign_key_check")).fetchall()
    problems = [f"FK orpheline : table={r[0]} rowid={r[1]} parent={r[2]}" for r in rows]
    return _result(
        "integrite_relationnelle",
        "Integrite relationnelle (cles etrangeres)",
        "erreur",
        problems,
        "PRAGMA foreign_key_check de SQLite, cles etrangeres activees a la connexion.",
    )


def check_sources(session: Session) -> CheckResult:
    problems = []
    cited_missions = {
        c.entity_id for c in session.scalars(select(Citation).where(Citation.entity_type == "mission"))
    }
    for mission in session.scalars(select(Mission)):
        if mission.id not in cited_missions:
            problems.append(f"Mission sans aucune citation : {mission.slug}")

    cited_objects = {
        c.entity_id for c in session.scalars(select(Citation).where(Citation.entity_type == "space_object"))
    }
    for obj in session.scalars(select(SpaceObject)):
        if obj.id not in cited_objects:
            problems.append(f"Objet sans aucune citation : {obj.slug}")

    cited_launches = {
        c.entity_id for c in session.scalars(select(Citation).where(Citation.entity_type == "launch"))
    }
    for launch in session.scalars(select(Launch)):
        if launch.id not in cited_launches:
            problems.append(f"Lancement sans citation : {launch.slug}")

    for event in session.scalars(select(Event).where(Event.primary_source_id.is_(None))):
        problems.append(f"Evenement sans source primaire : {event.id} — {event.name}")

    for source in session.scalars(select(Source)):
        if source.level not in {"A", "B", "C", "D"}:
            problems.append(f"Niveau de source invalide ({source.level}) : {source.slug}")
        if not source.url.startswith(("http://", "https://")):
            problems.append(f"URL non http(s) : {source.slug}")
    return _result(
        "sources_presence",
        "Presence et validite des sources",
        "erreur",
        problems,
        "Chaque mission, objet et lancement doit avoir au moins une citation ; chaque evenement une source primaire.",
    )


def check_dates(session: Session) -> CheckResult:
    problems = []
    def as_date(value):
        return value.date() if isinstance(value, datetime) else value

    for mission in session.scalars(select(Mission)):
        launch_date = as_date(mission.launch_actual_at)
        end_date = as_date(mission.end_actual_at)
        if launch_date and launch_date < SPACE_AGE:
            problems.append(f"Lancement avant le 04/10/1957 : {mission.slug}")
        if launch_date and end_date and end_date < launch_date:
            problems.append(f"Fin anterieure au lancement : {mission.slug}")
        for value in (mission.launch_actual_at, mission.end_actual_at, mission.launch_planned_at):
            if value and value.year > 2100:
                problems.append(f"Date improbable (>2100) : {mission.slug} {value}")
        for field_name, precision in (
            ("launch_actual_at", mission.launch_actual_precision),
            ("launch_planned_at", mission.launch_planned_precision),
            ("end_actual_at", mission.end_actual_precision),
            ("end_planned_at", mission.end_planned_precision),
        ):
            value = getattr(mission, field_name)
            if precision not in DATE_PRECISIONS:
                problems.append(
                    f"Precision de date inconnue : {mission.slug} {field_name}={precision}"
                )
            if value is None:
                continue
            if precision == "mois" and value.day != 1:
                problems.append(
                    f"Date au mois avec un jour invente : {mission.slug} {field_name}={value}"
                )
            if precision == "annee" and (value.month, value.day) != (1, 1):
                problems.append(
                    f"Date a l'annee avec un mois/jour invente : {mission.slug} {field_name}={value}"
                )
    for event in session.scalars(select(Event)):
        precision = event.date_precision
        value = event.actual_datetime_utc
        if precision not in DATE_PRECISIONS:
            problems.append(
                f"Precision de date d'evenement inconnue : event#{event.id} {precision}"
            )
        if precision == "inconnue" and value is not None:
            problems.append(
                f"Evenement marque inconnu mais date presente : event#{event.id} {value}"
            )
        if value is None:
            continue
        if precision == "mois" and value.day != 1:
            problems.append(
                f"Evenement au mois avec un jour invente : event#{event.id} {value}"
            )
        if precision == "annee" and (value.month, value.day) != (1, 1):
            problems.append(
                f"Evenement a l'annee avec un mois/jour invente : event#{event.id} {value}"
            )
    for launch in session.scalars(select(Launch)):
        if launch.launch_datetime_utc and launch.launch_datetime_utc.date() < SPACE_AGE:
            problems.append(f"Tir avant le 04/10/1957 : {launch.slug}")
        if launch.window_start_utc and launch.window_end_utc and launch.window_end_utc < launch.window_start_utc:
            problems.append(f"Fenetre de tir inversee : {launch.slug}")
    for obj in session.scalars(select(SpaceObject)):
        if obj.launch_date and obj.decay_date and obj.decay_date < obj.launch_date:
            problems.append(f"Desintegration avant lancement : {obj.slug}")
    return _result(
        "coherence_dates",
        "Coherence des dates",
        "erreur",
        problems,
        "Comparaison lancement/fin/desintegration, borne basse 04/10/1957, fenetres de tir, plafond 2100, "
        "et coherence des dates d'evenements (mois/annee/inconnue).",
    )


def check_links(session: Session) -> CheckResult:
    problems = []
    for mission in session.scalars(select(Mission)):
        if mission.launch_actual_at and not mission.launches:
            problems.append(f"Mission lancee sans tir identifie : {mission.slug}")
    for obj in session.scalars(select(SpaceObject)):
        has_link = session.scalar(
            select(func.count()).select_from(ObjectMission).where(ObjectMission.object_id == obj.id)
        )
        if not has_link:
            problems.append(f"Objet sans lien de mission : {obj.slug}")
        if obj.launch_id is None:
            problems.append(f"Objet sans lancement identifie : {obj.slug}")
    for event in session.scalars(select(Event)):
        if not any([event.mission_id, event.object_id, event.launch_id]):
            problems.append(f"Evenement orphelin : {event.id}")
    return _result(
        "liens_catalogues",
        "Liaison missions / objets / lancements / evenements",
        "avertissement",
        problems,
        "Un objet peut legitimement n'avoir aucune mission ; ces cas sont signales, pas supprimes.",
    )


def check_history(session: Session) -> CheckResult:
    problems = []
    latest: dict[tuple[int, str], EventDateHistory] = {}
    for row in session.scalars(select(EventDateHistory).order_by(EventDateHistory.detected_at)):
        latest[(row.event_id, row.field_name)] = row
    for (event_id, field_name), row in latest.items():
        event = session.get(Event, event_id)
        if event is None:
            problems.append(f"Historique orphelin : evenement {event_id}")
            continue
        current = getattr(event, field_name, None)
        current_text = current.isoformat() if hasattr(current, "isoformat") else None
        if current_text and row.new_value and current_text != row.new_value:
            problems.append(
                f"Valeur actuelle non tracee dans l'historique : event {event_id} {field_name} "
                f"(historique={row.new_value}, actuel={current_text})"
            )
    return _result(
        "historique_dates",
        "Conservation de l'historique des dates",
        "avertissement",
        problems,
        "La derniere entree d'historique doit correspondre a la valeur courante ; sinon une modification a contourne la tracabilite.",
    )


def check_mission_history(session: Session) -> CheckResult:
    """Le statut et la date courants doivent correspondre au dernier historique."""
    problems = []
    for mission in session.scalars(select(Mission)):
        latest_status = session.scalar(
            select(MissionStatusHistory)
            .where(MissionStatusHistory.mission_id == mission.id)
            .order_by(MissionStatusHistory.changed_at.desc(), MissionStatusHistory.id.desc())
        )
        if latest_status and latest_status.new_status != mission.status:
            problems.append(
                f"Statut courant non trace : {mission.slug} (historique={latest_status.new_status}, "
                f"actuel={mission.status})"
            )
        latest_date = session.scalar(
            select(MissionLaunchDateHistory)
            .where(
                MissionLaunchDateHistory.mission_id == mission.id,
                MissionLaunchDateHistory.superseded_at.is_(None),
                MissionLaunchDateHistory.date_kind.in_(("previsionnelle", "report")),
            )
            .order_by(MissionLaunchDateHistory.recorded_at.desc(), MissionLaunchDateHistory.id.desc())
        )
        if latest_date and latest_date.planned_date != mission.launch_planned_at:
            problems.append(
                f"Date previsionnelle courante non tracee : {mission.slug} "
                f"(historique={latest_date.planned_date}, actuel={mission.launch_planned_at})"
            )
    return _result(
        "historique_missions",
        "Historique des statuts et dates de lancement",
        "avertissement",
        problems,
        "Le dernier statut et la derniere date previsionnelle non remplacee doivent correspondre aux valeurs courantes.",
    )


def check_object_absence(session: Session) -> CheckResult:
    """Une mission sans objet est une information, jamais une erreur bloquante."""
    missing = []
    invalid = []
    counts: dict[str, int] = {}
    linked = {link.mission_id for link in session.scalars(select(ObjectMission))}
    for mission in session.scalars(select(Mission)):
        if mission.id in linked:
            continue
        reason = mission.object_absence_reason or "non-documente"
        counts[reason] = counts.get(reason, 0) + 1
        if reason not in OBJECT_ABSENCE_REASONS:
            invalid.append(f"Motif d'absence inconnu ({reason}) : {mission.slug}")
        missing.append(f"{mission.slug} : {reason}")
    details = invalid + missing
    method = "Motifs : " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    return CheckResult(
        key="absence_objets",
        title="Missions sans objet spatial (absence documentee, non bloquante)",
        severity="erreur" if invalid else "info",
        count=len(missing),
        details=details[:25],
        method=method + ". Une mission peut ne jamais avoir eu d'objet ou l'avoir perdu avant catalogage.",
    )


def check_mission_date_provenance(session: Session) -> CheckResult:
    """Chaque date historisee doit avoir une source, une publication et une confiance."""
    problems = []
    for row in session.scalars(select(MissionLaunchDateHistory)):
        if row.source_id is None:
            problems.append(f"Date {row.id} sans source : mission#{row.mission_id}")
        if row.date_kind not in MISSION_DATE_KINDS:
            problems.append(f"Date {row.id} de type inconnu : {row.date_kind}")
        if row.confidence not in {"A", "B", "C", "D"}:
            problems.append(f"Date {row.id} avec confiance invalide : {row.confidence}")
        if row.date_precision not in DATE_PRECISIONS:
            problems.append(f"Date {row.id} avec precision inconnue : {row.date_precision}")
        if row.status not in MISSION_FORECAST_STATUSES:
            problems.append(f"Date {row.id} avec statut de prevision inconnu : {row.status}")
        if row.published_at is None:
            problems.append(f"Date {row.id} sans date de publication de source")
    return _result(
        "dates_mission_provenance",
        "Provenance des dates d'annonce, de prevision et de report",
        "avertissement",
        problems,
        "Source, date de publication et niveau de confiance sont exiges ; une publication absente est signalee.",
    )


def check_missing_identifiers(session: Session) -> CheckResult:
    problems = []
    for obj in session.scalars(select(SpaceObject)):
        if not obj.cospar_id:
            problems.append(f"Objet sans identifiant COSPAR : {obj.slug}")
        if not obj.norad_id and obj.object_type != "etage-de-lanceur":
            problems.append(f"Objet sans identifiant NORAD : {obj.slug}")
    for mission in session.scalars(select(Mission)):
        if not mission.launch_actual_at and mission.status in {"terminee", "en-cours", "prolongee"}:
            problems.append(f"Mission passee sans date de lancement : {mission.slug}")
    return _result(
        "identifiants_manquants",
        "Identifiants spatiaux manquants (lacunes assumees)",
        "info",
        problems,
        "Un identifiant incertain n'est jamais devine : il reste nul et figure ici jusqu'a verification.",
    )


def check_citation_targets(session: Session) -> CheckResult:
    """Detecte les citations polymorphes dont l'entite n'existe plus.

    La relation polymorphe ne peut pas porter de cle etrangere SQL. La
    suppression des entites est donc accompagnee d'un nettoyage applicatif
    (``before_delete``) ; ce controle couvre les suppressions massives ou les
    modifications d'identifiant qui auraient contourne ce nettoyage.
    """
    models = {
        "mission": Mission,
        "space_object": SpaceObject,
        "event": Event,
        "launch": Launch,
        "mission_objective": MissionObjective,
        "instrument": Instrument,
        "organisation": Organisation,
        "programme": Programme,
    }
    existing = {name: {row.id for row in session.scalars(select(model))} for name, model in models.items()}
    problems = []
    for citation in session.scalars(select(Citation)):
        if citation.entity_type not in existing:
            problems.append(
                f"Citation {citation.id} : type d'entite inconnu '{citation.entity_type}'"
            )
        elif citation.entity_id not in existing[citation.entity_type]:
            problems.append(
                f"Citation orpheline {citation.id} : {citation.entity_type}#{citation.entity_id} "
                f"(champ {citation.field_name})"
            )
    return _result(
        "citations_orphelines",
        "Cibles des citations polymorphes",
        "erreur",
        problems,
        "Chaque citation doit pointer vers une entite existante : mission, objet, evenement, lancement, objectif, instrument, organisation ou programme.",
    )


def check_date_confidence(session: Session) -> CheckResult:
    """Une date previsionnelle ne doit jamais etre presentee comme confirmee."""
    provisional = {"previsionnelle", "fenetre-de-lancement", "indicative", "annoncee-officiellement"}
    problems = []
    for event in session.scalars(select(Event)):
        if (
            event.planned_date_current is not None
            and event.actual_datetime_utc is None
            and event.confirmation_status == "confirme"
            and event.date_qualifier in provisional
        ):
            problems.append(
                f"Date previsionnelle marquee confirmee : event#{event.id} {event.name} "
                f"({event.date_qualifier})"
            )
    return _result(
        "dates_previsionnelles_confirmees",
        "Coherence dates previsionnelles / confirmation",
        "erreur",
        problems,
        "Une date non realisee avec qualification previsionnelle ne peut pas porter confirmation_status='confirme'.",
    )


def check_encyclopedia_provenance(session: Session) -> CheckResult:
    """Objectifs, instruments et liens documentaires doivent rester traçables."""
    problems: list[str] = []
    for objective in session.scalars(select(MissionObjective)):
        if objective.stage not in OBJECTIVE_STAGES:
            problems.append(f"Objectif {objective.id} : etape inconnue {objective.stage}")
        if objective.objective_type not in OBJECTIVE_TYPES:
            problems.append(f"Objectif {objective.id} : type inconnu {objective.objective_type}")
        if objective.source_id is None:
            problems.append(f"Objectif {objective.id} sans source : {objective.description[:60]}")
    for instrument in session.scalars(select(Instrument)):
        if instrument.status not in INSTRUMENT_STATUSES:
            problems.append(f"Instrument {instrument.slug} : statut inconnu {instrument.status}")
        if instrument.instrument_type not in INSTRUMENT_TYPES:
            problems.append(f"Instrument {instrument.slug} : type inconnu {instrument.instrument_type}")
        if instrument.component_class not in INSTRUMENT_CLASSES:
            problems.append(
                f"Instrument {instrument.slug} : classe de charge utile inconnue "
                f"{instrument.component_class}"
            )
        if instrument.parent_id is not None:
            parent = session.get(Instrument, instrument.parent_id)
            if parent is None:
                problems.append(f"Instrument {instrument.slug} : parent inexistant")
            elif parent.id == instrument.id:
                problems.append(f"Instrument {instrument.slug} : parent circulaire")
        if instrument.primary_source_id is None:
            problems.append(f"Instrument {instrument.slug} sans source primaire")
        linked = session.scalar(
            select(func.count()).select_from(MissionInstrument).where(
                MissionInstrument.instrument_id == instrument.id
            )
        )
        if not linked:
            problems.append(f"Instrument sans mission : {instrument.slug}")
    for link in session.scalars(select(ExternalLink)):
        if link.entity_type not in LINK_ENTITY_TYPES:
            problems.append(f"Lien {link.id} : type d'entite inconnu {link.entity_type}")
        if not link.url.startswith(("http://", "https://")):
            problems.append(f"Lien {link.id} : URL non http(s)")
        if not link.title or not link.publisher:
            problems.append(f"Lien {link.id} : titre ou editeur manquant")
        if link.is_official and link.source_id is None:
            problems.append(f"Lien officiel {link.id} sans source")
        if link.verification_result and link.verified_at is None:
            problems.append(f"Lien {link.id} : resultat de verification sans date")
    return _result(
        "provenance_encyclopedie",
        "Provenance des objectifs, instruments et liens",
        "erreur",
        problems,
        "Chaque objectif et instrument exige une source ; les classes, types et liens sont controles ; "
        "une verification de lien doit porter une date.",
    )


def check_launch_types(session: Session) -> CheckResult:
    """Un essai au sol ne doit jamais etre compte ni presente comme un tir."""
    problems: list[str] = []
    for launch in session.scalars(select(Launch)):
        if launch.launch_type not in LAUNCH_TYPES:
            problems.append(
                f"Type de tir inconnu ({launch.launch_type}) : {launch.slug}"
            )
        if launch.launch_type == "essai-au-sol":
            linked = session.scalar(
                select(func.count()).select_from(SpaceObject).where(
                    SpaceObject.launch_id == launch.id
                )
            )
            if linked:
                problems.append(
                    f"Essai au sol relie a un objet spatial : {launch.slug} ({linked} objet(s))"
                )
        elif launch.status == "echec-au-sol":
            problems.append(
                f"Statut d'echec au sol sur un tir non qualifie essai-au-sol : {launch.slug}"
            )
    for mission in session.scalars(select(Mission)):
        if mission.launch_actual_at is None:
            continue
        if not any(launch.launch_type != "essai-au-sol" for launch in mission.launches):
            problems.append(
                f"Mission avec date de lancement mais sans tir effectif : {mission.slug}"
            )
    return _result(
        "types_tentatives",
        "Distinction des tirs orbitaux et des essais au sol",
        "erreur",
        problems,
        "Chaque enregistrement de la table launches porte un launch_type explicite ; "
        "un essai au sol ne peut etre lie a un objet spatial ni servir de date de lancement.",
    )


def check_event_canonical(session: Session) -> CheckResult:
    """Un evenement canonique doit exister, appartenir a la meme mission et ne pas etre soi-meme."""
    problems: list[str] = []
    for event in session.scalars(select(Event).where(Event.canonical_event_id.is_not(None))):
        if event.canonical_event_id == event.id:
            problems.append(f"Evenement {event.id} canonique de lui-meme")
            continue
        target = session.get(Event, event.canonical_event_id)
        if target is None:
            problems.append(f"Evenement {event.id} : canonique {event.canonical_event_id} absent")
        elif target.mission_id != event.mission_id:
            problems.append(
                f"Evenement {event.id} : canonique {target.id} d'une autre mission"
            )
    return _result(
        "evenements_canoniques",
        "Canonicalisation des evenements sans suppression",
        "erreur",
        problems,
        "Un evenement peut pointer vers un autre libelle du meme fait ; la cible existe, "
        "appartient a la meme mission et l'historique documentaire est conserve.",
    )


def check_anomaly_reviews(session: Session) -> CheckResult:
    """Une alerte close doit l'avoir ete sur pieces, pas par une regle muette."""
    problems: list[str] = []
    for anomaly in session.scalars(select(Anomaly)):
        if anomaly.kind != "doublon-potentiel":
            continue
        if anomaly.review_status is None:
            if anomaly.status in {"resolue", "neutralisee"}:
                problems.append(
                    f"Alerte {anomaly.id} close sans statut de reexamen : {anomaly.title}"
                )
            continue
        if anomaly.review_status not in ANOMALY_REVIEW_STATUSES:
            problems.append(
                f"Alerte {anomaly.id} : statut de reexamen inconnu {anomaly.review_status}"
            )
        if anomaly.review_method not in ANOMALY_REVIEW_METHODS:
            problems.append(
                f"Alerte {anomaly.id} : methode de reexamen inconnue {anomaly.review_method}"
            )
        if anomaly.review_status == "neutralise_par_regle" and anomaly.review_method != "regle-algorithmique":
            problems.append(
                f"Alerte {anomaly.id} neutralisee par regle mais methode {anomaly.review_method}"
            )
        if anomaly.review_status in ANOMALY_REVIEW_TERMINAL and not (anomaly.review_note or "").strip():
            problems.append(
                f"Alerte {anomaly.id} tranchee sans justification individuelle"
            )
        if anomaly.review_status == "distinct_confirme" and anomaly.status != "resolue":
            problems.append(
                f"Alerte {anomaly.id} distincte confirmee mais statut {anomaly.status}"
            )
        if anomaly.review_status == "doublon_confirme" and anomaly.status != "ouverte":
            problems.append(
                f"Alerte {anomaly.id} doublon confirme mais non laissee ouverte pour traitement"
            )
    return _result(
        "reexamen_alertes",
        "Coherence des statuts de reexamen des alertes",
        "erreur",
        problems,
        "Une alerte de similarite close doit porter un statut de reexamen, une methode et "
        "une justification individuelle ; une neutralisation algorithmique est declaree comme telle.",
    )


def run_checks(session: Session) -> list[CheckResult]:
    return [
        check_unique_identifiers(session),
        check_relations(session),
        check_sources(session),
        check_dates(session),
        check_links(session),
        check_history(session),
        check_mission_history(session),
        check_object_absence(session),
        check_mission_date_provenance(session),
        check_citation_targets(session),
        check_date_confidence(session),
        check_missing_identifiers(session),
        check_encyclopedia_provenance(session),
        check_launch_types(session),
        check_event_canonical(session),
        check_anomaly_reviews(session),
    ]


def persist_anomalies(session: Session, results: list[CheckResult]) -> int:
    created = 0
    for result in results:
        if result.severity == "info" or result.ok:
            continue
        detail = "\n".join(result.details)
        upsert_anomaly(
            session,
            kind=result.key,
            title=f"{result.title} — {result.count} cas",
            detail=detail or result.method,
            evidence=result.method,
            priority="haute" if result.severity == "erreur" else "moyenne",
            entity_type="audit",
        )
        created += 1
    return created


def summarize(results: list[CheckResult]) -> dict:
    errors = sum(1 for r in results if r.severity == "erreur" and not r.ok)
    warnings = sum(1 for r in results if r.severity == "avertissement" and not r.ok)
    return {"checks": len(results), "failed_errors": errors, "failed_warnings": warnings}
