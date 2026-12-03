"""Detection de doublons et d'identifiants contradictoires.

Aucune fusion automatique : on produit des indices, une priorite et une
explication. La decision reste humaine et documentee.

Depuis la phase corrective, la regle de voisinage numerique ne supprime plus
une alerte : deux missions soeurs (``Spoutnik 1`` / ``Spoutnik 2``) restent
signalees, avec un indice algorithmique explicite. Une alerte n'est jamais
marquee resolue par la seule disparition d'un signal : le reexamen individuel
est assure par :mod:`atlas.audit.duplicate_review`.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import Anomaly, Mission, SpaceObject
from atlas.provenance import upsert_anomaly
from atlas.text import normalize_name


@dataclass
class Finding:
    kind: str
    title: str
    detail: str
    priority: str
    entity_type: str
    entity_id: int | None
    related_entity_id: int | None = None
    similarity: float = 0.0
    rule_hint: str | None = None


def _rule_hint(tokens_a: list[str], tokens_b: list[str]) -> str | None:
    """Indice de ressemblance, jamais une decision.

    ``voisinage-numerique`` couvre deux missions soeurs numerotees ;
    ``variante-de-designation`` couvre une lettre intercalee (Explorer 1 /
    Explorer S-1). Ces indices aident le relecteur mais ne l'exemptent pas de
    verifier les lancements, les objets et les sources.
    """
    if (
        len(tokens_a) > 1 and len(tokens_b) > 1
        and tokens_a[:-1] == tokens_b[:-1]
        and tokens_a[-1] != tokens_b[-1]
        and any(ch.isdigit() for ch in tokens_a[-1])
        and any(ch.isdigit() for ch in tokens_b[-1])
    ):
        return "voisinage-numerique"
    shorter, longer = sorted((tokens_a, tokens_b), key=len)
    if (
        len(longer) == len(shorter) + 1
        and longer[-1] == shorter[-1]
        and longer[:-2] == shorter[:-1]
        and len(longer[-2]) <= 2
    ):
        return "variante-de-designation"
    return None


def find_mission_duplicates(session: Session, threshold: float = 0.9) -> list[Finding]:
    missions = list(session.scalars(select(Mission)))
    findings: list[Finding] = []
    for i, first in enumerate(missions):
        for second in missions[i + 1:]:
            a, b = normalize_name(first.name), normalize_name(second.name)
            if not a or not b:
                continue
            ratio = SequenceMatcher(None, a, b).ratio()
            same_year = (
                first.launch_actual_at and second.launch_actual_at
                and first.launch_actual_at.year == second.launch_actual_at.year
            )
            same_acronym = (
                first.acronym and second.acronym
                and first.acronym.strip().upper() == second.acronym.strip().upper()
            )
            tokens_a = re.findall(r"[a-z0-9]+", a)
            tokens_b = re.findall(r"[a-z0-9]+", b)
            hint = _rule_hint(tokens_a, tokens_b)
            if not (ratio >= threshold or (same_acronym and same_year) or hint):
                continue
            hint_text = (
                f" Indice algorithmique : {hint} (indice, pas preuve)."
                if hint else ""
            )
            findings.append(
                Finding(
                    kind="doublon-potentiel",
                    title=f"Doublon potentiel de mission : {first.name} / {second.name}",
                    detail=(
                        f"Similarite nominale {ratio:.2f}. "
                        f"Lancements : {first.launch_actual_at} / {second.launch_actual_at}. "
                        "Aucune fusion automatique : verifier les alias, les tentatives, "
                        "les objets et les identifiants." + hint_text
                    ),
                    priority="moyenne" if ratio >= threshold else "basse",
                    entity_type="mission",
                    entity_id=first.id,
                    related_entity_id=second.id,
                    similarity=ratio,
                    rule_hint=hint,
                )
            )
    return findings


def find_object_conflicts(session: Session) -> list[Finding]:
    findings: list[Finding] = []
    by_cospar: dict[str, list[SpaceObject]] = {}
    by_norad: dict[str, list[SpaceObject]] = {}
    for obj in session.scalars(select(SpaceObject)):
        if obj.cospar_id:
            by_cospar.setdefault(obj.cospar_id.strip().upper(), []).append(obj)
        if obj.norad_id:
            by_norad.setdefault(obj.norad_id.strip(), []).append(obj)
    for cospar, objs in by_cospar.items():
        if len(objs) > 1:
            findings.append(
                Finding(
                    kind="identifiant-contradictoire",
                    title=f"COSPAR {cospar} utilise par {len(objs)} objets",
                    detail=", ".join(o.slug for o in objs) + " — un identifiant COSPAR est unique par objet.",
                    priority="haute",
                    entity_type="space_object",
                    entity_id=objs[0].id,
                )
            )
    for norad, objs in by_norad.items():
        cospars = {o.cospar_id for o in objs if o.cospar_id}
        if len(cospars) > 1:
            findings.append(
                Finding(
                    kind="identifiant-contradictoire",
                    title=f"NORAD {norad} associe a plusieurs COSPAR",
                    detail=f"COSPAR distincts : {sorted(cospars)}",
                    priority="haute",
                    entity_type="space_object",
                    entity_id=objs[0].id,
                )
            )
    return findings


def record_findings(session: Session, findings: list[Finding]) -> int:
    created = 0
    for finding in findings:
        upsert_anomaly(
            session,
            kind=finding.kind,
            title=finding.title,
            detail=finding.detail,
            priority=finding.priority,
            entity_type=finding.entity_type,
            entity_id=finding.entity_id,
            related_entity_id=finding.related_entity_id,
        )
        created += 1
    return created


def analyze(session: Session) -> list[Finding]:
    findings = find_mission_duplicates(session) + find_object_conflicts(session)
    record_findings(session, findings)
    # Aucune resolution automatique : une alerte qui n'est plus produite reste
    # dans l'historique avec son statut. Seul un reexamen documente peut la
    # clore, la neutraliser ou la declarer distincte.
    session.flush()
    return findings
