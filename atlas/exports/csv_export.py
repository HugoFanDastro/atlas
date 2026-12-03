"""Exports CSV (UTF-8 avec BOM pour ouverture directe dans Excel)."""

from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.config import REPORTS_DIR
from atlas.models import (
    ExternalLink,
    Launch,
    Mission,
    MissionLaunchDateHistory,
    MissionObjective,
    Organisation,
)
from atlas.dates import format_date
from atlas.repository import (
    agency_rows,
    anomaly_rows,
    candidate_rows,
    change_rows,
    event_rows,
    instrument_rows,
    mission_rows,
    object_rows,
    run_rows,
    source_rows,
)


def _write_csv(path: Path, headers: list[str], rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def export_csv(session: Session, directory: Path | None = None) -> list[Path]:
    target = directory or (REPORTS_DIR / "csv")
    target.mkdir(parents=True, exist_ok=True)
    outputs = []
    missions = mission_rows(session)
    outputs.append(
        _write_csv(
            target / "missions.csv",
            ["id", "slug", "nom", "nom_officiel", "acronyme", "programme", "agence", "pays",
             "categorie", "sous_categorie", "type", "destination", "statut", "issue",
             "lancement", "lancement_prevu", "fin", "precision_lancement",
             "precision_lancement_prevu", "precision_fin", "lancement_affiche",
             "lancement_prevu_affiche", "fin_affichee", "confiance", "motif_absence_objet", "note_absence_objet",
             "derniere_verification", "description", "objectif_principal", "objectif_secondaire",
             "questions_scientifiques", "operations", "resultats_attendus", "resultats_obtenus",
             "architecture", "lacunes"],
            missions,
        )
    )
    objects = object_rows(session)
    outputs.append(
        _write_csv(
            target / "objets_spatiaux.csv",
            ["id", "slug", "nom", "type", "cospar", "norad", "operateur", "lancement",
             "mission", "masse_kg", "orbite", "statut", "lance_le", "desintegration", "confiance"],
            objects,
        )
    )
    outputs.append(
        _write_csv(
            target / "lancements.csv",
            ["id", "slug", "designation", "nom", "date_utc", "precision", "qualification",
             "type", "statut", "issue", "lanceur", "famille", "site", "pas_de_tir",
             "operateur", "mission", "confiance"],
            [
                {
                    "id": launch.id,
                    "slug": launch.slug,
                    "designation": launch.designator,
                    "nom": launch.name,
                    "date_utc": launch.launch_datetime_utc.isoformat(sep=" ")
                    if launch.launch_datetime_utc else None,
                    "precision": launch.date_precision,
                    "qualification": launch.date_qualifier,
                    "type": launch.launch_type,
                    "statut": launch.status,
                    "issue": launch.outcome,
                    "lanceur": launch.vehicle,
                    "famille": launch.vehicle_family,
                    "site": launch.site,
                    "pas_de_tir": launch.pad,
                    "operateur": session.get(Organisation, launch.provider_organisation_id).name
                    if launch.provider_organisation_id else None,
                    "mission": session.get(Mission, launch.mission_id).name
                    if launch.mission_id else None,
                    "confiance": launch.confidence,
                }
                for launch in session.scalars(select(Launch).order_by(Launch.launch_datetime_utc, Launch.id))
            ],
        )
    )
    outputs.append(
        _write_csv(
            target / "evenements.csv",
            ["id", "mission", "type", "evenement", "date", "date_affichee", "precision",
             "fuseau", "qualification", "confirmation", "importance", "source", "niveau_source", "lien"],
            event_rows(session),
        )
    )
    outputs.append(
        _write_csv(
            target / "objectifs.csv",
            ["id", "mission_id", "mission", "type", "etape", "objectif", "source", "confiance"],
            [
                {
                    "id": objective.id,
                    "mission_id": objective.mission_id,
                    "mission": session.get(Mission, objective.mission_id).name,
                    "type": objective.objective_type,
                    "etape": objective.stage,
                    "objectif": objective.description,
                    "source": objective.source.title if objective.source else None,
                    "confiance": objective.confidence,
                }
                for objective in session.query(MissionObjective).order_by(MissionObjective.mission_id, MissionObjective.id)
            ],
        )
    )
    outputs.append(
        _write_csv(
            target / "instruments.csv",
            ["id", "slug", "nom", "acronyme", "type", "classe", "classe_label", "parent", "statut", "missions", "plateformes",
             "developpeurs", "principe", "mesure", "objectif", "source", "source_url"],
            instrument_rows(session),
        )
    )
    outputs.append(
        _write_csv(
            target / "liens.csv",
            ["id", "type_entite", "id_entite", "titre", "type_lien", "url", "editeur", "officiel", "verifie_le", "http",
             "resultat", "pertinence", "url_finale", "type_contenu", "pdf"],
            [
                {
                    "id": link.id,
                    "type_entite": link.entity_type,
                    "id_entite": link.entity_id,
                    "titre": link.title,
                    "type_lien": link.link_type,
                    "url": link.url,
                    "editeur": link.publisher,
                    "officiel": link.is_official,
                    "verifie_le": link.verified_at.isoformat(sep=" ") if link.verified_at else None,
                    "http": link.http_status,
                    "resultat": link.verification_result,
                    "pertinence": link.relevance,
                    "url_finale": link.final_url,
                    "type_contenu": link.content_type,
                    "pdf": link.is_pdf,
                }
                for link in session.query(ExternalLink).order_by(ExternalLink.entity_type, ExternalLink.entity_id)
            ],
        )
    )
    outputs.append(
        _write_csv(
            target / "historique_dates.csv",
            ["id", "mission", "type_date", "date_annoncee", "precision", "statut",
             "qualification", "publie_le", "source", "raison", "confiance",
             "enregistre_le", "remplace_le"],
            [
                {
                    "id": row.id,
                    "mission": session.get(Mission, row.mission_id).name,
                    "type_date": row.date_kind,
                    "date_annoncee": format_date(row.planned_date, row.date_precision),
                    "precision": row.date_precision,
                    "statut": row.status,
                    "qualification": row.date_qualifier,
                    "publie_le": row.published_at.isoformat() if row.published_at else None,
                    "source": row.source.title if row.source else None,
                    "raison": row.reason,
                    "confiance": row.confidence,
                    "enregistre_le": row.recorded_at.isoformat(sep=" ") if row.recorded_at else None,
                    "remplace_le": row.superseded_at.isoformat(sep=" ") if row.superseded_at else None,
                }
                for row in session.scalars(
                    select(MissionLaunchDateHistory).order_by(
                        MissionLaunchDateHistory.mission_id,
                        MissionLaunchDateHistory.recorded_at,
                        MissionLaunchDateHistory.id,
                    )
                )
            ],
        )
    )
    outputs.append(
        _write_csv(
            target / "organisations.csv",
            ["id", "slug", "nom", "sigle", "type", "pays", "site", "description", "missions", "programmes"],
            agency_rows(session),
        )
    )
    outputs.append(
        _write_csv(
            target / "sources.csv",
            ["id", "slug", "titre", "organisme", "url", "type", "niveau", "couverture",
             "acces", "frequence", "fiabilite", "limites", "derniere_verification", "http", "etat"],
            source_rows(session),
        )
    )
    outputs.append(
        _write_csv(
            target / "anomalies.csv",
            ["id", "type", "priorite", "titre", "detail", "entite", "entite_liee", "statut",
             "statut_reexamen", "methode_reexamen", "revu_le", "revu_par", "justification",
             "detectee_le", "derniere_analyse"],
            anomaly_rows(session),
        )
    )
    outputs.append(
        _write_csv(
            target / "historique_modifications.csv",
            ["id", "entite", "champ", "ancienne_valeur", "nouvelle_valeur", "type",
             "detecte_le", "source", "confiance", "revue", "note"],
            change_rows(session),
        )
    )
    outputs.append(
        _write_csv(
            target / "candidats.csv",
            ["id", "type", "nom", "source", "reference", "detecte_le", "statut", "note"],
            candidate_rows(session),
        )
    )
    outputs.append(
        _write_csv(
            target / "surveillance.csv",
            ["id", "collecteur", "cible", "debut", "fin", "statut", "http", "elements",
             "changements", "erreur", "note"],
            run_rows(session, limit=1000),
        )
    )
    return outputs
