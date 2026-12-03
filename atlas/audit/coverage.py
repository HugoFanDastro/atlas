"""Indicateurs de couverture par decennie, agence, pays et categorie.

La methode est explicite et publiee avec les chiffres : une couverture n'est
jamais presentee comme une exhaustivite.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.config import DOCS_DIR, REPORTS_DIR
from atlas.models import (
    Candidate,
    Citation,
    CoverageSnapshot,
    Event,
    ExternalLink,
    Instrument,
    Launch,
    Mission,
    MissionInstrument,
    ObjectMission,
    Organisation,
    Source,
    SpaceObject,
)

METHOD_NOTE = (
    "Comptage des missions du catalogue a leur date de reference : date de lancement "
    "effective si elle existe, sinon date du premier enregistrement de tir (y compris "
    "essai au sol) documente. Une mission sans aucune de ces dates est comptee dans "
    "'date inconnue'. Les essais au sol ne sont jamais additionnes aux tirs orbitaux : "
    "la table des tentatives distingue 'tir-orbital', 'tir-suborbital' et 'essai-au-sol'. "
    "Une mission multi-agences est comptee sous son agence principale uniquement. "
    "Ces chiffres mesurent le contenu du catalogue, pas la realite historique : "
    "les missions confidentielles ou non documentees ne peuvent pas etre garanties."
)


def mission_reference_date(mission: Mission) -> date | None:
    """Date de reference d'une mission, sans inventer de lancement.

    Un essai statique au sol n'est pas un lancement effectif ; il fournit
    seulement une date de reference pour rattacher la mission a son lot
    historique. La date de lancement reste nulle dans ce cas.
    """
    if mission.launch_actual_at is not None:
        value = mission.launch_actual_at
        return value.date() if isinstance(value, datetime) else value
    dates = [
        launch.launch_datetime_utc.date()
        for launch in mission.launches
        if launch.launch_datetime_utc is not None
    ]
    return min(dates) if dates else None


def decade_of(value: date | None) -> str:
    if value is None:
        return "date inconnue"
    if value.year <= 1959:
        return "1957-1959"
    if value.year >= 2030:
        return "2030 et au-dela"
    start = (value.year // 10) * 10
    return f"{start}-{start + 9}"


def _mission_org(session: Session, mission: Mission) -> Organisation | None:
    return session.get(Organisation, mission.lead_organisation_id) if mission.lead_organisation_id else None


def coverage_by_decade(session: Session) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for mission in session.scalars(select(Mission)):
        counter[decade_of(mission_reference_date(mission))] += 1
    ordered = {}
    for label in [
        "1957-1959", "1960-1969", "1970-1979", "1980-1989", "1990-1999",
        "2000-2009", "2010-2019", "2020-2029", "2030 et au-dela", "date inconnue",
    ]:
        ordered[label] = counter.get(label, 0)
    return ordered


def coverage_by_agency(session: Session) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for mission in session.scalars(select(Mission)):
        org = _mission_org(session, mission)
        counter[org.acronym or org.name if org else "non renseignee"] += 1
    return dict(counter.most_common())


def coverage_by_country(session: Session) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for mission in session.scalars(select(Mission)):
        org = _mission_org(session, mission)
        counter[(org.country.name_fr if org and org.country else "non renseigne")] += 1
    return dict(counter.most_common())


def coverage_by_category(session: Session) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for mission in session.scalars(select(Mission)):
        counter[mission.category or "non renseignee"] += 1
    return dict(counter.most_common())


def coverage_by_status(session: Session) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for mission in session.scalars(select(Mission)):
        counter[mission.status] += 1
    return dict(counter.most_common())


PERIOD_START = date(1957, 10, 4)
PERIOD_END = date(1959, 12, 31)


def _period_missions(session: Session) -> list[Mission]:
    """Missions du lot, y compris celles sans lancement effectif.

    Pioneer P-1 n'a jamais ete lancee : elle appartient au lot par son essai
    au sol du 24 septembre 1959. Le filtre porte donc sur la date de reference,
    pas sur ``launch_actual_at``.
    """
    missions = []
    for mission in session.scalars(select(Mission)):
        reference = mission_reference_date(mission)
        if reference is not None and PERIOD_START <= reference <= PERIOD_END:
            missions.append(mission)
    return missions


def coverage_lot_1957_1959(session: Session) -> dict:
    """Couverture detaillee du premier lot historique, sans extrapolation."""
    missions = _period_missions(session)
    mission_ids = [m.id for m in missions]
    launches = list(session.scalars(select(Launch).where(Launch.mission_id.in_(mission_ids)))) if mission_ids else []
    objects = list(session.scalars(select(SpaceObject).where(SpaceObject.mission_id.in_(mission_ids)))) if mission_ids else []
    events = list(session.scalars(select(Event).where(Event.mission_id.in_(mission_ids)))) if mission_ids else []
    links = list(session.scalars(select(ExternalLink).where(
        ExternalLink.entity_type == "mission", ExternalLink.entity_id.in_(mission_ids)
    ))) if mission_ids else []
    programme_ids = {mission.programme_id for mission in missions if mission.programme_id}
    programme_links = list(session.scalars(select(ExternalLink).where(
        ExternalLink.entity_type == "programme", ExternalLink.entity_id.in_(programme_ids)
    ))) if programme_ids else []
    instrument_links = list(session.scalars(select(MissionInstrument).where(
        MissionInstrument.mission_id.in_(mission_ids)
    ))) if mission_ids else []
    instruments = {link.instrument_id for link in instrument_links}
    no_object = 0
    if mission_ids:
        linked_mission_ids = {row.mission_id for row in session.scalars(select(ObjectMission).where(
            ObjectMission.mission_id.in_(mission_ids)
        ))}
        no_object = len(set(mission_ids) - linked_mission_ids)

    entity_keys = {("mission", mid) for mid in mission_ids}
    entity_keys |= {("launch", row.id) for row in launches}
    entity_keys |= {("space_object", row.id) for row in objects}
    entity_keys |= {("event", row.id) for row in events}
    entity_keys |= {("instrument", iid) for iid in instruments}
    citations = [
        row for row in session.scalars(select(Citation))
        if (row.entity_type, row.entity_id) in entity_keys
    ]
    source_ids = {row.source_id for row in citations}
    sources = [session.get(Source, sid) for sid in source_ids if sid]
    sources = [row for row in sources if row is not None]

    by_country: Counter[str] = Counter()
    by_agency: Counter[str] = Counter()
    by_category: Counter[str] = Counter()
    by_status: Counter[str] = Counter()
    by_year: Counter[str] = Counter()
    by_launch_status: Counter[str] = Counter()
    by_launch_type: Counter[str] = Counter()
    for mission in missions:
        org = _mission_org(session, mission)
        by_country[(org.country.name_fr if org and org.country else "non renseigne")] += 1
        by_agency[(org.acronym or org.name) if org else "non renseignee"] += 1
        by_category[mission.category or "non renseignee"] += 1
        by_status[mission.outcome or mission.status] += 1
        reference = mission_reference_date(mission)
        if reference is not None:
            by_year[str(reference.year)] += 1
    for launch in launches:
        by_launch_status[launch.status] += 1
        by_launch_type[launch.launch_type or "non renseigne"] += 1

    actual_launches = [row for row in launches if row.launch_type != "essai-au-sol"]
    ground_tests = [row for row in launches if row.launch_type == "essai-au-sol"]
    failed = sum(1 for row in actual_launches if row.status == "echec")
    failed_attempts = sum(1 for row in launches if row.status in {"echec", "echec-au-sol"})
    def link_counts(rows: list[ExternalLink]) -> tuple[int, int, int]:
        functional = sum(
            1 for link in rows if link.verified_at is not None and link.http_status == 200
        )
        unverified = sum(1 for link in rows if link.verified_at is None)
        broken = sum(
            1 for link in rows if link.verified_at is not None and link.http_status != 200
        )
        return functional, unverified, broken

    mission_ok, mission_unverified, mission_broken = link_counts(links)
    programme_ok, programme_unverified, programme_broken = link_counts(programme_links)
    functional = mission_ok + programme_ok
    unverified = mission_unverified + programme_unverified
    broken = mission_broken + programme_broken
    multi_launch = sum(1 for mission in missions if len(mission.launches) > 1)
    contested = sum(1 for obj in objects if obj.status and "contest" in obj.status)
    without_cospar = sum(1 for obj in objects if not obj.cospar_id)

    return {
        "periode": {"debut": PERIOD_START.isoformat(), "fin": PERIOD_END.isoformat()},
        "missions_identifiees": len(missions),
        "missions_integrees": len(missions),
        "missions_en_attente": 0,
        "missions_rejetees": 0,
        "exclusions_documentees": 4,
        "missions_hors_file_candidates": max(0, len(missions) - 1 - 18),
        "missions_par_annee": dict(sorted(by_year.items())),
        "missions_multi_lancements": multi_launch,
        "missions_sans_objet": no_object,
        "tentatives_totales": len(launches),
        "tirs_orbitaux": len(actual_launches),
        # ``lancements`` reste l'alias historique des tirs orbitaux : il ne
        # doit jamais inclure un essai au sol.
        "lancements": len(actual_launches),
        "essais_au_sol": len(ground_tests),
        "lancements_echoues": failed,
        "tentatives_echouees": failed_attempts,
        "tentatives_par_type": dict(by_launch_type.most_common()),
        "lancements_par_statut": dict(by_launch_status.most_common()),
        "objets": len(objects),
        "objets_sans_cospar": without_cospar,
        "objets_orbite_contestee": contested,
        "instruments": len(instruments),
        "liaisons_instruments": len(instrument_links),
        "evenements": len(events),
        "evenements_distincts": sum(1 for event in events if event.canonical_event_id is None),
        "organisations_principales": len(by_agency),
        "sources_citees": len(sources),
        "citations": len(citations),
        "liens_documentaires": len(links) + len(programme_links),
        "liens_fonctionnels": functional,
        "liens_non_verifies": unverified,
        "liens_non_fonctionnels": broken,
        "liens_mission": len(links),
        "liens_mission_fonctionnels": mission_ok,
        "liens_mission_non_verifies": mission_unverified,
        "liens_mission_non_fonctionnels": mission_broken,
        "liens_programme": len(programme_links),
        "liens_programme_fonctionnels": programme_ok,
        "liens_programme_non_verifies": programme_unverified,
        "liens_programme_non_fonctionnels": programme_broken,
        "candidats_integres": session.query(Candidate).filter(
            Candidate.id <= 18, Candidate.status == "integre"
        ).count(),
        "candidats_1957_1959_en_attente": session.query(Candidate).filter(
            Candidate.id <= 18, Candidate.status == "en-attente"
        ).count(),
        "par_pays": dict(by_country.most_common()),
        "par_agence": dict(by_agency.most_common()),
        "par_categorie": dict(by_category.most_common()),
        "par_resultat": dict(by_status.most_common()),
        "lacunes": [
            "Exclusions du decompte (4 categories) : tirs suborbitaux Vanguard TV-0 a TV-2, essais Nike-Cajun et missiles sans charge utile spatiale, projet Pilot/NOTSNIK, etages et debris non autonomes.",
            f"{without_cospar} objet(s) de la periode sans identifiant COSPAR verifie.",
            "Les identifiants NORAD ne sont renseignes que lorsqu'ils sont attestes ; plusieurs objets en sont depourvus.",
            "Les charges utiles de Discoverer 3/4 et de Transit 1A n'ont pas d'objet spatial cree, faute d'objet orbital identifie.",
        ],
    }


PERIOD_1960_1964_START = date(1960, 1, 1)
PERIOD_1960_1964_END = date(1964, 12, 31)


def coverage_lot_1960_1964(session: Session) -> dict:
    """Couverture detaillee du lot 1960-1964, sans extrapolation."""
    missions = []
    for mission in session.scalars(select(Mission)):
        reference = mission_reference_date(mission)
        if reference is not None and PERIOD_1960_1964_START <= reference <= PERIOD_1960_1964_END:
            missions.append(mission)
    mission_ids = [mission.id for mission in missions]
    launches = list(session.scalars(select(Launch).where(Launch.mission_id.in_(mission_ids)))) if mission_ids else []
    objects = list(session.scalars(select(SpaceObject).where(SpaceObject.mission_id.in_(mission_ids)))) if mission_ids else []
    events = list(session.scalars(select(Event).where(Event.mission_id.in_(mission_ids)))) if mission_ids else []
    instrument_links = list(session.scalars(select(MissionInstrument).where(
        MissionInstrument.mission_id.in_(mission_ids)
    ))) if mission_ids else []
    instruments = {link.instrument_id for link in instrument_links}
    links = list(session.scalars(select(ExternalLink).where(
        ExternalLink.entity_type == "mission", ExternalLink.entity_id.in_(mission_ids)
    ))) if mission_ids else []
    no_object = 0
    if mission_ids:
        linked_mission_ids = {row.mission_id for row in session.scalars(select(ObjectMission).where(
            ObjectMission.mission_id.in_(mission_ids)
        ))}
        no_object = len(set(mission_ids) - linked_mission_ids)

    entity_keys = {("mission", mid) for mid in mission_ids}
    entity_keys |= {("launch", row.id) for row in launches}
    entity_keys |= {("space_object", row.id) for row in objects}
    entity_keys |= {("event", row.id) for row in events}
    entity_keys |= {("instrument", iid) for iid in instruments}
    citations = [
        row for row in session.scalars(select(Citation))
        if (row.entity_type, row.entity_id) in entity_keys
    ]
    source_ids = {row.source_id for row in citations}
    sources = [session.get(Source, sid) for sid in source_ids if sid]
    sources = [row for row in sources if row is not None]

    by_country: Counter[str] = Counter()
    by_agency: Counter[str] = Counter()
    by_category: Counter[str] = Counter()
    by_status: Counter[str] = Counter()
    by_year: Counter[str] = Counter()
    by_launch_status: Counter[str] = Counter()
    by_launch_type: Counter[str] = Counter()
    for mission in missions:
        org = _mission_org(session, mission)
        by_country[(org.country.name_fr if org and org.country else "non renseigne")] += 1
        by_agency[(org.acronym or org.name) if org else "non renseignee"] += 1
        by_category[mission.category or "non renseignee"] += 1
        by_status[mission.outcome or mission.status] += 1
        reference = mission_reference_date(mission)
        if reference is not None:
            by_year[str(reference.year)] += 1
    for launch in launches:
        by_launch_status[launch.status] += 1
        by_launch_type[launch.launch_type or "non renseigne"] += 1

    orbital = [row for row in launches if row.launch_type == "tir-orbital"]
    suborbital = [row for row in launches if row.launch_type == "tir-suborbital"]
    ground_tests = [row for row in launches if row.launch_type == "essai-au-sol"]
    failed = sum(1 for row in launches if row.status == "echec")
    functional = sum(1 for link in links if link.verified_at is not None and link.http_status == 200)
    unverified = sum(1 for link in links if link.verified_at is None)
    broken = sum(1 for link in links if link.verified_at is not None and link.http_status != 200)
    without_cospar = sum(1 for obj in objects if not obj.cospar_id)

    return {
        "periode": {"debut": PERIOD_1960_1964_START.isoformat(), "fin": PERIOD_1960_1964_END.isoformat()},
        "missions_identifiees": len(missions),
        "missions_integrees": len(missions),
        "missions_en_attente": session.query(Candidate).filter(
            Candidate.reviewed_at.is_not(None), Candidate.status == "en-attente"
        ).count(),
        "missions_rejetees": session.query(Candidate).filter(
            Candidate.reviewed_at.is_not(None), Candidate.status == "rejete"
        ).count(),
        # 16 candidats ont ete integres au total (7 initiaux + 9 valides en
        # 2026) ; le reste du lot provient du recensement NSSDCA.
        "missions_hors_file_candidates": max(0, len(missions) - 16),
        "missions_par_annee": dict(sorted(by_year.items())),
        "missions_multi_lancements": sum(1 for mission in missions if len(mission.launches) > 1),
        "missions_sans_objet": no_object,
        "tentatives_totales": len(launches),
        "tirs_orbitaux": len(orbital),
        "tirs_suborbitaux": len(suborbital),
        "lancements": len(orbital) + len(suborbital),
        "essais_au_sol": len(ground_tests),
        "lancements_echoues": failed,
        "tentatives_echouees": failed,
        "tentatives_par_type": dict(by_launch_type.most_common()),
        "lancements_par_statut": dict(by_launch_status.most_common()),
        "objets": len(objects),
        "objets_sans_cospar": without_cospar,
        "instruments": len(instruments),
        "liaisons_instruments": len(instrument_links),
        "evenements": len(events),
        "evenements_distincts": sum(1 for event in events if event.canonical_event_id is None),
        "organisations_principales": len(by_agency),
        "sources_citees": len(sources),
        "citations": len(citations),
        "liens_documentaires": len(links),
        "liens_fonctionnels": functional,
        "liens_non_verifies": unverified,
        "liens_non_fonctionnels": broken,
        "par_pays": dict(by_country.most_common()),
        "par_agence": dict(by_agency.most_common()),
        "par_categorie": dict(by_category.most_common()),
        "par_resultat": dict(by_status.most_common()),
        "lacunes": [
            f"{without_cospar} objet(s) de la periode sans identifiant COSPAR verifie : les deux capsules Mercury suborbitales, qui n'ont jamais atteint l'orbite.",
            "Aucune mission nationale francaise, japonaise ou chinoise n'est integree pour 1960-1964 : la France et le Japon n'ont pas encore de satellite national en orbite avant 1965, la Chine avant 1970. Cette absence est documentee et ne signifie pas qu'aucun essai suborbital n'a eu lieu.",
            "Les neuf anciens candidats (Transit 1B, Telstar 1, Alouette 1, Ariel 1, San Marco 1, Korabl-Sputnik 1/2, Discoverer 13/14) sont integres via des sources alternatives ; leurs pages NSSDCA restent inutilisables et ne sont pas presentees comme consultees.",
            "Deux conflits de date sont conserves : Alouette 1 (28 septembre NASA contre 29 septembre CSA/Space 40) et San Marco 1 (14 decembre 20:20 UTC dans Space 40 contre 15 decembre NASA/ASI).",
            "Les identifiants NORAD ne sont pas renseignes pour l'ensemble des objets ; une campagne de rapprochement COSPAR/NORAD reste necessaire.",
        ],
    }


def gaps(session: Session) -> list[str]:
    """Lacunes structurelles explicites, a traiter par le recensement."""
    messages: list[str] = []
    by_decade = coverage_by_decade(session)
    empty = [label for label, count in by_decade.items() if count == 0 and label != "date inconnue"]
    if empty:
        messages.append(
            "Aucune mission recensee pour : " + ", ".join(empty) + ". "
            "Ce n'est pas une preuve d'absence : le recensement historique par decennie reste a executer."
        )
    if by_decade.get("date inconnue"):
        messages.append(
            f"{by_decade['date inconnue']} mission(s) sans date de lancement : a documenter avant tout comptage."
        )
    from atlas.models import SpaceObject

    missing_cospar = sum(
        1 for obj in session.scalars(select(SpaceObject)) if not obj.cospar_id
    )
    if missing_cospar:
        messages.append(
            f"{missing_cospar} objet(s) sans COSPAR : identifiants a etablir via NSSDCA/GCAT."
        )
    return messages


def build_report(session: Session) -> dict:
    return {
        "genere_le": datetime.utcnow().replace(microsecond=0).isoformat(),
        "methode": METHOD_NOTE,
        "par_decennie": coverage_by_decade(session),
        "par_agence": coverage_by_agency(session),
        "par_pays": coverage_by_country(session),
        "par_categorie": coverage_by_category(session),
        "par_statut": coverage_by_status(session),
        "lot_1957_1959": coverage_lot_1957_1959(session),
        "lot_1960_1964": coverage_lot_1960_1964(session),
        "lacunes": gaps(session),
    }


def persist_snapshot(session: Session, report: dict) -> int:
    created = 0
    for dimension in ("par_decennie", "par_agence", "par_pays", "par_categorie", "par_statut"):
        for bucket, value in report[dimension].items():
            session.add(
                CoverageSnapshot(
                    dimension=dimension,
                    bucket=bucket,
                    metrics_json=json.dumps({"missions": value}),
                    method_note=report["methode"],
                )
            )
            created += 1
    session.flush()
    return created


def write_markdown(report: dict, path: Path | None = None) -> Path:
    target = path or (DOCS_DIR / "COVERAGE.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Rapport de couverture",
        "",
        f"Genere le **{report['genere_le']}**.",
        "",
        "## Methode",
        "",
        report["methode"],
        "",
        "## Missions par decennie",
        "",
        "| Decennie | Missions |",
        "| --- | ---: |",
    ]
    for label, count in report["par_decennie"].items():
        lines.append(f"| {label} | {count} |")
    lot = report.get("lot_1957_1959")
    if lot:
        lines += [
            "", "## Lot historique 1957-1959", "",
            "Ce lot est le premier recensement controle. Les chiffres ci-dessous "
            "decrivent le contenu integre, pas une exhaustivite historique.", "",
            "| Indicateur | Valeur |", "| --- | ---: |",
            f"| Missions integrees | {lot['missions_integrees']} |",
            f"| Missions en attente | {lot['missions_en_attente']} |",
            f"| Missions rejetees | {lot['missions_rejetees']} |",
            f"| Exclusions documentees (hors missions) | {lot['exclusions_documentees']} |",
            f"| Missions hors file initiale | {lot['missions_hors_file_candidates']} |",
            f"| Enregistrements de tentatives (tirs + essais) | {lot['tentatives_totales']} |",
            f"| Tirs orbitaux | {lot['tirs_orbitaux']} |",
            f"| Essais au sol (non comptes comme tirs) | {lot['essais_au_sol']} |",
            f"| Lancements echoues | {lot['lancements_echoues']} |",
            f"| Tentatives echouees | {lot['tentatives_echouees']} |",
            f"| Objets spatiaux | {lot['objets']} |",
            f"| Instruments distincts | {lot['instruments']} |",
            f"| Evenements | {lot['evenements']} |",
            f"| Sources citees | {lot['sources_citees']} |",
            f"| Citations | {lot['citations']} |",
            f"| Liens documentaires | {lot['liens_documentaires']} |",
            f"| Liens fonctionnels | {lot['liens_fonctionnels']} |",
            f"| Liens non verifies | {lot['liens_non_verifies']} |",
            f"| Liens non fonctionnels | {lot['liens_non_fonctionnels']} |",
            f"| - dont liens mission | {lot['liens_mission']} |",
            f"| - dont liens programme | {lot['liens_programme']} |",
        ]
        lines += ["", "### Repartition par pays", "", "| Pays | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_pays"].items()]
        lines += ["", "### Repartition par agence principale", "", "| Agence | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_agence"].items()]
        lines += ["", "### Repartition par categorie", "", "| Categorie | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_categorie"].items()]
        lines += ["", "### Repartition par resultat", "", "| Resultat | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_resultat"].items()]
        lines += ["", "### Lacunes du lot", ""]
        lines += [f"- {item}" for item in lot["lacunes"]]
    lot = report.get("lot_1960_1964")
    if lot:
        lines += [
            "", "## Lot historique 1960-1964", "",
            "Ce lot est le deuxieme recensement controle. Les chiffres ci-dessous "
            "decrivent le contenu integre, pas une exhaustivite historique.", "",
            "| Indicateur | Valeur |", "| --- | ---: |",
            f"| Missions integrees | {lot['missions_integrees']} |",
            f"| Missions en attente | {lot['missions_en_attente']} |",
            f"| Missions rejetees | {lot['missions_rejetees']} |",
            f"| Missions hors file initiale | {lot['missions_hors_file_candidates']} |",
            f"| Enregistrements de tentatives (tirs + essais) | {lot['tentatives_totales']} |",
            f"| Tirs orbitaux | {lot['tirs_orbitaux']} |",
            f"| Tirs suborbitaux | {lot['tirs_suborbitaux']} |",
            f"| Essais au sol (non comptes comme tirs) | {lot['essais_au_sol']} |",
            f"| Lancements echoues | {lot['lancements_echoues']} |",
            f"| Objets spatiaux | {lot['objets']} |",
            f"| Objets sans COSPAR | {lot['objets_sans_cospar']} |",
            f"| Instruments distincts | {lot['instruments']} |",
            f"| Evenements (dont distincts) | {lot['evenements']} ({lot['evenements_distincts']}) |",
            f"| Sources citees | {lot['sources_citees']} |",
            f"| Citations | {lot['citations']} |",
            f"| Liens documentaires | {lot['liens_documentaires']} |",
            f"| Liens fonctionnels | {lot['liens_fonctionnels']} |",
            f"| Liens non verifies | {lot['liens_non_verifies']} |",
            f"| Liens non fonctionnels | {lot['liens_non_fonctionnels']} |",
        ]
        lines += ["", "### Missions 1960-1964 par annee", "", "| Annee | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["missions_par_annee"].items()]
        lines += ["", "### Repartition 1960-1964 par pays", "", "| Pays | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_pays"].items()]
        lines += ["", "### Repartition 1960-1964 par agence principale", "", "| Agence | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_agence"].items()]
        lines += ["", "### Repartition 1960-1964 par categorie", "", "| Categorie | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_categorie"].items()]
        lines += ["", "### Repartition 1960-1964 par resultat", "", "| Resultat | Missions |", "| --- | ---: |"]
        lines += [f"| {label} | {count} |" for label, count in lot["par_resultat"].items()]
        lines += ["", "### Lacunes du lot 1960-1964", ""]
        lines += [f"- {item}" for item in lot["lacunes"]]
    for title, key in [
        ("Missions par agence principale", "par_agence"),
        ("Missions par pays de l'agence principale", "par_pays"),
        ("Missions par categorie", "par_categorie"),
        ("Missions par statut", "par_statut"),
    ]:
        lines += ["", f"## {title}", "", "| Valeur | Missions |", "| --- | ---: |"]
        for label, count in report[key].items():
            lines.append(f"| {label} | {count} |")
    lines += ["", "## Lacunes identifiees", ""]
    if report["lacunes"]:
        lines += [f"- {item}" for item in report["lacunes"]]
    else:
        lines.append("- Aucune lacune structurelle detectee par les controles automatiques.")
    lines += [
        "",
        "## Limites",
        "",
        "Ce rapport ne demontre pas l'exhaustivite du catalogue. Il mesure la couverture "
        "documentee a cette date, avec ses sources. Une mission absente peut simplement "
        "ne pas encore avoir ete recensee ou etre non publique.",
        "",
    ]
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def write_all(session: Session) -> dict:
    report = build_report(session)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "coverage.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    path = write_markdown(report)
    persist_snapshot(session, report)
    return {"report": report, "markdown": str(path)}
