"""PROD12 : autocompletion reelle, finalisation du cycle et acquisitions bornees."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from atlas.acquisitions import (
    BudgetDepasse,
    build_acquisition_plan,
    execute_acquisition,
    parse_satcat_csv,
    proposals_from_satcat,
)
from atlas.audit.psatcat import EXPECTED_HEADER
from atlas.autocomplete import (
    EtatCorrompu,
    JournalCorrompu,
    ProposalStore,
    evaluate_item,
    historical_designator_audit,
    load_checkpoint,
    missing_fields,
    normalize_historical_designator,
    reevaluate_decisions,
    save_checkpoint,
)
from atlas.bot_cycle import run_cycle
from atlas.models import Citation, Event, Launch, Mission, Source, SpaceObject


def _source(level="A", slug="source-a", url=None) -> Source:
    return Source(
        slug=slug,
        title=f"Source {level}",
        url=url or f"https://example.test/{slug}",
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


def _launch(session, mission, *, when=datetime(1959, 8, 13), launch_type="tir-orbital"):
    launch = Launch(
        slug=f"lancement-{mission.id}-{launch_type}",
        name="Lancement de test",
        mission_id=mission.id,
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


def test_historical_designator_normalization_is_strict():
    assert normalize_historical_designator("1958 Zeta 1")["value"] == "1958-006A"
    assert normalize_historical_designator("1959 Epsilon 1")["value"] == "1959-005A"
    assert normalize_historical_designator("1957 Alpha 2")["value"] == "1957-001B"
    assert normalize_historical_designator("1963 Alpha 1")["ok"] is False
    assert normalize_historical_designator("1958-006A")["ok"] is False
    assert normalize_historical_designator("1958 Omega 27")["ok"] is False


def test_historical_audit_detects_preexisting_contradiction(empty_session):
    first = _object(empty_session, name="Vanguard 1", cospar="1958-002B", intl="1958 Beta 2")
    second = _object(empty_session, name="Spoutnik 2", cospar="1957-002A", intl="1957 Alpha 2")
    empty_session.commit()
    audit = historical_designator_audit(empty_session)
    assert audit["accord"] == 1
    assert audit["desaccord"] == 1
    assert audit["fiabilite_observee"] == 0.5
    assert audit["details"]["desaccords"][0]["id"] == second.id
    assert first.id != second.id


def test_cospar_is_proposed_from_cited_historical_designator(empty_session):
    source = _source("A")
    mission = Mission(slug="mission-test", name="Mission test", status="terminee")
    empty_session.add_all([source, mission])
    empty_session.flush()
    obj = _object(empty_session, name="Discoverer 5", intl="1959 Epsilon 1")
    launch = Launch(
        slug="lancement-test",
        name="Lancement",
        launch_datetime_utc=datetime(1959, 8, 13),
        launch_type="tir-orbital",
    )
    empty_session.add(launch)
    empty_session.flush()
    obj.launch_id = launch.id
    empty_session.add(
        Citation(
            entity_type="space_object",
            entity_id=obj.id,
            field_name="intl_designator",
            source_id=source.id,
            note="extrait: désignation internationale « 1959 Epsilon 1 »",
            confidence="A",
        )
    )
    empty_session.commit()
    proposal = evaluate_item(empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id))
    assert proposal["status"] == "proposee"
    assert proposal["proposed_value"] == "1959-005A"
    assert proposal["confidence"] == "A"
    assert proposal["requires_review"] is True
    assert "1959 Epsilon 1" in proposal["evidence"][0]["quote"]


def test_cospar_refuses_a_single_c_source(empty_session):
    source = _source("C", slug="source-c")
    obj = _object(empty_session, name="Discoverer 5")
    launch = Launch(
        slug="lancement-c", name="Lancement", launch_datetime_utc=datetime(1959, 8, 13),
        launch_type="tir-orbital",
    )
    empty_session.add_all([source, launch])
    empty_session.flush()
    obj.launch_id = launch.id
    empty_session.add(
        Citation(
            entity_type="space_object", entity_id=obj.id,
            field_name="intl_designator", source_id=source.id,
            note="extrait: une seule source", confidence="C",
        )
    )
    empty_session.commit()
    proposal = evaluate_item(empty_session, _missing(empty_session, "space_object", "cospar_id", obj.id))
    assert proposal["status"] == "insuffisante"
    assert "source C unique" in proposal["reason"]


def test_cospar_refuses_year_mismatch_and_existing_collision(empty_session):
    source = _source("A")
    year_mismatch = _object(empty_session, name="Objet année", intl="1959 Epsilon 1")
    launch = Launch(
        slug="lancement-1960", name="Lancement", launch_datetime_utc=datetime(1960, 1, 1),
        launch_type="tir-orbital",
    )
    empty_session.add_all([source, launch])
    empty_session.flush()
    year_mismatch.launch_id = launch.id
    empty_session.add(
        Citation(
            entity_type="space_object", entity_id=year_mismatch.id,
            field_name="intl_designator", source_id=source.id,
            note="extrait: désignation 1959 Epsilon 1", confidence="A",
        )
    )
    collision = _object(
        empty_session, name="Autre objet", cospar="1959-005A", intl=None
    )
    duplicate = _object(empty_session, name="Objet collision", intl="1959 Epsilon 1")
    launch_1959 = Launch(
        slug="lancement-1959", name="Lancement", launch_datetime_utc=datetime(1959, 8, 13),
        launch_type="tir-orbital",
    )
    empty_session.add(launch_1959)
    empty_session.flush()
    duplicate.launch_id = launch_1959.id
    empty_session.add(
        Citation(
            entity_type="space_object", entity_id=duplicate.id,
            field_name="intl_designator", source_id=source.id,
            note="extrait: désignation 1959 Epsilon 1", confidence="A",
        )
    )
    empty_session.commit()
    assert evaluate_item(
        empty_session, _missing(empty_session, "space_object", "cospar_id", year_mismatch.id)
    )["status"] == "insuffisante"
    assert evaluate_item(
        empty_session, _missing(empty_session, "space_object", "cospar_id", duplicate.id)
    )["status"] == "insuffisante"
    assert collision.cospar_id == "1959-005A"


def test_static_test_is_not_a_launch_date(empty_session):
    mission = Mission(
        slug="pioneer-p1", name="Pioneer P-1", status="echec",
        phase="essai-au-sol", confidence="B",
    )
    empty_session.add(mission)
    empty_session.flush()
    _launch(empty_session, mission, launch_type="essai-au-sol")
    empty_session.commit()
    proposal = evaluate_item(
        empty_session, _missing(empty_session, "mission", "launch_actual_at", mission.id)
    )
    assert proposal["status"] == "non_applicable"
    assert "essais au sol" in proposal["reason"]


def test_suborbital_objects_have_no_cospar_or_norad(empty_session):
    source = _source("A", slug="nssdca-mercr3")
    obj = _object(empty_session, name="Mercury-Redstone 3", cospar=None, norad=None, intl=None)
    launch = Launch(
        slug="mr-3", name="Mercury-Redstone 3",
        launch_datetime_utc=datetime(1961, 5, 5), launch_type="tir-suborbital",
    )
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
    for field in ("cospar_id", "norad_id"):
        proposal = evaluate_item(empty_session, _missing(empty_session, "space_object", field, obj.id))
        assert proposal["status"] == "non_applicable"
        assert "suborbital" in proposal["reason"]


def test_cited_launch_event_can_fill_a_missing_mission_date(empty_session):
    source = _source("A", slug="source-evenement")
    mission = Mission(slug="mission-evenement", name="Mission événement", status="terminee")
    empty_session.add_all([source, mission])
    empty_session.flush()
    event = Event(
        mission_id=mission.id, event_type="lancement", name="Lancement",
        actual_datetime_utc=datetime(1965, 3, 2), confirmation_status="confirme",
    )
    empty_session.add(event)
    empty_session.flush()
    empty_session.add(
        Citation(
            entity_type="event", entity_id=event.id, field_name="actual_datetime_utc",
            source_id=source.id, note="extrait: date de tir 1965-03-02", confidence="A",
        )
    )
    empty_session.commit()
    proposal = evaluate_item(
        empty_session, _missing(empty_session, "mission", "launch_actual_at", mission.id)
    )
    assert proposal["status"] == "proposee"
    assert str(proposal["proposed_value"]) == "1965-03-02"


def test_proposal_store_rejects_corrupted_journal(tmp_path):
    path = tmp_path / "journal.jsonl"
    path.write_text('{"proposal_id": "ok"}\n{corrompu\n', encoding="utf-8")
    with pytest.raises(JournalCorrompu) as info:
        ProposalStore(path)
    assert info.value.line == 2
    assert info.value.record["fichier"].endswith("journal.jsonl")


def test_checkpoint_rejects_corrupted_state(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text("{pas du json", encoding="utf-8")
    with pytest.raises(EtatCorrompu):
        load_checkpoint(path)
    save_checkpoint(path, {"next_index": "douze", "processed": 1, "run_id": "X"})
    with pytest.raises(EtatCorrompu):
        load_checkpoint(path)


# ---------------------------------------------------------------------------
# cycle
# ---------------------------------------------------------------------------
def _row(jcat: str, name: str, piece: str, ldate: str = "2024 Jan  2") -> list[str]:
    template = {
        "JCAT": jcat, "Piece": piece, "Name": name, "LDate": ldate,
        "TLast": "2024 Jan  3", "TOp": "2024 Jan  3", "TDate": "2024 Jan  3",
        "TF": "-", "Program": "TEST", "Plane": "-", "Att": "-", "Mvr": "-",
        "Class": "C", "Category": "TECH", "Result": "S", "Control": "-",
        "Discipline": "-", "UNState": "US", "UNReg": "-", "UNPeriod": "-",
        "UNPerigee": "-", "UNApogee": "-", "UNInc": "-", "DispEpoch": "2024 Jan  3",
        "DispPeri": "       0", "DispApo": "       0", "DispInc": "  0.00", "Comment": "-",
    }
    return [template[field] for field in EXPECTED_HEADER]


def _catalogue(rows: list[list[str]], header: str = "#JCAT") -> str:
    lines = ["\t".join([header, *EXPECTED_HEADER[1:]]), "# Updated 2026 Nov 27 0130:52"]
    lines.extend("\t".join(row) for row in rows)
    return "\n".join(lines) + "\n"


def _cycle_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        create table missions (id integer primary key, slug text, name text);
        create table space_objects (id integer primary key, slug text, name text, cospar_id text);
        create table launches (id integer primary key, slug text, name text, designator text);
        """
    )
    con.commit()
    con.close()


def _setup_cycle(tmp_path):
    db = tmp_path / "cycle.sqlite"
    _cycle_db(db)
    old_rows = [_row(f"S{i:05d}", f"Objet {i}", f"2024-{i:03d}A") for i in range(1, 11)]
    new_rows = old_rows + [_row("S00011", "Nouvel objet", "2024-011A")]
    return {
        "db": db,
        "old": _catalogue(old_rows),
        "new": _catalogue(new_rows),
        "out": tmp_path / "sorties",
        "state": tmp_path / "state.json",
        "ledger": tmp_path / "ledger.jsonl",
    }


def _run(ctx, **kwargs):
    return run_cycle(
        ctx["old"], ctx["new"], db_path=ctx["db"], out_dir=ctx["out"],
        state_path=ctx["state"], ledger_path=ctx["ledger"], **kwargs,
    )


def _outbox_files(ctx) -> list[Path]:
    outbox = ctx["out"] / "outbox"
    return sorted(outbox.glob("*.json")) if outbox.exists() else []


def test_cycle_blocks_corrupted_ledger_and_leaves_it_untouched(tmp_path):
    ctx = _setup_cycle(tmp_path)
    ctx["ledger"].write_text("ligne invalide\n", encoding="utf-8")
    result = _run(ctx)
    assert result["statut"] == "bloque_journal"
    assert result["propositions"] == []
    assert ctx["ledger"].read_text(encoding="utf-8") == "ligne invalide\n"
    assert not (ctx["out"] / "outbox").exists()


def test_cycle_blocks_corrupted_state(tmp_path):
    ctx = _setup_cycle(tmp_path)
    ctx["state"].write_text("{invalide", encoding="utf-8")
    result = _run(ctx)
    assert result["statut"] == "bloque_etat"
    assert result["propositions"] == []


def test_cycle_interrupted_during_alerts_resumes_without_duplicates(tmp_path):
    ctx = _setup_cycle(tmp_path)
    with pytest.raises(RuntimeError, match="alertes"):
        _run(ctx, fail_stage="pendant_alertes")
    assert len(_outbox_files(ctx)) == 1
    state = json.loads(ctx["state"].read_text(encoding="utf-8"))
    assert state["complete"] is False and state["phase"] == "alertes"
    result = _run(ctx)
    assert result["statut"] == "complet"
    assert len(_outbox_files(ctx)) == len(result["alertes_simulees"]) == 2
    lines = [line for line in ctx["ledger"].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == len(result["propositions"]) == 1
    assert result["verification"]["ok"] is True


def test_cycle_interrupted_before_report_resumes(tmp_path):
    ctx = _setup_cycle(tmp_path)
    with pytest.raises(RuntimeError, match="rapport"):
        _run(ctx, fail_stage="pendant_rapport")
    assert not list(ctx["out"].glob("CYCLE-*.json"))
    assert len(_outbox_files(ctx)) == 2
    result = _run(ctx)
    assert result["statut"] == "complet"
    assert len(list(ctx["out"].glob("CYCLE-*.json"))) == 1
    assert len(_outbox_files(ctx)) == 2


def test_cycle_interrupted_after_report_does_not_declare_complete(tmp_path):
    ctx = _setup_cycle(tmp_path)
    with pytest.raises(RuntimeError, match="rapport"):
        _run(ctx, fail_stage="apres_rapport")
    state = json.loads(ctx["state"].read_text(encoding="utf-8"))
    assert state["complete"] is False and state["phase"] == "rapport"
    assert len(list(ctx["out"].glob("CYCLE-*.json"))) == 1
    result = _run(ctx)
    assert result["statut"] == "complet"
    assert json.loads(ctx["state"].read_text(encoding="utf-8"))["complete"] is True


def test_cycle_interrupted_during_state_save_stays_incomplete(tmp_path):
    ctx = _setup_cycle(tmp_path)
    with pytest.raises(RuntimeError, match="sauvegarde"):
        _run(ctx, fail_stage="sauvegarde_etat")
    state = json.loads(ctx["state"].read_text(encoding="utf-8"))
    assert state["complete"] is False
    assert state["phase"] == "rapport"
    result = _run(ctx)
    assert result["statut"] == "complet"
    assert json.loads(ctx["state"].read_text(encoding="utf-8"))["verification"]["ok"] is True
    assert len(_outbox_files(ctx)) == 2


def test_complete_state_with_missing_report_is_incoherent(tmp_path):
    ctx = _setup_cycle(tmp_path)
    assert _run(ctx)["statut"] == "complet"
    report = next(ctx["out"].glob("CYCLE-*.json"))
    report.unlink()
    result = _run(ctx)
    assert result["statut"] == "incoherent"
    assert result["verification"]["ok"] is False
    assert not report.exists()


# ---------------------------------------------------------------------------
# acquisitions
# ---------------------------------------------------------------------------
class _Response:
    def __init__(self, status=200, content=b"", headers=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}


class _Fetch:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers=None, timeout=60.0):
        self.calls.append({"url": url, "headers": dict(headers or {})})
        return self.responses.pop(0)


def test_acquisition_plan_has_six_bounded_targets():
    plan = build_acquisition_plan()
    assert plan["execute"] is False
    assert plan["emissions_http"] == 0
    assert len(plan["six_acquisitions"]) == 6
    assert plan["totaux"]["emissions_max"] == 82
    assert {item["field_name"] for item in plan["six_acquisitions"]} == {
        "norad_id", "cospar_id", "launch_actual_at", "mass_kg", "official_name", "acronym",
    }


def test_acquisition_budget_stops_before_extra_emission(tmp_path):
    spec = {
        "id": "T-01",
        "urls": ["https://example.test/a", "https://example.test/b"],
        "emissions_max": 2,
        "source": {"title": "Test", "level": "B"},
    }
    fetch = _Fetch([_Response(200, b"a"), _Response(200, b"b")])
    with pytest.raises(BudgetDepasse):
        execute_acquisition(
            spec, fetch=fetch, out_dir=tmp_path / "out", state_path=tmp_path / "state.json",
            max_emissions=1,
        )
    assert len(fetch.calls) == 1
    assert (tmp_path / "out" / "acquisitions.jsonl").exists()


def test_acquisition_304_writes_no_snapshot(tmp_path):
    spec = {"id": "T-02", "urls": ["https://example.test/a"], "emissions_max": 1,
            "source": {"title": "Test", "level": "B"}}
    fetch = _Fetch([_Response(304, b"")])
    result = execute_acquisition(
        spec, fetch=fetch, out_dir=tmp_path / "out", state_path=tmp_path / "state.json"
    )
    assert result["emissions"] == 1
    assert result["non_modifies"] == 1
    assert result["documents_enregistres"] == []
    assert not (tmp_path / "out" / "acquisitions.jsonl").exists()


def test_acquisition_rejects_oversized_document(tmp_path):
    spec = {"id": "T-03", "urls": ["https://example.test/a"], "emissions_max": 1,
            "source": {"title": "Test", "level": "B"}}
    fetch = _Fetch([_Response(200, b"x" * 100)])
    result = execute_acquisition(
        spec, fetch=fetch, out_dir=tmp_path / "out", state_path=tmp_path / "state.json",
        max_bytes=10,
    )
    assert result["documents_enregistres"] == []
    assert result["echecs"] and "plafond" in result["echecs"][0]["motif"]
    assert not (tmp_path / "out" / "snapshots").exists()


def test_satcat_requires_exact_cospar_not_a_name(empty_session):
    anchored = SpaceObject(slug="ancre", name="Discoverer 5", cospar_id="1959-005A")
    namesake = SpaceObject(slug="homonyme", name="Discoverer 5")
    empty_session.add_all([anchored, namesake])
    empty_session.commit()
    rows = parse_satcat_csv(
        "NORAD_CAT_ID,OBJECT_TYPE,SATNAME,INTLDES,LAUNCH\n"
        "20,PAYLOAD,Discoverer 5,1959-005A,1959-08-13\n"
    )
    proposals = proposals_from_satcat(
        empty_session, rows, source_title="CelesTrak SATCAT", source_url="https://celestrak.org/pub/satcat.csv"
    )
    assert len(proposals) == 1
    assert proposals[0]["entity_id"] == anchored.id
    assert proposals[0]["field_name"] == "norad_id"
    assert proposals[0]["proposed_value"] == "20"
    assert proposals[0]["status"] == "proposee"
    assert proposals[0]["confidence"] == "B"


def test_reevaluation_reports_refusal_to_proposal_without_loss():
    previous = [
        {"entity_type": "space_object", "entity_id": 1, "field_name": "cospar_id",
         "status": "insuffisante", "reason": "aucune preuve locale"},
        {"entity_type": "space_object", "entity_id": 2, "field_name": "norad_id",
         "status": "insuffisante", "reason": "aucune preuve locale"},
        {"entity_type": "mission", "entity_id": 3, "field_name": "acronym",
         "status": "insuffisante", "reason": "aucune preuve locale"},
    ]
    current = [
        {"entity_type": "space_object", "entity_id": 1, "field_name": "cospar_id",
         "status": "proposee", "reason": "sources de niveau A", "proposed_value": "1959-005A"},
        {"entity_type": "space_object", "entity_id": 2, "field_name": "norad_id",
         "status": "non_applicable", "reason": "vol suborbital"},
        {"entity_type": "mission", "entity_id": 3, "field_name": "acronym",
         "status": "insuffisante", "reason": "aucune preuve locale"},
    ]
    report = reevaluate_decisions(previous, current)
    assert report["identifiants_perdus"] == []
    assert report["nombre_transitions"] == 2
    assert {item["apres"] for item in report["transitions"]} == {"proposee", "non_applicable"}
    assert all(item["type"] == "reevaluation" for item in report["transitions"])


def test_a_prior_refusal_becomes_a_proposal_when_a_second_c_source_arrives(empty_session):
    first = _source("C", slug="source-c1", url="https://nasa.gov/c1")
    second = _source("C", slug="source-c2", url="https://esa.int/c2")
    obj = _object(empty_session, name="Discoverer 6", intl="1959 Zeta 1")
    launch = Launch(
        slug="lancement-c2", name="Lancement", launch_datetime_utc=datetime(1959, 8, 19),
        launch_type="tir-orbital",
    )
    empty_session.add_all([first, second, launch])
    empty_session.flush()
    obj.launch_id = launch.id
    citation = Citation(
        entity_type="space_object", entity_id=obj.id, field_name="intl_designator",
        source_id=first.id, note="extrait: premiere source", confidence="C",
    )
    empty_session.add(citation)
    empty_session.commit()
    item = _missing(empty_session, "space_object", "cospar_id", obj.id)
    before = evaluate_item(empty_session, item)
    assert before["status"] == "insuffisante"
    empty_session.add(
        Citation(
            entity_type="space_object", entity_id=obj.id, field_name="intl_designator",
            source_id=second.id, note="extrait: seconde source independante", confidence="C",
        )
    )
    empty_session.commit()
    after = evaluate_item(empty_session, item)
    assert after["status"] == "proposee"
    assert after["proposed_value"] == "1959-006A"
    report = reevaluate_decisions([before], [after])
    assert report["nombre_transitions"] == 1
    assert report["transitions"][0]["avant"] == "insuffisante"
    assert report["transitions"][0]["apres"] == "proposee"
