"""PROD11 : autocompletion prudente, pilote 50 et cycle de bot local."""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest

from atlas.audit.psatcat import EXPECTED_HEADER
from atlas.autocomplete import (
    Evidence,
    ProposalStore,
    evaluate_field,
    evaluate_item,
    load_checkpoint,
    missing_fields,
    planned_acquisitions,
    run_queue,
    save_checkpoint,
)
from atlas.bot_cycle import budget_cycle_reel, run_cycle
from atlas.curation import analyze_pilot, build_review_batches
from atlas.models import Citation, Launch, Mission, Source


def ev(value, level="A", title="Source A", url="https://example.test/a", quote="citation", source_id=1):
    return Evidence(
        entity_type="mission",
        entity_id=1,
        field_name="official_name",
        value=value,
        source_title=title,
        source_url=url,
        source_level=level,
        quote=quote,
        source_id=source_id,
    )


def test_autocomplete_proposes_only_with_cited_sufficient_evidence():
    proposal = evaluate_field(
        entity_type="mission",
        entity_id=1,
        field_name="official_name",
        current_value=None,
        evidence=[ev("Mission Alpha")],
    )
    assert proposal["status"] == "proposee"
    assert proposal["proposed_value"] == "Mission Alpha"
    assert proposal["confidence"] == "A"
    assert proposal["requires_review"] is True
    assert proposal["evidence"][0]["quote"] == "citation"


def test_autocomplete_preserves_existing_value():
    result = evaluate_field(
        entity_type="mission",
        entity_id=1,
        field_name="official_name",
        current_value="Valeur existante",
        evidence=[ev("Autre valeur")],
    )
    assert result["status"] == "deja_presente"
    assert result["current_value"] == "Valeur existante"
    assert result["proposed_value"] is None


def test_autocomplete_refuses_conflicting_sources():
    result = evaluate_field(
        entity_type="mission",
        entity_id=1,
        field_name="official_name",
        current_value=None,
        evidence=[ev("Alpha"), ev("Beta", title="Source B", url="https://example.test/b")],
    )
    assert result["status"] == "conflit"
    assert result["proposed_value"] is None
    assert len(result["evidence"]) == 2


def test_autocomplete_refuses_non_applicable_and_ambiguous_identity():
    non_applicable = evaluate_field(
        entity_type="mission",
        entity_id=1,
        field_name="launch_actual_at",
        current_value=None,
        applicable=False,
    )
    assert non_applicable["status"] == "non_applicable"
    ambiguous = evaluate_field(
        entity_type="mission",
        entity_id=1,
        field_name="official_name",
        current_value=None,
        identity_ambiguous=True,
    )
    assert ambiguous["status"] == "identite_ambigue"


def test_autocomplete_requires_two_independent_c_sources():
    one = evaluate_field(
        entity_type="mission",
        entity_id=1,
        field_name="official_name",
        current_value=None,
        evidence=[ev("Alpha", level="C")],
    )
    assert one["status"] == "insuffisante"
    two = evaluate_field(
        entity_type="mission",
        entity_id=1,
        field_name="official_name",
        current_value=None,
        evidence=[
            ev("Alpha", level="C", url="https://nasa.gov/c1"),
            ev("Alpha", level="C", title="Source C2", url="https://esa.int/c2", source_id=2),
        ],
    )
    assert two["status"] == "proposee"
    assert two["confidence"] == "C"


def test_checkpoint_replace_retries_transient_windows_lock(tmp_path, monkeypatch):
    import atlas.autocomplete as module

    target = tmp_path / "checkpoint.json"
    original_replace = module.os.replace
    calls = []

    def flaky_replace(source, destination):
        calls.append(destination)
        if len(calls) < 3:
            raise PermissionError("verrou transitoire simule")
        return original_replace(source, destination)

    monkeypatch.setattr(module.os, "replace", flaky_replace)
    save_checkpoint(target, {"next_index": 1, "run_id": "TEST"})
    assert len(calls) == 3
    assert load_checkpoint(target)["next_index"] == 1


def test_autocomplete_queue_is_idempotent_and_resumable(tmp_path):
    items = [
        {"entity_type": "mission", "entity_id": i, "field_name": "official_name", "current_value": None}
        for i in range(1, 6)
    ]

    def evaluate(item):
        return evaluate_field(
            entity_type=item["entity_type"],
            entity_id=item["entity_id"],
            field_name=item["field_name"],
            current_value=item["current_value"],
            evidence=[ev(f"Nom {item['entity_id']}")],
        )

    store = ProposalStore(tmp_path / "proposals.jsonl")
    checkpoint = tmp_path / "checkpoint.json"
    with pytest.raises(RuntimeError, match="interruption"):
        run_queue(
            items,
            evaluate=evaluate,
            store=store,
            checkpoint_path=checkpoint,
            run_id="RUN-1",
            batch_size=2,
            fail_after=2,
        )
    assert load_checkpoint(checkpoint)["next_index"] == 2
    assert len(store.ids) == 2
    resumed = run_queue(
        items,
        evaluate=evaluate,
        store=store,
        checkpoint_path=checkpoint,
        run_id="RUN-1",
        batch_size=2,
    )
    assert resumed["complete"] is True
    assert len(store.ids) == 5
    # Une reexecution complete ne cree aucun doublon.
    run_queue(
        items,
        evaluate=evaluate,
        store=store,
        checkpoint_path=checkpoint,
        run_id="RUN-1",
        batch_size=2,
    )
    assert len(store.ids) == 5
    assert len(store.rows()) == 5


def test_local_evidence_derives_launch_date_from_cited_launch(empty_session):
    source = Source(
        slug="source-test",
        title="Source de test",
        url="https://example.test/source",
        level="A",
        source_type="html",
    )
    mission = Mission(slug="mission-test", name="Mission Test", status="en-developpement")
    empty_session.add_all([source, mission])
    empty_session.flush()
    launch = Launch(
        slug="lancement-test",
        name="Lancement test",
        mission_id=mission.id,
        launch_datetime_utc=datetime(2026, 1, 2, 3, 4),
    )
    empty_session.add(launch)
    empty_session.flush()
    empty_session.add(
        Citation(
            entity_type="launch",
            entity_id=launch.id,
            field_name="launch_datetime_utc",
            source_id=source.id,
            note="extrait: date de tir 2026-01-02",
            confidence="A",
        )
    )
    empty_session.commit()
    fields = [
        item
        for item in missing_fields(empty_session)
        if item["entity_type"] == "mission" and item["entity_id"] == mission.id
    ]
    assert any(item["field_name"] == "launch_actual_at" for item in fields)
    item = next(
        item for item in fields if item["field_name"] == "launch_actual_at"
    )
    proposal = evaluate_item(empty_session, item)
    assert proposal["status"] == "proposee"
    assert proposal["proposed_value"] == date(2026, 1, 2)
    assert proposal["evidence"][0]["source_level"] == "A"


def test_planned_acquisition_is_not_hidden_by_insufficient_evidence(empty_session):
    source = Source(
        slug="source-c",
        title="Source C unique",
        url="https://example.test/c",
        level="C",
        source_type="html",
    )
    mission = Mission(slug="mission-c", name="Mission C", status="en-developpement")
    empty_session.add_all([source, mission])
    empty_session.flush()
    launch = Launch(
        slug="lancement-c",
        name="Lancement C",
        mission_id=mission.id,
        launch_datetime_utc=datetime(2026, 2, 3),
    )
    empty_session.add(launch)
    empty_session.flush()
    empty_session.add(
        Citation(
            entity_type="launch",
            entity_id=launch.id,
            field_name="launch_datetime_utc",
            source_id=source.id,
            note="date C, non suffisante seule",
            confidence="C",
        )
    )
    empty_session.commit()
    items = [
        item for item in missing_fields(empty_session)
        if item["entity_type"] == "mission" and item["entity_id"] == mission.id
        and item["field_name"] == "launch_actual_at"
    ]
    planned = planned_acquisitions(empty_session, items)
    assert any(item["field_name"] == "launch_actual_at" for item in planned)


def _pilot_row(**overrides):
    values = {
        "rang": "1",
        "jcat": "S00001",
        "piece": "1963-021A",
        "nom": "Mission Test",
        "date_brute": "1963 Jun 15 ",
        "date_iso": "1963-06-15",
        "precision_date": "jour",
        "categorie_gcat": "SCI",
        "programme_gcat": "TEST",
        "groupe_lancement": "1963-021",
        "taille_groupe": "1",
        "entite_catalogue": "objet_spatial",
        "mission_candidate": "probable",
        "composant_probable": "False",
        "cospar_statut": "candidate_format_valide_non_confirmee",
        "cospar_annee_coherente": "True",
        "champs_disponibles": "JCAT, Piece, Name, LDate",
        "champs_absents": "mass, NORAD, status, operator",
        "revue_requise": "identite mission/objet",
        "motif_selection": "fixture",
    }
    values.update(overrides)
    return values


def _minimal_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        create table missions (id integer primary key, slug text, name text,
            official_name text, acronym text, launch_actual_at text);
        create table space_objects (id integer primary key, slug text, name text,
            cospar_id text, norad_id text, launch_date text, mission_id int, launch_id int);
        create table launches (id integer primary key, slug text, name text,
            designator text, external_id text, launch_datetime_utc text, mission_id int);
        """
    )
    con.commit()
    con.close()


def test_pilot_groups_simple_cases_and_keeps_exceptions_individual(tmp_path):
    db_path = tmp_path / "db.sqlite"
    _minimal_db(db_path)
    pilot = tmp_path / "pilot.csv"
    rows = [
        _pilot_row(),
        _pilot_row(rang="2", jcat="S00002", nom="[Objet ambigu]", piece="1963-021B", taille_groupe="2"),
        _pilot_row(rang="3", jcat="S00003", nom="Mission à arbitrer", piece="1963-022A", mission_candidate="a_arbitrer"),
    ]
    with pilot.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    result = analyze_pilot(pilot_path=pilot, db_path=db_path, root=tmp_path)
    assert len(result["propositions"]) == 3
    assert result["lots_simples"]["dossiers"] == 1
    assert result["exceptions"]["nombre"] == 2
    assert result["mesures"]["revue_humaine_effectuee"] is False
    assert result["mesures"]["revue_humaine_s"] is None
    assert all(item["aucune_integration"] for item in result["propositions"])
    assert result["propositions"][0]["validation"]["mode"] == "lot_simple"
    assert result["propositions"][0]["cospar"]["statut"] == "candidate_format_valide_non_confirmee"
    assert "preuve d'identite" in result["propositions"][0]["cospar"]["regle"]
    assert "cospar_id" not in result["propositions"][0]["entites"]["objet_spatial"]
    assert "groupe_multi_objets" in result["propositions"][1]["validation"]["raisons"]
    assert "nom_entre_crochets" in result["propositions"][1]["validation"]["raisons"]
    assert "mission_a_arbitrer" in result["propositions"][2]["validation"]["raisons"]
    review = build_review_batches(result)
    assert len(review["lots"]) == 1
    assert review["lots"][0]["statut"] == "a_revoir"
    assert review["lots"][0]["revue_humaine_effectuee"] is False
    assert all(review["lots"][0]["controles"].values())


def test_pilot_name_date_match_is_detected(tmp_path):
    db_path = tmp_path / "db.sqlite"
    _minimal_db(db_path)
    con = sqlite3.connect(db_path)
    con.execute(
        "insert into space_objects (id, slug, name, cospar_id, norad_id, launch_date) values (1, 'objet-test', 'Mission Test', '1963-021A', null, '1963-06-15')"
    )
    con.commit()
    con.close()
    pilot = tmp_path / "pilot.csv"
    with pilot.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(_pilot_row()))
        writer.writeheader()
        writer.writerow(_pilot_row())
    result = analyze_pilot(pilot_path=pilot, db_path=db_path, root=tmp_path)
    match = result["propositions"][0]["recouvrement"]["bdd"]
    assert match["statut"] == "partiel"
    assert match["objet_nom_date_exact"][0]["id"] == 1
    assert result["propositions"][0]["validation"]["mode"] == "individuel"
    assert "recouvrement_bdd" in result["propositions"][0]["validation"]["raisons"]


def _row(jcat: str, name: str, piece: str, ldate: str = "2024 Jan  2") -> list[str]:
    values = {
        "JCAT": jcat,
        "Piece": piece,
        "Name": name,
        "LDate": ldate,
        "TLast": "2024 Jan  3",
        "TOp": "2024 Jan  3",
        "TDate": "2024 Jan  3",
        "TF": "-",
        "Program": "TEST",
        "Plane": "-",
        "Att": "-",
        "Mvr": "-",
        "Class": "C",
        "Category": "TECH",
        "Result": "S",
        "Control": "-",
        "Discipline": "-",
        "UNState": "US",
        "UNReg": "-",
        "UNPeriod": "-",
        "UNPerigee": "-",
        "UNApogee": "-",
        "UNInc": "-",
        "DispEpoch": "2024 Jan  3",
        "DispPeri": "       0",
        "DispApo": "       0",
        "DispInc": "  0.00",
        "Comment": "-",
    }
    return [values[field] for field in EXPECTED_HEADER]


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


def test_bot_cycle_detects_changes_without_cancelling_missions(tmp_path):
    db_path = tmp_path / "cycle.sqlite"
    _cycle_db(db_path)
    old_rows = [_row(f"S{i:05d}", f"Objet {i}", f"2024-{i:03d}A") for i in range(1, 31)]
    new_rows = old_rows[:20] + [
        _row("S00031", "Nouvel objet", "2024-031A"),
        _row("S00032", "Deuxieme objet", "2024-032A"),
    ]
    new_rows[0] = _row("S00001", "Objet 1", "2024-001A", "2024 Jan  4")
    old = _catalogue(old_rows)
    new = _catalogue(new_rows)
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    result = run_cycle(
        old,
        new,
        db_path=db_path,
        out_dir=tmp_path / "sorties",
        state_path=tmp_path / "state.json",
        ledger_path=tmp_path / "ledger.jsonl",
    )
    assert result["statut"] == "complet"
    assert result["comptes"]["ajoutes"] == 2
    assert result["comptes"]["modifies"] == 1
    assert result["comptes"]["retires"] == 10
    assert result["disparition_massive_anormale"] is True
    removed = [p for p in result["propositions"] if p["type"] == "disparition_documentaire"]
    assert len(removed) == 10
    assert all(p["action"] == "aucune_annulation_automatique" for p in removed)
    assert all("annulee" not in json.dumps(p).casefold() for p in removed)
    assert result["aucune_ecriture_bdd"] is True
    assert result["aucune_emission_http"] is True
    assert result["alertes_simulees"]
    after = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert after == before
    assert all(Path(path.split("ecrit dans ", 1)[-1]).exists() for path in result["alertes_simulees"])


def test_bot_cycle_blocks_truncation_and_schema_change(tmp_path):
    db_path = tmp_path / "cycle.sqlite"
    _cycle_db(db_path)
    old_rows = [_row(f"S{i:05d}", f"Objet {i}", f"2024-{i:03d}A") for i in range(1, 31)]
    old = _catalogue(old_rows)
    short = _catalogue(old_rows[:5])
    truncated = run_cycle(
        old,
        short,
        db_path=db_path,
        out_dir=tmp_path / "t",
        state_path=tmp_path / "t.json",
        ledger_path=tmp_path / "t.jsonl",
    )
    assert truncated["statut"] == "bloque_troncature"
    assert truncated["propositions"] == []
    bad_schema = _catalogue(old_rows, header="#JCAT_X")
    blocked = run_cycle(
        old,
        bad_schema,
        db_path=db_path,
        out_dir=tmp_path / "s",
        state_path=tmp_path / "s.json",
        ledger_path=tmp_path / "s.jsonl",
    )
    assert blocked["statut"] == "bloque_schema"
    assert blocked["propositions"] == []


def test_bot_cycle_is_idempotent_and_resumable(tmp_path):
    db_path = tmp_path / "cycle.sqlite"
    _cycle_db(db_path)
    old_rows = [_row(f"S{i:05d}", f"Objet {i}", f"2024-{i:03d}A") for i in range(1, 11)]
    new_rows = old_rows + [_row("S00011", "Nouvel objet", "2024-011A")]
    old = _catalogue(old_rows)
    new = _catalogue(new_rows)
    ledger = tmp_path / "ledger.jsonl"
    state = tmp_path / "state.json"
    with pytest.raises(RuntimeError, match="interruption"):
        run_cycle(
            old,
            new,
            db_path=db_path,
            out_dir=tmp_path / "partiel",
            state_path=state,
            ledger_path=ledger,
            fail_after=1,
        )
    resumed = run_cycle(
        old,
        new,
        db_path=db_path,
        out_dir=tmp_path / "complet",
        state_path=state,
        ledger_path=ledger,
    )
    assert resumed["statut"] == "complet"
    lines = [line for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == len(resumed["propositions"])
    again = run_cycle(
        old,
        new,
        db_path=db_path,
        out_dir=tmp_path / "again",
        state_path=state,
        ledger_path=ledger,
    )
    assert again["statut"] == "deja_traite"


def test_real_cycle_budget_is_prepared_but_not_executed():
    budget = budget_cycle_reel()
    assert budget["execute"] is False
    assert budget["emissions_http"] == 0
    assert budget["budget_propose"]["total_max"] == 3
