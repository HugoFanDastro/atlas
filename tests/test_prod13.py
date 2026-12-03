"""PROD13 : garde-fous scientifiques, acquisitions préparées et intégration."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from atlas.acquisitions import parse_satcat_csv, proposals_from_gcat, proposals_from_satcat
from atlas.audit.psatcat import EXPECTED_HEADER
from atlas.autocomplete import (
    Evidence,
    applicability_warnings,
    evaluate_field,
    evaluate_item,
    local_evidence,
    missing_fields,
)
from atlas.filiation import declarer, evaluer_filiations
from atlas.http_budget import (
    BudgetDepasse,
    BudgetHttp,
    RedirectionDepassee,
    UrlRefusee,
    VolumeDepasse,
)
from atlas.integration import (
    IntegrationRefusee,
    apply_plan,
    approve_proposal,
    build_plan,
)
from atlas.models import ChangeLog, Citation, Launch, Mission, Source, SpaceObject


def _source(level="A", slug="source-a", url="https://nasa.gov/source", organisation="NASA"):
    return Source(
        slug=slug,
        title=f"Source {slug}",
        url=url,
        organisation=organisation,
        level=level,
        source_type="html",
    )


def _object(session, *, name="Discoverer 5", cospar=None, norad=None, intl="1959 Epsilon 1"):
    obj = SpaceObject(slug=f"objet-{name.lower().replace(' ', '-')}", name=name)
    obj.cospar_id = cospar
    obj.norad_id = norad
    obj.intl_designator = intl
    session.add(obj)
    session.flush()
    return obj


def _launch(session, *, mission=None, when=datetime(1959, 8, 13), launch_type="tir-orbital"):
    launch = Launch(
        slug=f"lancement-{launch_type}-{mission.id if mission else 'sans'}",
        name="Lancement de test",
        mission_id=mission.id if mission else None,
        launch_datetime_utc=when,
        launch_type=launch_type,
    )
    session.add(launch)
    session.flush()
    return launch


def _missing(session, entity_type, field_name, entity_id):
    return next(
        item
        for item in missing_fields(session)
        if item["entity_type"] == entity_type
        and item["entity_id"] == entity_id
        and item["field_name"] == field_name
    )


def _psatcat(rows):
    lines = ["#" + "\t".join(EXPECTED_HEADER), "# Updated 2026 Nov 28 1200:00"]
    for row in rows:
        values = dict.fromkeys(EXPECTED_HEADER, "-")
        values.update(row)
        lines.append("\t".join(values[field] for field in EXPECTED_HEADER))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# filiation
# ---------------------------------------------------------------------------
def test_filiation_rejects_url_variants_of_the_same_institution():
    nasa_a = declarer("https://nssdc.gsfc.nasa.gov/nmc/spacecraft/display.action?id=X")
    nasa_b = declarer("https://science.nasa.gov/mission/x/")
    result = evaluer_filiations([nasa_a, nasa_b])
    assert result["etat"] == "dependance_etablie"
    assert result["familles"] == ["NASA"]


def test_filiation_unwraps_archive_and_accepts_distinct_primary_families():
    nro = declarer(
        "https://web.archive.org/web/20240319110252/https://www.nro.gov/Portals/65/corona.pdf"
    )
    assert nro.famille == "NRO"
    result = evaluer_filiations([nro, declarer("https://nssdc.gsfc.nasa.gov/page")])
    assert result["etat"] == "etablie"
    assert set(result["familles"]) == {"NRO", "NASA"}


def test_filiation_never_makes_unknown_or_aggregate_independent():
    unknown = declarer("https://example.test/document")
    assert unknown.famille.startswith("inconnue")
    assert evaluer_filiations([unknown, declarer("https://nasa.gov/a")])["etat"] == "inconnue"
    aggregate = declarer("https://en.wikipedia.org/wiki/X")
    assert evaluer_filiations([aggregate, declarer("https://esa.int/x")])["etat"] == "probable"


# ---------------------------------------------------------------------------
# citation, extrait, dérivation
# ---------------------------------------------------------------------------
def _citation_case(session, note):
    source = _source("A", slug=f"source-{abs(hash(note))}")
    obj = _object(session, name="Discoverer 5")
    launch = _launch(session)
    obj.launch_id = launch.id
    session.add(source)
    session.flush()
    session.add(
        Citation(
            entity_type="space_object",
            entity_id=obj.id,
            field_name="intl_designator",
            source_id=source.id,
            note=note,
            confidence="A",
        )
    )
    session.commit()
    return obj


def test_empty_citation_is_not_replaced_by_generic_text(empty_session):
    obj = _citation_case(empty_session, "")
    evidence = local_evidence(empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id))
    assert evidence[0].quote == ""
    assert evidence[0].quote_status == "absent"
    assert "extrait" in evaluate_item(
        empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id)
    )["reason"]


def test_generic_citation_is_not_an_excerpt(empty_session):
    obj = _citation_case(empty_session, "Caracteristique de l'objet documentee par la source.")
    evidence = local_evidence(empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id))
    assert evidence[0].quote_status == "citation"
    assert evaluate_item(
        empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id)
    )["status"] == "insuffisante"


def test_explicit_excerpt_can_found_a_proposal(empty_session):
    obj = _citation_case(empty_session, "extrait: designation internationale 1959 Epsilon 1")
    proposal = evaluate_item(
        empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id)
    )
    assert proposal["status"] == "proposee"
    assert proposal["proposed_value"] == "1959-005A"
    assert proposal["evidence"][0]["quote_status"] == "extrait"


def test_two_c_sources_of_same_family_are_not_independent(empty_session):
    first = _source("C", slug="c1", url="https://nssdc.gsfc.nasa.gov/a")
    second = _source("C", slug="c2", url="https://science.nasa.gov/b")
    obj = _object(empty_session, name="Objet C", intl="1959 Zeta 1")
    launch = _launch(empty_session, when=datetime(1959, 8, 19))
    empty_session.add_all([first, second])
    empty_session.flush()
    obj.launch_id = launch.id
    for source, note in ((first, "extrait: source 1"), (second, "extrait: source 2")):
        empty_session.add(
            Citation(
                entity_type="space_object", entity_id=obj.id,
                field_name="intl_designator", source_id=source.id,
                note=note, confidence="C",
            )
        )
    empty_session.commit()
    proposal = evaluate_item(
        empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id)
    )
    assert proposal["status"] == "insuffisante"
    assert "non independantes" in proposal["reason"]


# ---------------------------------------------------------------------------
# type de vol et applicabilité
# ---------------------------------------------------------------------------
def test_missing_launch_type_is_not_assumed_orbital(empty_session):
    source = _source("A", slug="date-source")
    mission = Mission(slug="mission-type-absent", name="Mission type absent", status="terminee")
    empty_session.add_all([source, mission])
    empty_session.flush()
    launch = _launch(empty_session, mission=mission, when=datetime(2024, 1, 2), launch_type="")
    empty_session.add(
        Citation(
            entity_type="launch", entity_id=launch.id, field_name="launch_datetime_utc",
            source_id=source.id, note="extrait: date 2024-01-02", confidence="A",
        )
    )
    empty_session.commit()
    item = _missing(empty_session, "mission", "launch_actual_at", mission.id)
    assert local_evidence(empty_session, item) == []
    assert evaluate_item(empty_session, item)["status"] == "insuffisante"


def test_suborbital_applicability_requires_cited_launch_type_and_flags_orbit(empty_session):
    source = _source("A", slug="nssdca-sub")
    obj = _object(empty_session, name="Mercury-Redstone 3", intl=None)
    obj.orbit_class = "orbite-terrestre-basse"
    obj.orbit_details = "Earths Orbit"
    launch = _launch(empty_session, when=datetime(1961, 5, 5), launch_type="tir-suborbital")
    empty_session.add_all([source, launch])
    empty_session.flush()
    obj.launch_id = launch.id
    empty_session.add(
        Citation(
            entity_type="launch", entity_id=launch.id, field_name="launch_type",
            source_id=source.id, note="Tir suborbital documente", confidence="A",
        )
    )
    empty_session.commit()
    item = _missing(empty_session, "space_object", "cospar_id", obj.id)
    proposal = evaluate_item(empty_session, item)
    assert proposal["status"] == "non_applicable"
    assert "vol suborbital" in proposal["reason"]
    assert "contradiction locale" in applicability_warnings(empty_session, item)[0]


def test_suborbital_without_cited_type_is_not_declared_non_applicable(empty_session):
    obj = _object(empty_session, name="Mercury-Redstone 4", intl=None)
    launch = _launch(empty_session, when=datetime(1961, 7, 21), launch_type="tir-suborbital")
    empty_session.add(launch)
    empty_session.flush()
    obj.launch_id = launch.id
    empty_session.commit()
    proposal = evaluate_item(
        empty_session, _missing(empty_session, "space_object", "norad_id", obj.id)
    )
    assert proposal["status"] != "non_applicable"


def test_future_or_cancelled_mission_has_no_actual_launch_date(empty_session):
    future = Mission(
        slug="mission-future", name="Mission future", status="en-developpement",
        phase="developpement",
    )
    cancelled = Mission(
        slug="mission-annulee", name="Mission annulee", status="annulee", phase="annulee",
    )
    empty_session.add_all([future, cancelled])
    empty_session.commit()
    for mission in (future, cancelled):
        proposal = evaluate_item(
            empty_session, _missing(empty_session, "mission", "launch_actual_at", mission.id)
        )
        assert proposal["status"] == "non_applicable"
        assert "aucun vol" in proposal["reason"]


# ---------------------------------------------------------------------------
# SATCAT / GCAT
# ---------------------------------------------------------------------------
def test_satcat_evidence_is_a_localized_excerpt(empty_session):
    obj = _object(empty_session, name="Discoverer 5", cospar="1959-005A")
    empty_session.commit()
    rows = parse_satcat_csv(
        "NORAD_CAT_ID,OBJECT_TYPE,SATNAME,INTLDES,LAUNCH\n"
        "20,PAYLOAD,Discoverer 5,1959-005A,1959-08-13\n"
    )
    proposals = proposals_from_satcat(
        empty_session, rows, source_title="CelesTrak SATCAT",
        source_url="https://celestrak.org/pub/satcat.csv",
    )
    assert len(proposals) == 1
    assert proposals[0]["proposed_value"] == "20"
    assert proposals[0]["evidence"][0]["quote_status"] == "extrait"
    assert proposals[0]["evidence"][0]["source_family"] == "CELESTRAK"
    assert proposals[0]["confidence"] == "B"


def test_satcat_accepts_the_current_object_schema():
    rows = parse_satcat_csv(
        "OBJECT_NAME,OBJECT_ID,NORAD_CAT_ID,OBJECT_TYPE,LAUNCH_DATE\n"
        "SPUTNIK 2,1957-002A,3,PAY,1957-11-03\n"
    )
    assert rows == [
        {
            "norad_id": "3",
            "name": "SPUTNIK 2",
            "cospar_id": "1957-002A",
            "launch_date": "1957-11-03",
            "object_type": "PAY",
        }
    ]


def test_gcat_matches_by_designator_before_name(empty_session):
    mission = Mission(slug="mission-gcat", name="Nom different", status="terminee")
    empty_session.add(mission)
    empty_session.flush()
    _launch(empty_session, mission=mission, when=datetime(2024, 1, 2)).designator = "2024-001A"
    empty_session.commit()
    text = _psatcat([{"JCAT": "S00001", "Piece": "2024-001A", "Name": "Autre nom", "LDate": "2024 Jan  2"}])
    proposals = proposals_from_gcat(empty_session, text)
    assert len(proposals) == 1
    assert proposals[0]["status"] == "proposee"
    assert proposals[0]["proposed_value"] == "2024-01-02"
    assert proposals[0]["evidence"][0]["quote_status"] == "extrait"


def test_gcat_name_only_match_is_unique_and_flagged(empty_session):
    mission = Mission(slug="mission-gcat-nom", name="Mission Test", status="terminee")
    empty_session.add(mission)
    empty_session.commit()
    text = _psatcat([{"JCAT": "S00002", "Piece": "2024-002A", "Name": "Mission Test", "LDate": "2024 Feb  3"}])
    proposals = proposals_from_gcat(empty_session, text)
    assert len(proposals) == 1
    assert proposals[0]["proposed_value"] == "2024-02-03"
    assert proposals[0]["warnings"]


def test_gcat_ambiguous_name_is_not_assimilated(empty_session):
    mission = Mission(slug="mission-gcat-ambigu", name="Mission Test", status="terminee")
    empty_session.add(mission)
    empty_session.commit()
    text = _psatcat(
        [
            {"JCAT": "S00003", "Piece": "2024-003A", "Name": "Mission Test", "LDate": "2024 Mar  4"},
            {"JCAT": "S00004", "Piece": "2024-004A", "Name": "Mission Test", "LDate": "2024 Apr  5"},
        ]
    )
    assert proposals_from_gcat(empty_session, text) == []


def test_gcat_does_not_date_a_development_or_cancelled_mission(empty_session):
    future = Mission(
        slug="mission-gcat-future", name="Mission Test", status="en-developpement",
        phase="developpement",
    )
    cancelled = Mission(
        slug="mission-gcat-annulee", name="Mission Test", status="annulee",
        phase="annulee",
    )
    empty_session.add_all([future, cancelled])
    empty_session.commit()
    text = _psatcat(
        [{"JCAT": "S00005", "Piece": "2024-005A", "Name": "Mission Test", "LDate": "2024 May  6"}]
    )
    assert proposals_from_gcat(empty_session, text) == []


# ---------------------------------------------------------------------------
# intégration transactionnelle
# ---------------------------------------------------------------------------
def _proposal(entity, field_name, value, *, proposal_id="P1", approved=True):
    proposal = {
        "proposal_id": proposal_id,
        "entity_type": "space_object",
        "entity_id": entity.id,
        "field_name": field_name,
        "current_value": None,
        "proposed_value": value,
        "status": "proposee",
        "confidence": "B",
        "requires_review": True,
        "evidence": [
            {
                "quote_status": "extrait",
                "quote": "SATCAT : NORAD_CAT_ID=20",
                "source_url": "https://celestrak.org/pub/satcat.csv",
                "source_id": None,
            }
        ],
    }
    if approved:
        return approve_proposal(
            proposal,
            approved_by="proprietaire",
            approved_at="2026-11-28T12:00:00+00:00",
        )
    return proposal


def test_integration_plan_accepts_and_journals_valid_proposal(empty_session):
    obj = _object(empty_session, name="Objet integration", cospar=None, intl=None)
    empty_session.commit()
    plan = build_plan(empty_session, [_proposal(obj, "norad_id", "12345")])
    assert plan["counts"] == {"propositions": 1, "acceptees": 1, "refusees": 0}
    assert len(plan["plan_version"]) == 64
    result = apply_plan(empty_session, plan)
    empty_session.commit()
    assert result["count"] == 1
    assert obj.norad_id == "12345"
    assert empty_session.query(ChangeLog).count() == 1


def test_integration_rejects_collision_and_missing_extract(empty_session):
    obj = _object(empty_session, name="Objet collision", cospar="1959-005A", intl=None)
    empty_session.commit()
    plan = build_plan(empty_session, [_proposal(obj, "cospar_id", "1959-006A")])
    assert plan["counts"]["acceptees"] == 0
    assert any("collision" in motif for item in plan["rejected"] for motif in item["motifs"])
    bad = _proposal(obj, "norad_id", "12345")
    bad["evidence"][0]["quote_status"] = "citation"
    plan = build_plan(empty_session, [bad])
    assert plan["counts"]["acceptees"] == 0


def test_integration_rolls_back_the_whole_batch(empty_session):
    first = _object(empty_session, name="Objet rollback 1", cospar=None, intl=None)
    second = _object(empty_session, name="Objet rollback 2", cospar=None, intl=None)
    empty_session.commit()
    plan = build_plan(
        empty_session,
        [
            _proposal(first, "norad_id", "11111", proposal_id="P1"),
            _proposal(second, "norad_id", "22222", proposal_id="P2"),
        ],
    )
    assert plan["counts"]["acceptees"] == 2
    with pytest.raises(RuntimeError, match="interruption"):
        apply_plan(empty_session, plan, fail_after=2)
    empty_session.rollback()
    assert first.norad_id is None and second.norad_id is None
    assert empty_session.query(ChangeLog).count() == 0


def test_integration_requires_explicit_approval(empty_session):
    obj = _object(empty_session, name="Objet sans approbation", cospar=None, intl=None)
    empty_session.commit()
    plan = build_plan(empty_session, [_proposal(obj, "norad_id", "12345", approved=False)])
    assert plan["counts"]["acceptees"] == 0
    assert any("approbation" in motif for item in plan["rejected"] for motif in item["motifs"])


def test_integration_rejects_modified_plan_and_stale_approval(empty_session):
    obj = _object(empty_session, name="Objet plan modifie", cospar=None, intl=None)
    empty_session.commit()
    plan = build_plan(empty_session, [_proposal(obj, "norad_id", "12345")])
    plan["accepted"][0]["proposed_value"] = "99999"
    with pytest.raises(IntegrationRefusee, match="obsolete"):
        apply_plan(empty_session, plan)
    stale = _proposal(obj, "norad_id", "12345")
    stale["proposed_value"] = "99999"
    rebuilt = build_plan(empty_session, [stale])
    assert rebuilt["counts"]["acceptees"] == 0
    assert any("version" in motif for item in rebuilt["rejected"] for motif in item["motifs"])


def test_integration_rejects_internal_collision_before_writing(empty_session):
    obj = _object(empty_session, name="Objet collision interne", cospar=None, intl=None)
    empty_session.commit()
    plan = build_plan(
        empty_session,
        [
            _proposal(obj, "norad_id", "11111", proposal_id="P1"),
            _proposal(obj, "norad_id", "22222", proposal_id="P2"),
        ],
    )
    assert plan["counts"]["acceptees"] == 1
    assert plan["counts"]["refusees"] == 1
    assert any("collision interne" in motif for item in plan["rejected"] for motif in item["motifs"])


def test_integration_revalidates_at_application(empty_session):
    obj = _object(empty_session, name="Objet revalidation", cospar=None, intl=None)
    empty_session.commit()
    plan = build_plan(empty_session, [_proposal(obj, "norad_id", "12345")])
    obj.norad_id = "54321"
    empty_session.commit()
    with pytest.raises(IntegrationRefusee, match="refusee a l'application"):
        apply_plan(empty_session, plan)
    empty_session.rollback()
    assert obj.norad_id == "54321"
    assert empty_session.query(ChangeLog).count() == 0


@pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "Infinity", "0", "-1"])
def test_integration_rejects_non_finite_or_non_positive_mass(empty_session, value):
    obj = _object(empty_session, name=f"Objet masse {value}", cospar=None, intl=None)
    empty_session.commit()
    plan = build_plan(empty_session, [_proposal(obj, "mass_kg", value)])
    assert plan["counts"]["acceptees"] == 0
    assert any("masse" in motif for item in plan["rejected"] for motif in item["motifs"])


# ---------------------------------------------------------------------------
# budget HTTP
# ---------------------------------------------------------------------------
class _FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, *, headers, timeout, max_bytes=None):
        self.calls.append(url)
        return self.responses.pop(0)


def test_http_budget_counts_redirects_as_emissions():
    transport = _FakeTransport(
        [
            SimpleNamespace(status_code=302, headers={"Location": "/next"}, content=b""),
            SimpleNamespace(status_code=200, headers={}, content=b"ok"),
        ]
    )
    client = BudgetHttp(transport=transport, max_emissions=2, max_redirects=1)
    response = client.get("https://example.test/start")
    assert response.status_code == 200
    assert response.redirects == 1
    assert client.emissions == 2
    assert len(client.log) == 2


def test_http_budget_stops_before_extra_emission_and_redirect():
    transport = _FakeTransport(
        [SimpleNamespace(status_code=302, headers={"Location": "/next"}, content=b"")]
    )
    client = BudgetHttp(transport=transport, max_emissions=1, max_redirects=5)
    with pytest.raises(BudgetDepasse):
        client.get("https://example.test/start")
    transport2 = _FakeTransport(
        [
            SimpleNamespace(status_code=302, headers={"Location": "/next"}, content=b""),
            SimpleNamespace(status_code=200, headers={}, content=b"ok"),
        ]
    )
    client2 = BudgetHttp(transport=transport2, max_emissions=2, max_redirects=0)
    with pytest.raises(RedirectionDepassee):
        client2.get("https://example.test/start")


def test_http_budget_rejects_oversized_content():
    transport = _FakeTransport(
        [SimpleNamespace(status_code=200, headers={}, content=b"x" * 20)]
    )
    client = BudgetHttp(transport=transport, max_emissions=1, max_bytes=10)
    with pytest.raises(VolumeDepasse):
        client.get("https://example.test/big")


def test_http_budget_persists_emissions_across_instances(tmp_path):
    ledger = tmp_path / "budget.jsonl"
    first = BudgetHttp(
        transport=_FakeTransport([SimpleNamespace(status_code=200, headers={}, content=b"ok")]),
        max_emissions=1,
        ledger_path=ledger,
    )
    first.get("https://example.test/a")
    second = BudgetHttp(transport=_FakeTransport([]), max_emissions=1, ledger_path=ledger)
    assert second.emissions == 1
    with pytest.raises(BudgetDepasse):
        second.get("https://example.test/b")


def test_http_budget_reservation_survives_transport_failure(tmp_path):
    ledger = tmp_path / "budget.jsonl"

    def failing(url, *, headers, timeout, max_bytes):
        raise TimeoutError("panne simulee")

    first = BudgetHttp(
        transport=failing, max_emissions=2, max_bytes=10, max_total_bytes=100,
        ledger_path=ledger,
    )
    with pytest.raises(TimeoutError):
        first.get("https://example.test/a")
    assert first.emissions == 1
    second = BudgetHttp(transport=_FakeTransport([]), max_emissions=2, max_bytes=10,
                        max_total_bytes=100, ledger_path=ledger)
    assert second.emissions == 1
    assert second.bytes_read == 10


def test_http_budget_refuses_redirect_outside_allowlist():
    transport = _FakeTransport(
        [SimpleNamespace(status_code=302, headers={"Location": "https://evil.test/x"}, content=b"")]
    )
    client = BudgetHttp(
        transport=transport, max_emissions=2, allowed_hosts={"example.test"}
    )
    with pytest.raises(UrlRefusee):
        client.get("https://example.test/start")
    assert client.emissions == 1


def test_http_budget_stops_during_truncated_read():
    transport = _FakeTransport(
        [SimpleNamespace(status_code=200, headers={}, content=b"x" * 10, truncated=True)]
    )
    client = BudgetHttp(transport=transport, max_emissions=1, max_bytes=10, max_total_bytes=100)
    with pytest.raises(VolumeDepasse, match="lecture"):
        client.get("https://example.test/big")
    assert client.bytes_read == 10


def test_http_budget_stops_total_volume_during_second_read():
    transport = _FakeTransport(
        [
            SimpleNamespace(status_code=200, headers={}, content=b"x" * 6),
            SimpleNamespace(status_code=200, headers={}, content=b"x" * 6),
        ]
    )
    client = BudgetHttp(transport=transport, max_emissions=2, max_bytes=6, max_total_bytes=10)
    client.get("https://example.test/a")
    with pytest.raises(VolumeDepasse):
        client.get("https://example.test/b")
    assert client.emissions == 2
    assert client.bytes_read == 10
