"""PROD17 — citation, intégration et invariants du lot d'autocomplétion."""

from __future__ import annotations

import pytest

from atlas.integration import apply_plan, approve_proposal, build_plan
from atlas.models import Citation, SpaceObject, Source


def test_apply_plan_creates_one_citation_and_preserves_the_quote(empty_session):
    source = Source(
        slug="satcat-prod17",
        title="CelesTrak SATCAT",
        url="https://celestrak.org/pub/satcat.csv",
        level="B",
    )
    obj = SpaceObject(slug="objet-citation-prod17", name="Objet citation")
    obj.norad_id = None
    empty_session.add_all([source, obj])
    empty_session.flush()
    proposal = approve_proposal(
        {
            "proposal_id": "P17-CITATION",
            "entity_type": "space_object",
            "entity_id": obj.id,
            "field_name": "norad_id",
            "proposed_value": "4039",
            "status": "proposee",
            "confidence": "B",
            "requires_review": True,
            "evidence": [
                {
                    "quote_status": "extrait",
                    "quote": "SATCAT : NORAD_CAT_ID=4039",
                    "source_url": "https://celestrak.org/pub/satcat.csv",
                    "source_id": source.id,
                }
            ],
        },
        approved_by="prod17-test-suite",
        approved_at="2026-11-28T14:00:00+00:00",
    )
    plan = build_plan(empty_session, [proposal])
    assert plan["counts"]["acceptees"] == 1
    result = apply_plan(empty_session, plan, applied_by="test-prod17")
    empty_session.commit()
    assert result["citations_created"] == 1
    citation = empty_session.query(Citation).one()
    assert citation.entity_id == obj.id
    assert citation.field_name == "norad_id"
    assert citation.source_id == source.id
    assert citation.note == "SATCAT : NORAD_CAT_ID=4039"
    assert obj.norad_id == "4039"


def test_test_only_marker_is_never_an_approval():
    proposal = {
        "proposal_id": "P18-MARKER",
        "entity_type": "space_object",
        "entity_id": 1,
        "field_name": "norad_id",
        "proposed_value": "1",
        "status": "proposee",
        "confidence": "B",
        "requires_review": True,
        "evidence": [
            {
                "quote_status": "extrait",
                "quote": "extrait",
                "source_url": "https://celestrak.org/pub/satcat.csv",
            }
        ],
    }
    with pytest.raises(ValueError, match="marqueur de test"):
        approve_proposal(proposal, approved_by="PROD17_TEST_ONLY_NOT_HUMAN")
