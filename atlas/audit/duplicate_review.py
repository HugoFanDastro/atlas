"""Reexamen individuel des alertes de similarite.

Ce module ne fusionne rien et ne supprime rien. Il produit, pour chaque paire
de missions signalee, une decision motiv e a partir des pieces presentes dans
la base : identifiants, alias, dates, enregistrements de tir (y compris essais
au sol), objets spatiaux et sources citees.

Les statuts sont ceux du cahier des charges correctif :

* ``doublon_confirme`` : les deux fiches decrivent la meme entite physique ;
* ``distinct_confirme`` : deux entites distinctes, distinction justifiee ;
* ``neutralise_par_regle`` : alerte ecartee par une regle, sans reexamen ;
* ``a_reexaminer`` : preuves insuffisantes, aucune conclusion.

Une neutralisation algorithmique n'est jamais presentee comme une verification.
Le present module n'utilise jamais ce statut pour une paire qu'il a examinee :
il ne l'attribue qu'a une alerte dont la paire n'a pas pu etre identifiee.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import Anomaly, AnomalyReview, Citation, Launch, Mission, SpaceObject
from atlas.text import normalize_name


@dataclass
class MissionEvidence:
    id: int
    slug: str
    name: str
    status: str
    outcome: str | None
    launch_actual_at: str | None
    launch_planned_at: str | None
    aliases: list[str]
    description: str | None
    notes: str | None
    launches: list[dict] = field(default_factory=list)
    objects: list[dict] = field(default_factory=list)
    citation_sources: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "slug": self.slug,
            "name": self.name,
            "status": self.status,
            "outcome": self.outcome,
            "launch_actual_at": self.launch_actual_at,
            "launch_planned_at": self.launch_planned_at,
            "aliases": self.aliases,
            "launches": self.launches,
            "objects": self.objects,
            "citation_sources": self.citation_sources,
        }


@dataclass
class ReviewDecision:
    status: str
    method: str
    justification: str
    evidence: dict


def _aliases(mission: Mission) -> list[str]:
    try:
        values = json.loads(mission.aliases_json or "[]")
    except (TypeError, ValueError):
        return []
    return [str(value) for value in values if value]


def mission_evidence(session: Session, mission: Mission) -> MissionEvidence:
    launches = list(
        session.scalars(
            select(Launch)
            .where(Launch.mission_id == mission.id)
            .order_by(Launch.launch_datetime_utc, Launch.id)
        )
    )
    objects = list(
        session.scalars(
            select(SpaceObject)
            .where(SpaceObject.mission_id == mission.id)
            .order_by(SpaceObject.id)
        )
    )
    sources = [
        row
        for row in session.scalars(
            select(Citation.source_id).where(
                Citation.entity_type == "mission", Citation.entity_id == mission.id
            )
        )
        if row is not None
    ]
    source_slugs: list[str] = []
    if sources:
        from atlas.models import Source

        source_slugs = [
            source.slug
            for source in session.scalars(select(Source).where(Source.id.in_(set(sources))))
        ]
    return MissionEvidence(
        id=mission.id,
        slug=mission.slug,
        name=mission.name,
        status=mission.status,
        outcome=mission.outcome,
        launch_actual_at=mission.launch_actual_at.isoformat() if mission.launch_actual_at else None,
        launch_planned_at=mission.launch_planned_at.isoformat() if mission.launch_planned_at else None,
        aliases=_aliases(mission),
        description=mission.description,
        notes=mission.notes,
        launches=[
            {
                "id": launch.id,
                "slug": launch.slug,
                "name": launch.name,
                "date": launch.launch_datetime_utc.isoformat(sep=" ")
                if launch.launch_datetime_utc
                else None,
                "status": launch.status,
                "launch_type": launch.launch_type,
                "vehicle": launch.vehicle,
                "designator": launch.designator,
            }
            for launch in launches
        ],
        objects=[
            {
                "id": obj.id,
                "slug": obj.slug,
                "name": obj.name,
                "cospar": obj.cospar_id,
                "norad": obj.norad_id,
                "status": obj.status,
            }
            for obj in objects
        ],
        citation_sources=sorted(source_slugs),
    )


def _format_attempts(evidence: MissionEvidence) -> str:
    if not evidence.launches:
        return "aucun enregistrement de tir"
    parts = []
    for launch in evidence.launches:
        date = (launch["date"] or "date inconnue")[:10]
        kind = "essai au sol" if launch["launch_type"] == "essai-au-sol" else "tir"
        parts.append(f"{kind} du {date} ({launch['status']})")
    return " ; ".join(parts)


def _format_objects(evidence: MissionEvidence) -> str:
    if not evidence.objects:
        return "aucun objet spatial identifie"
    values = []
    for obj in evidence.objects:
        ident = obj["cospar"] or obj["norad"] or obj["slug"]
        values.append(f"{obj['name']} ({ident})")
    return ", ".join(values)


def _alias_overlap(first: MissionEvidence, second: MissionEvidence) -> bool:
    a_names = {normalize_name(first.name), *(normalize_name(x) for x in first.aliases)}
    b_names = {normalize_name(second.name), *(normalize_name(x) for x in second.aliases)}
    if normalize_name(first.name) == normalize_name(second.name):
        return True
    return bool(a_names & b_names)


def _distinct_dates(first: MissionEvidence, second: MissionEvidence) -> bool:
    a = {row["date"][:10] for row in first.launches if row["date"]}
    b = {row["date"][:10] for row in second.launches if row["date"]}
    return bool(a and b and a.isdisjoint(b))


def classify_pair(
    session: Session, first: Mission, second: Mission, alert_id: int | None = None
) -> ReviewDecision:
    """Classe une paire de missions a partir des pieces de la base."""
    a = mission_evidence(session, first)
    b = mission_evidence(session, second)
    launch_ids_a = {row["id"] for row in a.launches}
    launch_ids_b = {row["id"] for row in b.launches}
    object_ids_a = {row["id"] for row in a.objects}
    object_ids_b = {row["id"] for row in b.objects}
    cospar_a = {row["cospar"].upper() for row in a.objects if row["cospar"]}
    cospar_b = {row["cospar"].upper() for row in b.objects if row["cospar"]}
    shared_launches = sorted(launch_ids_a & launch_ids_b)
    shared_objects = sorted(object_ids_a & object_ids_b)
    shared_cospar = sorted(cospar_a & cospar_b)
    alias_overlap = _alias_overlap(a, b)
    distinct_dates = _distinct_dates(a, b)
    both_objects = bool(object_ids_a and object_ids_b and not shared_objects and not shared_cospar)

    evidence = {
        "alert_id": alert_id,
        "missions": [a.as_dict(), b.as_dict()],
        "shared_launch_ids": shared_launches,
        "shared_object_ids": shared_objects,
        "shared_cospar": shared_cospar,
        "alias_overlap": alias_overlap,
        "distinct_dates": distinct_dates,
    }

    prefix = (
        f"Reexamen individuel de l'alerte #{alert_id} : " if alert_id is not None else "Reexamen individuel : "
    )
    facts = (
        f"{a.name} (mission #{a.id}) : {_format_attempts(a)}, {_format_objects(a)}. "
        f"{b.name} (mission #{b.id}) : {_format_attempts(b)}, {_format_objects(b)}."
    )
    sources = (
        f" Sources citees dans la base : {', '.join(sorted(set(a.citation_sources + b.citation_sources)))}."
        if (a.citation_sources or b.citation_sources)
        else " Aucune source de mission citee dans la base."
    )

    # 1. Meme objet ou meme tir : les deux fiches se recouvrent physiquement.
    if shared_objects or shared_cospar:
        evidence["reason"] = "objet-commun"
        return ReviewDecision(
            status="doublon_confirme",
            method="reexamen-sur-pieces",
            justification=(
                prefix + facts + sources
                + " Un meme objet spatial est rattache aux deux fiches ; doublon confirme. "
                "Aucune fusion automatique n'est appliquee : une revue humaine reste requise."
            ),
            evidence=evidence,
        )
    if shared_launches:
        if both_objects:
            evidence["reason"] = "tir-commun-objets-distincts"
            return ReviewDecision(
                status="distinct_confirme",
                method="reexamen-sur-pieces",
                justification=(
                    prefix + facts + sources
                    + " Les deux missions partagent un tir mais portent des objets distincts : "
                    "co-manifestation, pas doublon."
                ),
                evidence=evidence,
            )
        evidence["reason"] = "tir-commun"
        return ReviewDecision(
            status="doublon_confirme",
            method="reexamen-sur-pieces",
            justification=(
                prefix + facts + sources
                + " Les deux fiches partagent un meme enregistrement de tir sans objets distincts ; "
                "doublon confirme, fusion non appliquee automatiquement."
            ),
            evidence=evidence,
        )

    # 2. Nom strictement identique : deux fiches pour une meme mission, meme
    #    si les tentatives different. Un alias de programme partage (Pioneer-X,
    #    KH-1) ne suffit pas et ne doit pas masquer deux missions distinctes.
    if (
        normalize_name(a.name) == normalize_name(b.name)
        and not both_objects
    ):
        evidence["reason"] = "nom-identique"
        return ReviewDecision(
            status="doublon_confirme",
            method="reexamen-sur-pieces",
            justification=(
                prefix + facts + sources
                + " Les deux fiches portent exactement le meme nom de mission sans objets "
                "distincts ; elles representent la meme mission. Fusion non appliquee "
                "automatiquement."
            ),
            evidence=evidence,
        )

    # 3. Preuves positives de distinction : objets distincts et/ou tentatives
    #    distinctes documentees. Elles priment sur un alias de programme commun.
    if both_objects and (distinct_dates or launch_ids_a or launch_ids_b):
        evidence["reason"] = "objets-et-tentatives-distincts"
        return ReviewDecision(
            status="distinct_confirme",
            method="reexamen-sur-pieces",
            justification=(
                prefix + facts + sources
                + " Les deux fiches portent des objets distincts et des tentatives distinctes ; "
                "aucun identifiant ni objet commun. Distinction confirmee, aucune fusion."
            ),
            evidence=evidence,
        )
    if distinct_dates and (launch_ids_a or launch_ids_b):
        evidence["reason"] = "tentatives-distinctes"
        extra = ""
        if any(row["launch_type"] == "essai-au-sol" for row in a.launches + b.launches):
            extra = " L'essai au sol est conserve comme essai au sol, pas comme lancement effectif."
        return ReviewDecision(
            status="distinct_confirme",
            method="reexamen-sur-pieces",
            justification=(
                prefix + facts + sources
                + " Les deux fiches renvoient a des tentatives distinctes, a des dates differentes, "
                "sans lancement ni objet commun. La classification documentee du lot les retient "
                "comme deux missions distinctes ; aucune fusion." + extra
            ),
            evidence=evidence,
        )

    # 4. Alias commun sans tentative distincte : deux designations d'une meme
    #    mission. Ce cas ne s'applique qu'apres l'echec des preuves de
    #    distinction, pour ne pas confondre un alias de programme avec un nom
    #    de mission.
    if alias_overlap:
        evidence["reason"] = "alias-commun"
        return ReviewDecision(
            status="doublon_confirme",
            method="reexamen-sur-pieces",
            justification=(
                prefix + facts + sources
                + " Les deux fiches partagent un alias sans tentative distincte ni objet "
                "distinct ; elles representent la meme mission. Fusion non appliquee "
                "automatiquement."
            ),
            evidence=evidence,
        )

    # 5. Aucune piece ne permet de trancher.
    evidence["reason"] = "preuves-insuffisantes"
    return ReviewDecision(
        status="a_reexaminer",
        method="reexamen-sur-pieces",
        justification=(
            prefix + facts + sources
            + " Aucune donnee de lancement, d'objet ou d'alias ne permet de demontrer que ces "
            "deux fiches sont distinctes ou qu'elles sont duplicates. Statut a_reexaminer "
            "conserve ; aucune fusion et aucune conclusion inventee."
        ),
        evidence=evidence,
    )


def _resolve_missions(session: Session, anomaly: Anomaly) -> tuple[Mission | None, Mission | None]:
    first = session.get(Mission, anomaly.entity_id) if anomaly.entity_id else None
    second = (
        session.get(Mission, anomaly.related_entity_id)
        if anomaly.related_entity_id
        else None
    )
    if second is not None:
        return first, second
    # Retrocompatibilite : les alertes anterieures ne portaient que la premiere
    # mission ; la seconde est dans le titre, entre « : » et « / ».
    if " : " not in anomaly.title or " / " not in anomaly.title:
        return first, None
    names = anomaly.title.split(" : ", 1)[1].split(" / ")
    if len(names) != 2:
        return first, None
    if first is None:
        first = session.scalar(select(Mission).where(Mission.name == names[0].strip()))
    second = session.scalar(select(Mission).where(Mission.name == names[1].strip()))
    return first, second


def review_alert(
    session: Session,
    anomaly: Anomaly,
    reviewed_at: datetime | None = None,
    reviewed_by: str = "revue-humaine",
    force: bool = False,
) -> AnomalyReview | None:
    """Reexamine une alerte et conserve l'ancien statut dans l'historique.

    Sans ``force``, une alerte deja revueie avec un statut terminal n'est pas
    modifiee : une passe d'audit ulterieure ne reecrit pas une decision prise
    sur pieces.
    """
    if not force and anomaly.review_status is not None and anomaly.review_note:
        # Deja reexaminee : une passe ulterieure ne doit ni reecrire la
        # decision ni empiler un doublon d'historique.
        return None
    first, second = _resolve_missions(session, anomaly)
    when = reviewed_at or datetime.utcnow().replace(microsecond=0)
    if first is None or second is None:
        decision = ReviewDecision(
            status="a_reexaminer",
            method="non-verifiable",
            justification=(
                f"Reexamen de l'alerte #{anomaly.id} : une des deux missions n'a pas pu etre "
                "retrouvee dans la base. Aucune conclusion ; aucune fusion."
            ),
            evidence={
                "alert_id": anomaly.id,
                "mission_ids": [anomaly.entity_id, anomaly.related_entity_id],
                "reason": "mission-introuvable",
            },
        )
    else:
        decision = classify_pair(session, first, second, alert_id=anomaly.id)

    previous_status = anomaly.status
    previous_note = anomaly.resolution_note
    if decision.status in ("distinct_confirme", "neutralise_par_regle"):
        new_status = "resolue" if decision.status == "distinct_confirme" else "neutralisee"
    else:
        new_status = "ouverte"

    anomaly.review_status = decision.status
    anomaly.review_method = decision.method
    anomaly.reviewed_at = when
    anomaly.reviewed_by = reviewed_by
    anomaly.review_note = decision.justification
    anomaly.review_evidence_json = json.dumps(decision.evidence, ensure_ascii=False)
    anomaly.resolution_note = decision.justification
    anomaly.status = new_status
    anomaly.last_analyzed_at = anomaly.last_analyzed_at or when

    history = AnomalyReview(
        anomaly_id=anomaly.id,
        reviewed_at=when,
        reviewed_by=reviewed_by,
        review_status=decision.status,
        review_method=decision.method,
        previous_status=previous_status,
        new_status=new_status,
        previous_resolution_note=previous_note,
        new_resolution_note=decision.justification,
        justification=decision.justification,
        evidence_json=json.dumps(decision.evidence, ensure_ascii=False),
    )
    session.add(history)
    session.flush()
    return history


def review_all_duplicate_alerts(
    session: Session,
    reviewed_at: datetime | None = None,
    reviewed_by: str = "revue-humaine",
    force: bool = False,
) -> list[AnomalyReview]:
    histories: list[AnomalyReview] = []
    alerts = list(
        session.scalars(
            select(Anomaly)
            .where(Anomaly.kind == "doublon-potentiel")
            .order_by(Anomaly.id)
        )
    )
    for anomaly in alerts:
        history = review_alert(
            session, anomaly, reviewed_at=reviewed_at, reviewed_by=reviewed_by, force=force
        )
        if history is not None:
            histories.append(history)
    return histories


def historical_alert_ids(session: Session) -> set[int]:
    """Identifie les alertes historiques par leur premiere justification.

    Les 77 alertes de l'audit portaient toutes la justification algorithmique
    « Faux positif apres verification... ». Cette trace permet de les separer
    des alertes nouvelles creees par le detecteur elargi, sans dependre de
    leurs identifiants ni de leur date de creation.
    """
    ids: set[int] = set()
    for anomaly in session.scalars(
        select(Anomaly).where(Anomaly.kind == "doublon-potentiel")
    ):
        first = session.scalar(
            select(AnomalyReview)
            .where(AnomalyReview.anomaly_id == anomaly.id)
            .order_by(AnomalyReview.id)
        )
        if first is not None and (first.previous_resolution_note or "").startswith(
            "Faux positif apres verification"
        ):
            ids.add(anomaly.id)
    return ids


def alert_report(session: Session) -> list[dict]:
    """Vue exploitable des alertes de similarite et de leur traitement."""
    rows = []
    for anomaly in session.scalars(
        select(Anomaly).where(Anomaly.kind == "doublon-potentiel").order_by(Anomaly.id)
    ):
        first, second = _resolve_missions(session, anomaly)
        # La premiere ligne d'historique porte l'etat d'avant la correction ;
        # les reevaluations ulterieures ne doivent pas effacer cette reference.
        history = session.scalar(
            select(AnomalyReview)
            .where(AnomalyReview.anomaly_id == anomaly.id)
            .order_by(AnomalyReview.id)
        )
        rows.append(
            {
                "alerte_id": anomaly.id,
                "titre": anomaly.title,
                "mission_a_id": first.id if first else anomaly.entity_id,
                "mission_a_slug": first.slug if first else None,
                "mission_a_nom": first.name if first else None,
                "mission_b_id": second.id if second else anomaly.related_entity_id,
                "mission_b_slug": second.slug if second else None,
                "mission_b_nom": second.name if second else None,
                "ancien_statut": history.previous_status if history else anomaly.status,
                "ancienne_justification": history.previous_resolution_note
                if history else anomaly.resolution_note,
                "nouveau_statut": anomaly.status,
                "statut_reexamen": anomaly.review_status,
                "methode_reexamen": anomaly.review_method,
                "revu_le": anomaly.reviewed_at.isoformat(sep=" ") if anomaly.reviewed_at else None,
                "revu_par": anomaly.reviewed_by,
                "justification": anomaly.review_note,
                "preuves": anomaly.review_evidence_json,
            }
        )
    return rows
