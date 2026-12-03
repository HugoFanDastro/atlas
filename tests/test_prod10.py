"""PROD10 : parseur psatcat, garde-fou, etat scelle et comparateur local."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from atlas.audit.catalogue_compare import compare_catalogues, compare_files
from atlas.audit.execution_state import delai_pour_source, delais_pour_dossiers, marquer_scelle
from atlas.audit.psatcat import (
    EXPECTED_HEADER,
    PsatcatFormatError,
    cospar_validation,
    field_state,
    parse_gcat_date,
    parse_psatcat,
)
from atlas.collectors.document_guard import classify_document


def row(jcat: str, piece: str, name: str, ldate: str = "2024 Jan  2", **overrides: str) -> list[str]:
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
    values.update(overrides)
    return [values[field] for field in EXPECTED_HEADER]


def catalogue(*rows: list[str]) -> str:
    lines = ["#" + "\t".join(EXPECTED_HEADER), "# Updated 2026 Nov 27 0130:52"]
    lines.extend("\t".join(item) for item in rows)
    return "\n".join(lines) + "\n"


def test_psatcat_parse_comments_rows_and_digest():
    parsed = parse_psatcat(catalogue(row("S00001", "2024-001A", "Alpha"), row("S00002", "1958 ZET", "[SCORE]")))
    assert parsed.header == EXPECTED_HEADER
    assert len(parsed.rows) == 2
    assert parsed.rows[0].line_number == 3
    assert parsed.rows[0].jcat == "S00001"
    assert parsed.comments == ["# Updated 2026 Nov 27 0130:52"]
    assert len(parsed.sha256 or "") == 64


def test_psatcat_rejects_bad_width_and_duplicate_jcat():
    with pytest.raises(PsatcatFormatError, match="colonnes"):
        parse_psatcat(catalogue(row("S00001", "2024-001A", "Alpha")[:-1]))
    with pytest.raises(PsatcatFormatError, match="duplique"):
        parse_psatcat(catalogue(row("S00001", "2024-001A", "Alpha"), row("S00001", "2024-001B", "Beta")))


def test_psatcat_rejects_schema_change():
    text = catalogue(row("S00001", "2024-001A", "Alpha")).replace("#JCAT", "#JCAT_X", 1)
    with pytest.raises(PsatcatFormatError, match="schema"):
        parse_psatcat(text)


def test_dates_keep_precision_and_do_not_invent_utc():
    day = parse_gcat_date("1973 Aug 24")
    assert (day["iso"], day["precision"], day["state"]) == ("1973-08-24", "jour", "renseigne")
    month = parse_gcat_date("2001 Dec")
    assert (month["iso"], month["precision"]) == ("2001-12", "mois")
    minute = parse_gcat_date("2023 Dec 22 1733")
    assert (minute["iso"], minute["precision"], minute["state"]) == ("2023-12-22T17:33", "heure", "renseigne")
    uncertain = parse_gcat_date("1973 Sep  6 0745?")
    assert uncertain["iso"] == "1973-09-06T07:45"
    assert uncertain["state"] == "ambigu"
    assert uncertain["qualifier"] == "heure_incertaine"
    year_only = parse_gcat_date("2019?")
    assert (year_only["iso"], year_only["precision"], year_only["qualifier"]) == ("2019", "annee", "annee_incertaine")
    month_uncertain = parse_gcat_date("2024 Apr?")
    assert (month_uncertain["iso"], month_uncertain["precision"], month_uncertain["qualifier"]) == ("2024-04", "mois", "mois_incertain")
    quarter = parse_gcat_date("2021 Q2?")
    assert (quarter["iso"], quarter["precision"], quarter["qualifier"]) == ("2021-Q2", "trimestre", "trimestre_incertain")
    decade = parse_gcat_date("2010s?")
    assert (decade["iso"], decade["precision"], decade["qualifier"]) == ("2010s", "decennie", "decennie_incertaine")
    seconds = parse_gcat_date("2022 Nov 28 0507:13")
    assert (seconds["iso"], seconds["precision"], seconds["qualifier"]) == ("2022-11-28T05:07:13", "seconde", "seconde")
    spaced = parse_gcat_date("2024 Dec ?")
    assert (spaced["iso"], spaced["precision"], spaced["qualifier"]) == ("2024-12", "mois", "mois_incertain")
    assert parse_gcat_date("*")["state"] == "inconnu"
    assert parse_gcat_date("-")["state"] == "non_renseigne"
    assert parse_gcat_date("2024 Foo 99")["state"] == "format_invalide"


def test_sentinels_are_distinct_from_empty_values():
    assert field_state("-") == "non_renseigne"
    assert field_state("*") == "inconnu"
    assert field_state("?") == "ambigu"
    assert field_state("") == "vide"
    assert field_state("1973 Aug 24") == "renseigne"


def test_cospar_candidate_is_not_promoted_without_independent_evidence():
    valid = cospar_validation("1973-059A", "1973 Aug 24")
    assert valid["format_valide"] is True
    assert valid["annee_coherente"] is True
    assert valid["statut"] == "candidate_format_valide_non_confirmee"
    mismatch = cospar_validation("1973-059A", "1974 Jan  1")
    assert mismatch["annee_coherente"] is False
    assert mismatch["statut"] == "candidate_annee_incoherente"
    legacy = cospar_validation("1958 ZET", "1958 Dec 18")
    assert legacy["statut"] == "non_cospar"
    assert cospar_validation("1973-59A")["format_valide"] is False


def test_document_guard_never_turns_http_200_error_into_absence():
    error_page = (
        "<html><head><title>NASA - NSSDCA - Master Catalog - Errors and Messages</title></head>"
        "<body>An error has occurred. NSSDCA Master Catalog</body></html>"
    )
    result = classify_document(error_page, 200, expected="nssdca")
    assert result["statut"] == "erreur_source"
    assert result["absence_concluante"] is False
    assert result["extraction_autorisee"] is False
    assert classify_document("<html><body>Draper Lunar Lander</body></html>", 200)["statut"] == "valide"
    assert classify_document("", 200)["statut"] == "document_vide"
    assert classify_document("<html/>", 503)["statut"] == "echec_http"


def test_scelle_status_and_per_source_delays():
    base = {"statut": "en_cours", "execution_id": "EXEC-TEST"}
    not_sealed = marquer_scelle(base, sceau_verifie=False)
    assert not_sealed["statut"] == "en_cours"
    assert not_sealed["scelle_verifie"] is False
    sealed = marquer_scelle(base, sceau_verifie=True, maintenant=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert sealed["statut"] == "scelle"
    assert sealed["scelle_utc"] == "2026-11-27T00:00:00+00:00"
    assert base["statut"] == "en_cours"  # la copie ne modifie pas l'entree
    assert delai_pour_source("NSSDCA") == 45.0
    assert delai_pour_source("GCAT psatcat") == 300.0
    assert delai_pour_source("autre") == 60.0
    assert delais_pour_dossiers([{"id": "n", "source": "nssdca"}, {"id": "g", "source": "gcat"}]) == {
        "n": 45.0,
        "g": 300.0,
    }


def test_comparator_detects_add_remove_change_without_writes():
    old = catalogue(row("S00001", "2024-001A", "Alpha"), row("S00002", "2024-001B", "Beta"))
    new = catalogue(
        row("S00001", "2024-001A", "Alpha", TDate="2024 Jan  4"),
        row("S00003", "2024-002A", "Gamma"),
    )
    result = compare_catalogues(old, new)
    assert result["comptes"] == {"ajoutes": 1, "retires": 1, "modifies": 1, "inchanges": 0}
    assert [item["jcat"] for item in result["ajoutes"]] == ["S00003"]
    assert [item["jcat"] for item in result["retires"]] == ["S00002"]
    assert result["modifies"][0]["fields"]["TDate"]["new"] == "2024 Jan  4"
    assert result["champs_modifies"] == {"TDate": 1}
    assert result["aucune_ecriture"] is True


def test_comparator_identical_catalogues_and_file_fixture(tmp_path):
    text = catalogue(row("S00001", "2024-001A", "Alpha"))
    result = compare_catalogues(text, text)
    assert result["comptes"] == {"ajoutes": 0, "retires": 0, "modifies": 0, "inchanges": 1}
    old_path = tmp_path / "v1.tsv"
    new_path = tmp_path / "v2.tsv"
    old_path.write_text(text + "\n", encoding="utf-8", newline="\n")
    new_path.write_text(catalogue(row("S00001", "2024-001A", "Alpha", Name="Alpha 2")), encoding="utf-8", newline="\n")
    file_result = compare_files(old_path, new_path)
    assert file_result["comptes"]["modifies"] == 1
    assert file_result["modifies"][0]["fields"]["Name"]["new"] == "Alpha 2"
