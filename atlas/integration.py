"""Intégration contrôlée des propositions, sur copie isolée uniquement.

Une proposition n'est jamais intégrée sur la seule présence de
``requires_review=True`` : ce drapeau indique qu'une revue est nécessaire. Une
approbation explicite, nominative et liée à la version exacte de la proposition
est requise. Le plan porte lui-même une empreinte ; il est revalidé au moment de
son application, y compris les valeurs existantes, les collisions, les preuves
et les approbations.

Aucune fonction de ce module ne connaît ``data/atlas.db``. Le module prépare et
applique un plan dans une transaction avec point de sauvegarde : une erreur
annule toutes les écritures du lot. Chaque modification produit une ligne de
``ChangeLog`` conservant l'ancienne valeur, la nouvelle, la source et l'extrait.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import ChangeLog, Citation, Mission, SpaceObject

COSPAR_RE = re.compile(r"^\d{4}-\d{3}[A-Z]{1,3}$")
NORAD_RE = re.compile(r"^\d{1,6}$")

ALLOWED_FIELDS = {
    "space_object": {
        "cospar_id", "norad_id", "mass_kg", "launch_date",
        "orbit_class", "orbit_details",
    },
    "mission": {"official_name", "acronym", "launch_actual_at"},
}

#: Champs qui ne font pas partie de l'identité scientifique de la proposition.
VERSION_EXCLUDED = {"approval", "proposal_version", "generated_at"}

#: Seule portée autorisée par ce module : une copie isolée.
APPROVAL_SCOPE = "integration_copie"

#: Un marqueur de test n'est jamais une approbation humaine. La comparaison
#: ignore les séparateurs pour couvrir ``PROD17_TEST_ONLY_NOT_HUMAN`` et ses
#: variantes ponctuées.
_TEST_APPROVAL_MARKER = re.compile(r"TESTONLY|NOTHUMAN")


def _is_test_approval_marker(value: Any) -> bool:
    normalized = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    return bool(_TEST_APPROVAL_MARKER.search(normalized))


class IntegrationRefusee(RuntimeError):
    """Le plan ne peut pas être appliqué sans violer une règle."""


def _canonical(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def proposal_version(proposal: dict) -> str:
    """Empreinte stable de la proposition, hors approbation et horodatage."""
    payload = {
        key: value
        for key, value in proposal.items()
        if key not in VERSION_EXCLUDED
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def approve_proposal(
    proposal: dict,
    *,
    approved_by: str,
    approved_at: str | None = None,
    scope: str = APPROVAL_SCOPE,
) -> dict:
    """Retourne une copie approuvée, liée à la version courante.

    Cette fonction ne décide pas qu'une proposition est scientifiquement juste :
    elle enregistre une décision humaine explicite et la version exacte à
    laquelle elle s'applique. Une modification ultérieure invalide l'approbation.
    """
    if not approved_by.strip():
        raise ValueError("approbation sans auteur")
    if _is_test_approval_marker(approved_by):
        raise ValueError("marqueur de test interdit comme approbation reelle")
    if scope != APPROVAL_SCOPE:
        raise ValueError(f"portée d'approbation interdite : {scope}")
    approved = copy.deepcopy(proposal)
    version = proposal_version(approved)
    approved["proposal_version"] = version
    approved["approval"] = {
        "approved": True,
        "approved_by": approved_by.strip(),
        "approved_at": approved_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "proposal_version": version,
        "scope": scope,
    }
    return approved


def _entity(session: Session, entity_type: str, entity_id: int):
    if entity_type == "space_object":
        return session.get(SpaceObject, entity_id)
    if entity_type == "mission":
        return session.get(Mission, entity_id)
    return None


def _verified_evidence(proposal: dict) -> list[dict]:
    return [
        item
        for item in proposal.get("evidence", [])
        if item.get("quote_status") == "extrait" and (item.get("quote") or "").strip()
    ]


def _validate_value(field_name: str, value: Any) -> str | None:
    text = "" if value is None else str(value).strip()
    if not text:
        return "valeur proposee vide"
    if field_name == "cospar_id" and not COSPAR_RE.match(text):
        return f"cospar_id invalide : {text}"
    if field_name == "norad_id" and not NORAD_RE.match(text):
        return f"norad_id invalide : {text}"
    if field_name == "launch_actual_at":
        try:
            date.fromisoformat(text)
        except ValueError:
            return f"date invalide : {text}"
    if field_name == "mass_kg":
        try:
            number = float(text)
        except (TypeError, ValueError):
            return f"masse invalide : {text}"
        if not math.isfinite(number) or number <= 0:
            return f"masse non finie ou non positive : {text}"
    if field_name == "orbit_class" and len(text) > 60:
        return f"orbit_class trop longue : {len(text)} caracteres"
    if field_name == "orbit_details" and len(text) > 240:
        return f"orbit_details trop longue : {len(text)} caracteres"
    if field_name in {"orbit_class", "orbit_details"} and any(ord(char) < 32 for char in text):
        return f"{field_name} contient un caractere de controle"
    return None


def _approval_reasons(proposal: dict) -> list[str]:
    reasons: list[str] = []
    approval = proposal.get("approval")
    if not isinstance(approval, dict):
        return ["approbation explicite absente"]
    if approval.get("approved") is not True:
        reasons.append("approbation non accordee")
    if not str(approval.get("approved_by") or "").strip():
        reasons.append("approbation sans auteur")
    if _is_test_approval_marker(approval.get("approved_by")):
        reasons.append("marqueur de test interdit comme approbation reelle")
    if not str(approval.get("approved_at") or "").strip():
        reasons.append("approbation sans horodatage")
    if approval.get("scope") != APPROVAL_SCOPE:
        reasons.append(f"portee d'approbation invalide : {approval.get('scope')}")
    version = proposal_version(proposal)
    if proposal.get("proposal_version") != version:
        reasons.append("version de proposition obsolete ou absente")
    if approval.get("proposal_version") != version:
        reasons.append("approbation liee a une autre version de proposition")
    return reasons


def validate_proposal(session: Session, proposal: dict) -> list[str]:
    """Retourne les motifs de refus, sans jamais corriger la proposition."""
    reasons: list[str] = []
    entity_type = proposal.get("entity_type")
    entity_id = proposal.get("entity_id")
    field_name = proposal.get("field_name")
    if entity_type not in ALLOWED_FIELDS or field_name not in ALLOWED_FIELDS[entity_type]:
        return [f"champ non integrable : {entity_type}.{field_name}"]
    if proposal.get("status") != "proposee":
        reasons.append(f"statut non proposable : {proposal.get('status')}")
    if not proposal.get("requires_review"):
        reasons.append("revue signalee absente")
    reasons.extend(_approval_reasons(proposal))
    if proposal.get("confidence") not in {"A", "B", "C"}:
        reasons.append("confiance absente ou insuffisante")
    evidence = _verified_evidence(proposal)
    if not evidence:
        reasons.append("aucun extrait verifiable")
    for item in evidence:
        if not item.get("source_url"):
            reasons.append("extrait sans URL de source")
        if not item.get("quote"):
            reasons.append("extrait vide")
    value_error = _validate_value(field_name, proposal.get("proposed_value"))
    if value_error:
        reasons.append(value_error)
    entity = _entity(session, entity_type, int(entity_id)) if entity_id is not None else None
    if entity is None:
        reasons.append("entite absente")
        return reasons
    current = getattr(entity, field_name)
    if current not in (None, ""):
        if str(current) == str(proposal.get("proposed_value")):
            reasons.append("valeur deja presente")
        elif proposal.get("change_type") == "correction":
            expected = proposal.get("expected_current_value")
            if expected is None or str(current) != str(expected):
                reasons.append(
                    "valeur actuelle differente de la version attendue : "
                    f"{current!r} != {expected!r}"
                )
        else:
            reasons.append(f"collision avec la valeur existante : {current}")
    if field_name in {"cospar_id", "norad_id"}:
        model = SpaceObject
        column = getattr(model, field_name)
        other = session.scalar(
            select(model).where(column == str(proposal.get("proposed_value")), model.id != entity_id)
        )
        if other is not None:
            reasons.append(f"collision {field_name} avec {other.slug} (#{other.id})")
    return reasons


def _batch_collisions(proposals: list[dict]) -> dict[str, list[str]]:
    """Détecte les collisions internes avant toute écriture."""
    reasons: dict[str, list[str]] = {}
    seen_fields: dict[tuple, str] = {}
    seen_values: dict[tuple, str] = {}
    for proposal in proposals:
        pid = str(proposal.get("proposal_id") or "")
        field_key = (
            proposal.get("entity_type"),
            proposal.get("entity_id"),
            proposal.get("field_name"),
        )
        value_key = (
            proposal.get("field_name"),
            str(proposal.get("proposed_value")),
        )
        if field_key in seen_fields:
            reasons.setdefault(pid, []).append(
                f"collision interne : meme entite/champ que {seen_fields[field_key]}"
            )
        else:
            seen_fields[field_key] = pid
        if proposal.get("field_name") in {"cospar_id", "norad_id"}:
            if value_key in seen_values:
                reasons.setdefault(pid, []).append(
                    f"collision interne : meme valeur que {seen_values[value_key]}"
                )
            else:
                seen_values[value_key] = pid
    return reasons


def _plan_version(accepted: list[dict]) -> str:
    return hashlib.sha256(
        _canonical({
            "format": "atlas/prod14/integration_plan/1",
            "accepted": [proposal_version(item) for item in accepted],
        }).encode("utf-8")
    ).hexdigest()


def build_plan(session: Session, proposals: list[dict]) -> dict:
    """Sépare les propositions applicables des refus, sans écrire.

    Une proposition sans approbation explicite est refusée. Les collisions
    internes au lot sont refusées avant toute application ; le plan reçoit une
    empreinte qui sera vérifiée à nouveau par ``apply_plan``.
    """
    accepted: list[dict] = []
    rejected: list[dict] = []
    candidates: list[dict] = []
    for proposal in proposals:
        candidate = copy.deepcopy(proposal)
        version = proposal_version(candidate)
        if candidate.get("proposal_version") not in (None, version):
            candidate["proposal_version"] = candidate.get("proposal_version")
        else:
            candidate["proposal_version"] = version
        candidates.append(candidate)
    batch = _batch_collisions(candidates)
    for candidate in candidates:
        reasons = validate_proposal(session, candidate)
        reasons.extend(batch.get(str(candidate.get("proposal_id") or ""), []))
        if reasons:
            rejected.append(
                {
                    "proposal_id": candidate.get("proposal_id"),
                    "entity_type": candidate.get("entity_type"),
                    "entity_id": candidate.get("entity_id"),
                    "field_name": candidate.get("field_name"),
                    "motifs": reasons,
                }
            )
        else:
            accepted.append(candidate)
    return {
        "format": "atlas/prod14/integration_plan/1",
        "execute": False,
        "accepted": accepted,
        "rejected": rejected,
        "counts": {
            "propositions": len(proposals),
            "acceptees": len(accepted),
            "refusees": len(rejected),
        },
        "plan_version": _plan_version(accepted),
        "regle": (
            "approbation explicite et versionnee requise ; aucune integration "
            "en base principale ; copie isolee uniquement"
        ),
    }


def apply_plan(
    session: Session,
    plan: dict,
    *,
    fail_after: int | None = None,
    applied_by: str = "atlas-prod14",
) -> dict:
    """Applique un plan approuvé, après revalidation complète.

    ``fail_after`` n'existe que pour les tests d'interruption. Toute erreur
    annule les écritures du lot et laisse la session dans son état antérieur.
    """
    if plan.get("execute") is not False:
        raise IntegrationRefusee("le plan doit etre marque execute=False avant application")
    accepted = plan.get("accepted")
    if not isinstance(accepted, list):
        raise IntegrationRefusee("plan sans liste accepted")
    expected = _plan_version(accepted)
    if plan.get("plan_version") != expected:
        raise IntegrationRefusee("plan obsolete ou modifie depuis sa construction")
    batch = _batch_collisions(accepted)
    if batch:
        raise IntegrationRefusee(f"collisions internes au lot : {batch}")
    applied: list[dict] = []
    citations_created = 0
    savepoint = session.begin_nested()
    try:
        for proposal in accepted:
            # La revalidation lit l'état courant, y compris les écritures déjà
            # appliquées dans ce lot (flush après chaque proposition).
            reasons = validate_proposal(session, proposal)
            if reasons:
                raise IntegrationRefusee(
                    f"proposition {proposal.get('proposal_id')} refusee a l'application : "
                    + " ; ".join(reasons)
                )
            entity = _entity(session, proposal["entity_type"], int(proposal["entity_id"]))
            if entity is None:
                raise IntegrationRefusee("entite disparue pendant le plan")
            field_name = proposal["field_name"]
            old_value = getattr(entity, field_name)
            new_value = proposal["proposed_value"]
            setattr(entity, field_name, new_value)
            evidence = _verified_evidence(proposal)
            first = evidence[0] if evidence else {}
            approval = proposal.get("approval") or {}
            source_id = first.get("source_id")
            if source_id is not None:
                source_id = int(source_id)
                existing_citation = session.scalar(
                    select(Citation).where(
                        Citation.entity_type == proposal["entity_type"],
                        Citation.entity_id == int(proposal["entity_id"]),
                        Citation.field_name == field_name,
                        Citation.source_id == source_id,
                    )
                )
                if existing_citation is None:
                    session.add(
                        Citation(
                            entity_type=proposal["entity_type"],
                            entity_id=int(proposal["entity_id"]),
                            field_name=field_name,
                            source_id=source_id,
                            note=first.get("quote"),
                            confidence=proposal.get("confidence") or "C",
                            retrieved_at=datetime.utcnow().replace(microsecond=0),
                        )
                    )
                    citations_created += 1
            note = (
                f"proposal_id={proposal.get('proposal_id')}; "
                f"proposal_version={proposal.get('proposal_version')}; "
                f"approved_by={approval.get('approved_by')}; "
                f"approved_at={approval.get('approved_at')}"
            )
            if first.get("quote"):
                note += "; extrait_sha256=" + hashlib.sha256(
                    first["quote"].encode("utf-8")
                ).hexdigest()
            session.add(
                ChangeLog(
                    entity_type=proposal["entity_type"],
                    entity_id=int(proposal["entity_id"]),
                    field_name=field_name,
                    old_value=None if old_value is None else str(old_value),
                    new_value=str(new_value),
                    change_type="integration_proposee",
                    source_id=first.get("source_id"),
                    confidence=proposal.get("confidence") or "D",
                    applied_by=applied_by,
                    review_status="validee",
                    note=note,
                )
            )
            session.flush()
            applied.append(
                {
                    "proposal_id": proposal.get("proposal_id"),
                    "entity_type": proposal["entity_type"],
                    "entity_id": int(proposal["entity_id"]),
                    "field_name": field_name,
                    "old_value": old_value,
                    "new_value": new_value,
                }
            )
            if fail_after is not None and len(applied) >= fail_after:
                raise RuntimeError("interruption simulee pendant l'integration")
        savepoint.commit()
    except Exception:
        savepoint.rollback()
        raise
    return {
        "format": "atlas/prod14/integration_apply/1",
        "applied": applied,
        "count": len(applied),
        "citations_created": citations_created,
        "rollback_on_error": True,
        "journal": "ChangeLog",
        "plan_version": expected,
    }
