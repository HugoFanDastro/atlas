"""Classeur Excel : 16 feuilles de donnees + 4 vues calendrier + 1 feuille technique.

Excel est une vue de consultation : la base relationnelle reste la source de
verite. Chaque export reecrit le classeur depuis SQLite, donc toute date
modifiee en base est repercutee dans le calendrier et le Gantt.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.config import REPORTS_DIR, REMINDER_OFFSETS, SOURCE_LEVELS, get_settings
from atlas.models import (
    Alert,
    Country,
    Destination,
    Event,
    ExternalLink,
    Launch,
    Mission,
    MissionLaunchDateHistory,
    MissionObjective,
    Organisation,
    Programme,
    SpaceObject,
)
from atlas.dates import format_date
from atlas.repository import (
    agency_rows,
    alert_rows,
    anomaly_rows,
    candidate_rows,
    change_rows,
    dashboard_metrics,
    event_rows,
    instrument_rows,
    mission_rows,
    object_rows,
    reference_rows,
    run_rows,
    source_rows,
)
from atlas.audit.coverage import build_report
from atlas.exports import calendar as calendar_views

HEADER_FILL = PatternFill("solid", fgColor="13294B")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)
TITLE_FONT = Font(bold=True, size=14, color="13294B")
NOTE_FONT = Font(italic=True, size=9, color="5A6B85")
STATUS_FILLS = {
    "green": PatternFill("solid", fgColor="D5F5E3"),
    "amber": PatternFill("solid", fgColor="FCF3CF"),
    "red": PatternFill("solid", fgColor="FADBD8"),
}


def _write_table(
    ws: Worksheet,
    headers: list[str],
    rows: list[list],
    widths: list[int] | None = None,
    url_columns: tuple[int, ...] = (),
    status_column: int | None = None,
    start_row: int = 1,
) -> None:
    for col, header in enumerate(headers, start=1):
        cell = ws.cell(row=start_row, column=col, value=header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[start_row].height = 26
    for r, row in enumerate(rows, start=start_row + 1):
        for c, value in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c, value=value)
            cell.alignment = Alignment(vertical="top", wrap_text=False)
            if c in url_columns and isinstance(value, str) and value.startswith("http"):
                cell.hyperlink = value
                cell.font = Font(color="1F4E79", underline="single", size=9)
        if status_column and status_column <= len(row):
            text = str(row[status_column - 1] or "").lower()
            if any(token in text for token in ("echec", "annul", "abandon", "detruit", "injoignable")):
                ws.cell(row=r, column=status_column).fill = STATUS_FILLS["red"]
            elif any(token in text for token in ("succes", "actif", "en-cours", "terminee", "prolongee")):
                ws.cell(row=r, column=status_column).fill = STATUS_FILLS["green"]
            elif any(token in text for token in ("attente", "prevue", "partiel", "proposee", "annoncee")):
                ws.cell(row=r, column=status_column).fill = STATUS_FILLS["amber"]
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    ws.auto_filter.ref = (
        f"A{start_row}:{get_column_letter(len(headers))}{start_row + len(rows)}"
    )
    for idx, width in enumerate(widths or [], start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width


def _write_note(ws: Worksheet, row: int, text: str) -> None:
    ws.cell(row=row, column=1, value=text).font = NOTE_FONT


def _sheet_dashboard(ws: Worksheet, session: Session, metrics: dict) -> None:
    ws["A1"] = "Atlas Spatial Mondial — tableau de bord"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = f"Export du {datetime.now():%Y-%m-%d %H:%M} — base relationnelle = source de verite"
    _write_note(ws, 2, ws["A2"].value)
    rows = [
        ["Missions au catalogue", metrics["missions_total"]],
        ["Missions actives", metrics["missions_actives"]],
        ["Missions futures / annoncees", metrics["missions_futures"]],
        ["Missions terminees", metrics["missions_terminees"]],
        ["Missions annulees ou abandonnees", metrics["missions_annulees"]],
        ["Missions en echec", metrics["missions_echecs"]],
        ["Missions sans date de lancement", metrics["missions_sans_date"]],
        ["Objets spatiaux", metrics["objects_total"]],
        ["Enregistrements de tentatives (tirs + essais)", metrics["launches_total"]],
        ["Tirs orbitaux (toutes periodes)", metrics["orbital_launches"]],
        ["Tirs orbitaux 1957-1964", metrics["orbital_launches_1957_1964"]],
        ["Tirs suborbitaux (toutes periodes)", metrics["suborbital_launches"]],
        ["Tirs suborbitaux 1957-1964", metrics["suborbital_launches_1957_1964"]],
        ["Essais au sol (non comptes comme tirs)", metrics["ground_tests"]],
        ["Essais au sol 1957-1964", metrics["ground_tests_1957_1964"]],
        ["Evenements (toutes periodes)", metrics["events_total"]],
        ["Evenements 1957-1964", metrics["events_1957_1964"]],
        ["Evenements sans date (hors calendrier)", metrics["events_sans_date"]],
        ["Sources au registre", metrics["sources_total"]],
        ["Sources controlees", metrics["sources_checked"]],
        ["Sources en erreur", metrics["sources_broken"]],
        ["Citations (tracabilite)", metrics["citations_total"]],
        ["Anomalies ouvertes", metrics["open_anomalies"]],
        ["Candidats en attente de validation", metrics["pending_candidates"]],
        ["Rappels planifies", metrics["pending_alerts"]],
    ]
    _write_table(ws, ["Indicateur", "Valeur"], rows, [46, 16])
    report = build_report(session)
    row = len(rows) + 5
    ws.cell(row=row, column=1, value="Couverture par decennie (methode en feuille Audit historique)").font = Font(bold=True)
    _write_table(
        ws,
        ["Decennie", "Missions"],
        [[k, v] for k, v in report["par_decennie"].items()],
        [46, 16],
        start_row=row + 1,
    )


def _sheet_missions(ws: Worksheet, session: Session) -> None:
    rows = mission_rows(session)
    headers = [
        "ID", "Slug", "Nom", "Nom officiel", "Acronyme", "Programme", "Agence", "Sigle",
        "Pays", "Categorie", "Sous-categorie", "Type", "Destination", "Statut", "Issue",
        "Phase", "Lancement", "Lancement prevu", "Fin", "Precision lancement",
        "Precision lancement prevu", "Precision fin", "Lancement affiche",
        "Lancement prevu affiche", "Fin affichee", "Sans date", "Motif absence objet",
        "Note absence objet", "Confiance", "Derniere verification", "Objectif principal", "Objectif secondaire",
        "Questions scientifiques", "Operations", "Resultats attendus", "Resultats obtenus", "Lacunes",
        "Description",
    ]
    data = [[r[h] for h in [
        "id", "slug", "nom", "nom_officiel", "acronyme", "programme", "agence", "agence_sigle",
        "pays", "categorie", "sous_categorie", "type", "destination", "statut", "issue",
        "phase", "lancement", "lancement_prevu", "fin", "precision_lancement",
        "precision_lancement_prevu", "precision_fin", "lancement_affiche",
        "lancement_prevu_affiche", "fin_affichee", "sans_date", "motif_absence_objet",
        "note_absence_objet", "confiance", "derniere_verification", "objectifs", "objectif_secondaire",
        "questions", "operations", "resultats_attendus", "resultats", "lacunes", "description",
    ]] for r in rows]
    _write_table(ws, headers, data, [6, 22, 26, 26, 16, 20, 26, 10, 14, 20, 22, 18, 22, 14, 14, 18, 12, 14, 12, 16, 18, 14, 14, 16, 14, 9, 26, 60, 8, 18, 60, 60, 60, 70, 80], status_column=14)


def _sheet_objectives(ws: Worksheet, session: Session) -> None:
    rows = []
    for objective, mission_name, source_title in session.execute(
        select(MissionObjective, Mission.name, Organisation.name)
        .join(Mission, MissionObjective.mission_id == Mission.id)
        .outerjoin(Organisation, Mission.lead_organisation_id == Organisation.id)
        .order_by(Mission.name, MissionObjective.stage, MissionObjective.objective_type)
    ):
        rows.append([
            objective.id, mission_name, objective.objective_type, objective.stage,
            objective.description, objective.source.title if objective.source else None,
            objective.confidence,
        ])
    _write_table(
        ws,
        ["ID", "Mission", "Type", "Etape", "Objectif", "Source", "Confiance"],
        rows, [6, 30, 16, 14, 100, 48, 10],
    )
    _write_note(ws, len(rows) + 4, "Etape initial / revise / atteint : une intention n'est jamais presentee comme un resultat.")


def _sheet_instruments(ws: Worksheet, session: Session) -> None:
    rows = instrument_rows(session)
    keys = ["id", "slug", "nom", "acronyme", "type", "classe_label", "parent", "statut", "missions", "plateformes",
            "developpeurs", "principe", "mesure", "objectif", "source", "source_url"]
    _write_table(
        ws,
        ["ID", "Slug", "Instrument", "Acronyme", "Type", "Classe de charge utile", "Parent", "Statut", "Mission(s)", "Plateforme(s)",
         "Developpeur(s)", "Principe", "Parametre mesure", "Objectif scientifique", "Source", "URL source"],
        [[r[k] for k in keys] for r in rows],
        [6, 24, 44, 14, 20, 26, 28, 12, 28, 30, 30, 60, 50, 60, 46, 50],
        url_columns=(16,), status_column=8,
    )
    _write_note(ws, len(rows) + 4, "Un instrument n'est cree que si une source documente sa presence ou son statut. Les instruments annules ou retires restent inventories.")


def _sheet_links(ws: Worksheet, session: Session) -> None:
    rows = []
    for link in session.scalars(select(ExternalLink).order_by(ExternalLink.entity_type, ExternalLink.entity_id, ExternalLink.title)):
        rows.append([
            link.id, link.entity_type, link.entity_id, link.title, link.link_type, link.url,
            link.publisher, "oui" if link.is_official else "non",
            link.verified_at.isoformat(sep=" ") if link.verified_at else None,
            link.http_status, link.verification_result, link.relevance, link.final_url,
            link.content_type, "oui" if link.is_pdf else "non",
        ])
    _write_table(
        ws,
        ["ID", "Type entite", "ID entite", "Titre", "Type de lien", "URL", "Editeur", "Officiel", "Verifie le", "HTTP",
         "Resultat", "Pertinence", "URL finale", "Type de contenu", "PDF"],
        rows, [6, 18, 10, 52, 20, 70, 34, 10, 20, 8, 24, 22, 70, 30, 8],
        url_columns=(6, 13),
    )
    _write_note(ws, len(rows) + 4, "Les liens officiels et secondaires sont separes par la colonne Officiel ; une page non encore verifiee garde une date vide.")


def _sheet_programmes(ws: Worksheet, session: Session) -> None:
    counts = {}
    for mission in session.scalars(select(Mission)):
        if mission.programme_id:
            counts[mission.programme_id] = counts.get(mission.programme_id, 0) + 1
    rows = []
    for programme in session.scalars(select(Programme).order_by(Programme.name)):
        org = session.get(Organisation, programme.organisation_id) if programme.organisation_id else None
        rows.append([programme.id, programme.slug, programme.name, programme.category, org.name if org else None, programme.status, counts.get(programme.id, 0)])
    _write_table(ws, ["ID", "Slug", "Programme", "Categorie", "Organisation", "Statut", "Missions"], rows, [6, 24, 30, 22, 30, 14, 10])


def _sheet_objects(ws: Worksheet, session: Session) -> None:
    rows = object_rows(session)
    headers = ["ID", "Slug", "Nom", "Type", "COSPAR", "NORAD", "Operateur", "Lancement", "Mission", "Masse (kg)", "Orbite", "Statut", "Lance le", "Desintegration", "Confiance"]
    keys = ["id", "slug", "nom", "type", "cospar", "norad", "operateur", "lancement", "mission", "masse_kg", "orbite", "statut", "lance_le", "desintegration", "confiance"]
    _write_table(ws, headers, [[r[k] for k in keys] for r in rows], [6, 26, 30, 16, 14, 10, 12, 30, 24, 11, 34, 34, 12, 14, 8], status_column=12)


def _sheet_launches(ws: Worksheet, session: Session) -> None:
    rows = []
    for launch in session.scalars(select(Launch).order_by(Launch.launch_datetime_utc)):
        mission = session.get(Mission, launch.mission_id) if launch.mission_id else None
        provider = session.get(Organisation, launch.provider_organisation_id) if launch.provider_organisation_id else None
        rows.append([
            launch.id, launch.slug, launch.designator, launch.name,
            launch.launch_datetime_utc.isoformat(sep=" ") if launch.launch_datetime_utc else None,
            launch.date_precision, launch.date_qualifier, launch.launch_type, launch.status, launch.outcome,
            launch.vehicle, launch.vehicle_family, launch.site, launch.pad,
            provider.name if provider else None, mission.name if mission else None, launch.confidence,
        ])
    _write_table(
        ws,
        ["ID", "Slug", "Designation", "Nom", "Date UTC", "Precision", "Qualification", "Type", "Statut", "Issue", "Lanceur", "Famille", "Site", "Pas de tir", "Operateur", "Mission", "Confiance"],
        rows,
        [6, 30, 12, 34, 20, 10, 20, 18, 12, 12, 28, 12, 30, 22, 22, 24, 8],
        status_column=9,
    )
    _write_note(
        ws, len(rows) + 4,
        "Type : tir-orbital ou essai-au-sol. Un essai au sol n'est jamais compte dans les tirs orbitaux.",
    )


def _sheet_events(ws: Worksheet, session: Session) -> None:
    rows = event_rows(session)
    keys = ["id", "mission", "type", "evenement", "date", "date_affichee", "precision", "fuseau", "qualification", "confirmation", "importance", "source", "niveau_source", "lien"]
    _write_table(
        ws,
        ["ID", "Mission", "Type", "Evenement", "Date", "Date affichee", "Precision", "Fuseau", "Qualification", "Confirmation", "Importance", "Source", "Niveau", "Lien"],
        [[r[k] for k in keys] for r in rows],
        [6, 26, 22, 46, 20, 20, 10, 10, 22, 14, 10, 46, 8, 50],
        url_columns=(14,),
        status_column=10,
    )


def _sheet_calendar(ws: Worksheet, session: Session) -> None:
    rows = []
    for event in session.scalars(
        select(Event).where(Event.planned_date_current.is_not(None)).order_by(Event.planned_date_current)
    ):
        mission = session.get(Mission, event.mission_id) if event.mission_id else None
        rows.append([
            event.planned_date_current.isoformat(), event.name, mission.name if mission else None,
            event.event_type, event.date_qualifier, event.confirmation_status,
            event.actual_datetime_utc.isoformat(sep=" ") if event.actual_datetime_utc else None,
        ])
    _write_table(
        ws,
        ["Date prevue", "Evenement", "Mission", "Type", "Qualification", "Confirmation", "Date reelle"],
        rows, [14, 46, 26, 22, 22, 14, 20], status_column=6,
    )
    _write_note(ws, len(rows) + 4, "Distinction visuelle : vert = confirme, orange = previsionnel, rouge = annule. La qualification prime sur la couleur.")


def _sheet_sources(ws: Worksheet, session: Session) -> None:
    rows = source_rows(session)
    keys = ["id", "slug", "titre", "organisme", "url", "type", "niveau", "couverture", "acces", "frequence", "fiabilite", "limites", "derniere_verification", "http", "etat"]
    _write_table(
        ws,
        ["ID", "Slug", "Titre", "Organisme", "URL", "Type", "Niveau", "Couverture", "Acces", "Frequence", "Fiabilite", "Limites", "Derniere verification", "HTTP", "Etat"],
        [[r[k] for k in keys] for r in rows],
        [6, 30, 44, 32, 50, 10, 8, 30, 30, 20, 50, 50, 20, 8, 40],
        url_columns=(5,),
    )


def _sheet_organisations(ws: Worksheet, session: Session) -> None:
    rows = agency_rows(session)
    _write_table(
        ws,
        ["ID", "Slug", "Nom", "Sigle", "Type", "Pays", "Site", "Description", "Missions", "Programmes"],
        [[r["id"], r["slug"], r["nom"], r["sigle"], r["type"], r["pays"], r["site"], r["description"], r["missions"], r["programmes"]] for r in rows],
        [6, 22, 48, 12, 24, 16, 40, 80, 10, 10], url_columns=(7,),
    )
    _write_note(ws, len(rows) + 4, "Catalogue des agences, laboratoires, instituts et entreprises ; les relations mission/organisation sont dans les feuilles Missions et Instruments.")


def _sheet_countries(ws: Worksheet, session: Session) -> None:
    counts = {}
    for mission in session.scalars(select(Mission)):
        org = session.get(Organisation, mission.lead_organisation_id) if mission.lead_organisation_id else None
        if org and org.country_id:
            counts[org.country_id] = counts.get(org.country_id, 0) + 1
    rows = [
        [c.id, c.iso2, c.name_fr, c.is_current, counts.get(c.id, 0)]
        for c in session.scalars(select(Country).order_by(Country.name_fr))
    ]
    _write_table(ws, ["ID", "ISO2", "Pays", "Actuel", "Missions (agence principale)"], rows, [6, 8, 40, 8, 24])


def _sheet_destinations(ws: Worksheet, session: Session) -> None:
    counts = {}
    for mission in session.scalars(select(Mission)):
        if mission.destination_id:
            counts[mission.destination_id] = counts.get(mission.destination_id, 0) + 1
    rows = [
        [d.id, d.slug, d.name, d.body_type, counts.get(d.id, 0)]
        for d in session.scalars(select(Destination).order_by(Destination.name))
    ]
    _write_table(ws, ["ID", "Slug", "Destination", "Type", "Missions"], rows, [6, 24, 40, 16, 10])


def _sheet_history(ws: Worksheet, session: Session) -> None:
    rows = change_rows(session)
    keys = ["id", "entite", "champ", "ancienne_valeur", "nouvelle_valeur", "type", "detecte_le", "source", "confiance", "revue", "note"]
    _write_table(
        ws,
        ["ID", "Entite", "Champ", "Ancienne valeur", "Nouvelle valeur", "Type", "Detecte le", "Source", "Confiance", "Revue", "Note"],
        [[r[k] for k in keys] for r in rows],
        [6, 18, 26, 24, 24, 16, 20, 34, 10, 14, 60],
    )
    _write_note(ws, len(rows) + 4, "Aucune ancienne valeur n'est ecrasee : ce journal est append-only.")


def _sheet_date_history(ws: Worksheet, session: Session) -> None:
    rows = []
    for row in session.scalars(
        select(MissionLaunchDateHistory).order_by(
            MissionLaunchDateHistory.mission_id,
            MissionLaunchDateHistory.recorded_at,
            MissionLaunchDateHistory.id,
        )
    ):
        mission = session.get(Mission, row.mission_id)
        rows.append([
            row.id, mission.name if mission else None, row.date_kind,
            format_date(row.planned_date, row.date_precision), row.date_precision,
            row.status, row.date_qualifier,
            row.published_at.isoformat() if row.published_at else None,
            row.source.title if row.source else None,
            row.reason, row.confidence,
            row.recorded_at.isoformat(sep=" ") if row.recorded_at else None,
            row.superseded_at.isoformat(sep=" ") if row.superseded_at else None,
        ])
    _write_table(
        ws,
        ["ID", "Mission", "Type de date", "Date annoncee", "Precision", "Statut",
         "Qualification", "Publie le", "Source", "Raison", "Confiance",
         "Enregistre le", "Remplace le"],
        rows, [6, 30, 18, 16, 10, 16, 18, 14, 46, 70, 10, 20, 20],
    )
    _write_note(
        ws, len(rows) + 4,
        "Historique append-only : chaque report reste visible ; une date reelle est distincte d'une prevision.",
    )


def _sheet_anomalies(ws: Worksheet, session: Session) -> None:
    rows = anomaly_rows(session)
    keys = [
        "id", "type", "priorite", "titre", "detail", "entite", "entite_liee", "statut",
        "statut_reexamen", "methode_reexamen", "revu_le", "revu_par", "justification",
        "detectee_le", "derniere_analyse",
    ]
    _write_table(
        ws,
        ["ID", "Type", "Priorite", "Titre", "Detail", "Entite", "Entite liee", "Statut technique",
         "Statut de reexamen", "Methode", "Revu le", "Revu par", "Justification individuelle",
         "Detectee le", "Derniere analyse"],
        [[r[k] for k in keys] for r in rows],
        [6, 26, 10, 54, 50, 16, 16, 12, 26, 22, 20, 16, 80, 20, 20],
        status_column=8,
    )
    _write_note(
        ws, len(rows) + 4,
        "« neutralise_par_regle » signifie non verifie individuellement ; « distinct_confirme » "
        "et « doublon_confirme » resultent d'un reexamen sur pieces.",
    )


def _sheet_audit(ws: Worksheet, session: Session) -> None:
    from atlas.audit.integrity import run_checks

    report = build_report(session)
    checks = run_checks(session)
    ws["A1"] = "Audit historique et couverture"
    ws["A1"].font = TITLE_FONT
    _write_table(ws, ["Decennie", "Missions"], [[k, v] for k, v in report["par_decennie"].items()], [24, 12], start_row=3)
    row = len(report["par_decennie"]) + 6
    ws.cell(row=row, column=1, value="Controles automatiques").font = Font(bold=True)
    _write_table(
        ws,
        ["Controle", "Gravite", "Non conforme", "Methode"],
        [[c.title, c.severity, c.count, c.method] for c in checks],
        [48, 14, 12, 100],
        start_row=row + 1,
    )
    row = row + len(checks) + 4
    ws.cell(row=row, column=1, value="Methode de couverture").font = Font(bold=True)
    ws.cell(row=row + 1, column=1, value=report["methode"]).alignment = Alignment(wrap_text=True)
    ws.merge_cells(start_row=row + 1, start_column=1, end_row=row + 4, end_column=4)


def _sheet_monitoring(ws: Worksheet, session: Session) -> None:
    rows = run_rows(session)
    keys = ["id", "collecteur", "cible", "debut", "fin", "statut", "http", "elements", "changements", "erreur", "note"]
    _write_table(
        ws,
        ["ID", "Collecteur", "Cible", "Debut", "Fin", "Statut", "HTTP", "Elements", "Changements", "Erreur", "Note"],
        [[r[k] for k in keys] for r in rows],
        [6, 30, 50, 20, 20, 18, 8, 10, 12, 40, 50],
        status_column=6,
    )
    row = len(rows) + 4
    ws.cell(row=row, column=1, value="Candidats en file de validation").font = Font(bold=True)
    candidates = candidate_rows(session)
    _write_table(
        ws,
        ["ID", "Type", "Nom", "Source", "Reference", "Detecte le", "Statut", "Note"],
        [[c["id"], c["type"], c["nom"], c["source"], c["reference"], c["detecte_le"], c["statut"], c["note"]] for c in candidates],
        [6, 12, 50, 34, 40, 20, 12, 40],
        start_row=row + 1,
    )
    row = row + len(candidates) + 5
    ws.cell(row=row, column=1, value="Rappels planifies").font = Font(bold=True)
    alerts = alert_rows(session)
    _write_table(
        ws,
        ["ID", "Mission", "Evenement", "Repere", "Prevue pour", "Salon", "Statut", "Envoyee le", "Erreur"],
        [[a["id"], a["mission"], a["evenement"], a["reperes"], a["prevue_pour"], a["salon"], a["statut"], a["envoyee_le"], a["erreur"]] for a in alerts],
        [6, 26, 40, 8, 20, 24, 12, 20, 30],
        start_row=row + 1,
    )


def _sheet_settings(ws: Worksheet, session: Session) -> None:
    settings = get_settings()
    ws["A1"] = "Parametres et conventions"
    ws["A1"].font = TITLE_FONT
    rows = [
        ["Base de donnees (SQLite)", str(settings.db_path)],
        ["Dossier de donnees", str(settings.data_dir)],
        ["Debut du perimetre", "1957-10-04 (Spoutnik 1)"],
        ["Fuseau des horodatages", "UTC (stockage naif, qualification par champ)"],
        ["Mode Discord", "simulation" if settings.discord_dry_run else "envoi reel"],
        ["Webhooks configures", ", ".join(sorted(settings.discord_webhooks)) or "aucun"],
        ["Rappels", ", ".join(label for label, _ in REMINDER_OFFSETS)],
        ["Niveaux de source", "; ".join(f"{k} = {v}" for k, v in SOURCE_LEVELS.items())],
        ["Generation", f"{datetime.now():%Y-%m-%d %H:%M}"],
        ["Version du schema", "0.1.0"],
    ]
    _write_table(ws, ["Parametre", "Valeur"], rows, [34, 100])
    _write_note(ws, len(rows) + 4, "Aucun secret n'est inclus : les webhooks Discord sont lus depuis l'environnement.")


SHEETS = [
    ("Dashboard", _sheet_dashboard),
    ("Missions", _sheet_missions),
    ("Objectifs", _sheet_objectives),
    ("Instruments", _sheet_instruments),
    ("Liens", _sheet_links),
    ("Programmes", _sheet_programmes),
    ("Objets spatiaux", _sheet_objects),
    ("Lancements", _sheet_launches),
    ("Evenements", _sheet_events),
    ("Organismes", _sheet_organisations),
    ("Pays", _sheet_countries),
    ("Destinations", _sheet_destinations),
    ("Sources", _sheet_sources),
    ("Historique", _sheet_history),
    ("Historique dates", _sheet_date_history),
    ("Anomalies", _sheet_anomalies),
    ("Audit historique", _sheet_audit),
    ("Surveillance", _sheet_monitoring),
    ("Parametres", _sheet_settings),
]

#: Ordre final : les vues calendrier restent accessibles en premier, la feuille
#: technique masquee en dernier.
SHEET_ORDER = [
    "Dashboard",
    "Calendrier",
    "Vue annuelle",
    "Gantt",
    "Missions",
    "Objectifs",
    "Instruments",
    "Liens",
    "Agenda",
    "Programmes",
    "Objets spatiaux",
    "Lancements",
    "Evenements",
    "Organismes",
    "Pays",
    "Destinations",
    "Sources",
    "Historique",
    "Historique dates",
    "Anomalies",
    "Audit historique",
    "Surveillance",
    "Filtres",
    "Parametres",
    "Donnees",
]


def build_workbook(session: Session) -> Workbook:
    workbook = Workbook()
    workbook.remove(workbook.active)
    metrics = dashboard_metrics(session)
    for name, builder in SHEETS:
        ws = workbook.create_sheet(title=name)
        if builder is _sheet_dashboard:
            builder(ws, session, metrics)
        else:
            builder(ws, session)
        ws.sheet_view.showGridLines = False

    calendar_views.build_all(workbook, session)
    workbook._sheets = [workbook[name] for name in SHEET_ORDER if name in workbook.sheetnames]
    # Rendu d'impression : une feuille large ne doit pas etre coupee en
    # colonnes sur plusieurs pages PDF. L'ecran Excel reste inchange.
    for ws in workbook.worksheets:
        ws.page_setup.orientation = "landscape"
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        ws.print_options.horizontalCentered = True
        ws.page_margins.left = 0.25
        ws.page_margins.right = 0.25
        ws.page_margins.top = 0.35
        ws.page_margins.bottom = 0.35
    # Les feuilles tres larges sont imprimees sur deux pages avec leurs
    # colonnes de contexte repetees, plutot qu'une seule page illisible.
    for name, title_cols, title_rows, width in [
        ("Missions", "A:D", "1:1", 2),
        ("Instruments", "A:F", "1:1", 2),
        ("Liens", "A:F", "1:1", 2),
        ("Gantt", "A:F", "1:4", 2),
    ]:
        if name not in workbook.sheetnames:
            continue
        ws = workbook[name]
        ws.print_title_cols = title_cols
        ws.print_title_rows = title_rows
        ws.page_setup.fitToWidth = width
    workbook.calculation.fullCalcOnLoad = True
    return workbook


def export_excel(session: Session, path: Path | None = None) -> Path:
    target = path or (REPORTS_DIR / "atlas_spatial_mondial.xlsx")
    target.parent.mkdir(parents=True, exist_ok=True)
    build_workbook(session).save(target)
    return target
