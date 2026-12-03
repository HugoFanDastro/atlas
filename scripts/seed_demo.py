#!/usr/bin/env python3
"""Cree un petit catalogue de demonstration entierement synthetique.

Le parcours ne lit aucune base privee, aucun seed historique et aucune donnee
externe : il cree un fichier SQLite local avec une mission fictive, un tir, un
objet, un evenement et leurs citations. Il sert a decouvrir l'interface et les
exports hors ligne.

Usage :
    python scripts/seed_demo.py
    python scripts/seed_demo.py --db demo/atlas-demo.db --force
    ATLAS_DB_PATH=demo/atlas-demo.db streamlit run web/app.py
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from atlas.db import create_session_factory, database_stats, init_db  # noqa: E402
from atlas.models import (  # noqa: E402
    Citation,
    Country,
    Destination,
    Event,
    Launch,
    Mission,
    MissionObjective,
    ObjectMission,
    Organisation,
    Programme,
    Source,
    SpaceObject,
)

DEFAULT_DEMO_DB = ROOT / "demo" / "atlas-demo.db"


def seed_demo(db_path: Path, *, force: bool = False) -> dict[str, int]:
    """Cree la base de demonstration et retourne les comptes par table."""
    db_path = Path(db_path)
    if db_path.exists():
        if not force:
            raise FileExistsError(
                f"{db_path} existe deja ; utiliser --force pour la remplacer"
            )
        for suffix in ("", "-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)

    engine = init_db(db_path)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            country = Country(
                iso2="ZZ",
                name_fr="Pays fictif de demonstration",
                name_en="Fictional demo country",
                is_current=True,
                note="Donnee entierement synthetique.",
            )
            agency = Organisation(
                slug="demo-agence-synthetique",
                name="Agence spatiale de demonstration",
                name_fr="Agence spatiale de demonstration",
                acronym="DEMO",
                org_type="agence",
                description="Organisation fictive creee pour le parcours hors ligne.",
                note="Aucune organisation reelle n'est representee.",
            )
            destination = Destination(
                slug="demo-orbite-basse",
                name="Orbite basse fictive",
                body_type="orbite",
            )
            programme = Programme(
                slug="demo-programme-synthetique",
                name="Programme de demonstration",
                name_fr="Programme de demonstration",
                organisation=agency,
                category="demonstration",
                status="clos",
                description="Programme fictif, sans donnee scientifique reelle.",
            )
            source = Source(
                slug="demo-source-synthetique",
                title="Source synthetique de demonstration",
                organisation="Agence spatiale de demonstration",
                organisation_id=None,
                url="https://example.invalid/atlas-demo/source-001",
                source_type="html",
                level="D",
                temporal_coverage="2030",
                access_method="Fichier de demonstration local",
                reliability_note="Source fictive : elle ne documente aucun fait reel.",
                limitations="Aucune valeur scientifique ; usage pedagogique uniquement.",
                is_active=True,
            )
            session.add_all([country, agency, destination, programme, source])
            session.flush()

            mission = Mission(
                slug="demo-mission-synthetique-001",
                name="Mission de demonstration Atlas",
                official_name="Mission fictive de demonstration",
                acronym="DEMO-1",
                programme=programme,
                lead_organisation=agency,
                destination=destination,
                category="demonstration",
                subcategory="jeu-de-donnees",
                mission_type="orbiteur",
                description=(
                    "Mission entierement fictive utilisee pour verifier le parcours "
                    "de decouverte hors ligne de l'Atlas."
                ),
                objectives_primary="Montrer la structure mission, tir, objet et evenement.",
                status="terminee",
                outcome="succes",
                phase="cloturee",
                confidence="D",
                launch_actual_at=date(2030, 1, 1),
                launch_actual_precision="jour",
                end_actual_at=date(2031, 1, 1),
                end_actual_precision="jour",
                notes=(
                    "Donnee synthetique. Ne pas citer comme un fait spatial, "
                    "ne pas utiliser pour un calcul scientifique."
                ),
            )
            session.add(mission)
            session.flush()

            launch = Launch(
                slug="demo-tir-synthetique-001",
                name="Tir de demonstration",
                designator="DEMO-2030-001",
                provider_organisation_id=agency.id,
                mission=mission,
                vehicle="Lanceur fictif",
                vehicle_family="DEMO",
                pad="Pas de tir fictif",
                site="Site fictif",
                launch_datetime_utc=datetime(2030, 1, 1, 12, 0),
                date_precision="jour",
                date_qualifier="simulee",
                status="succes",
                launch_type="tir-orbital",
                outcome="succes",
                confidence="D",
                notes="Tir fictif, sans correspondance avec un vol reel.",
            )
            session.add(launch)
            session.flush()

            space_object = SpaceObject(
                slug="demo-objet-synthetique-001",
                name="Objet spatial de demonstration",
                object_type="satellite",
                cospar_id="2030-DEMO-001",
                launch=launch,
                mission=mission,
                operator_organisation_id=agency.id,
                manufacturer_organisation_id=agency.id,
                mass_kg=10.0,
                orbit_class="orbite basse fictive",
                orbit_details="Orbite circulaire fictive a 500 km.",
                status="actif",
                launch_date=date(2030, 1, 1),
                confidence="D",
                notes="Objet fictif cree localement pour la demonstration.",
            )
            session.add(space_object)
            session.flush()

            event = Event(
                mission=mission,
                launch_id=launch.id,
                object_id=space_object.id,
                event_type="lancement",
                name="Lancement de demonstration",
                description="Etape fictive du parcours de demonstration.",
                importance="majeure",
                actual_datetime_utc=datetime(2030, 1, 1, 12, 0),
                timezone="UTC",
                date_precision="jour",
                date_qualifier="simulee",
                confirmation_status="synthetique",
                primary_source=source,
                notes="Aucun evenement historique n'est represente.",
            )
            session.add(event)
            session.flush()

            session.add(
                MissionObjective(
                    mission=mission,
                    objective_type="principal",
                    stage="initial",
                    description="Parcourir le catalogue de demonstration hors ligne.",
                    source=source,
                    confidence="D",
                    note="Objectif fictif.",
                )
            )
            session.add(ObjectMission(space_object=space_object, mission=mission, role="principal"))
            for entity_type, entity_id, field_name in (
                ("mission", mission.id, "name"),
                ("launch", launch.id, "name"),
                ("space_object", space_object.id, "name"),
                ("event", event.id, "name"),
            ):
                session.add(
                    Citation(
                        entity_type=entity_type,
                        entity_id=entity_id,
                        field_name=field_name,
                        source=source,
                        confidence="D",
                        note="Citation synthetique de demonstration.",
                    )
                )
            session.commit()
    finally:
        engine.dispose()

    return database_stats(db_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cree le catalogue Atlas synthetique hors ligne")
    parser.add_argument("--db", type=Path, default=DEFAULT_DEMO_DB, help="base SQLite de demonstration")
    parser.add_argument("--force", action="store_true", help="remplace une base de demonstration existante")
    args = parser.parse_args(argv)

    try:
        counts = seed_demo(args.db, force=args.force)
    except FileExistsError as exc:
        print(exc, file=sys.stderr)
        return 2

    print(f"Base de demonstration creee : {args.db}")
    print("Tables non vides :")
    for table, count in counts.items():
        if count:
            print(f"  {table:28s} {count}")
    print("")
    print("Lancer l'interface (Windows PowerShell) :")
    print(f'  $env:ATLAS_DB_PATH="{args.db}"')
    print("  python -m streamlit run web/app.py --server.address 127.0.0.1")
    print("Lancer l'interface (Linux/macOS) :")
    print(f"  ATLAS_DB_PATH='{args.db.as_posix()}' python -m streamlit run web/app.py --server.address 127.0.0.1")
    print("")
    print("Ce jeu de donnees est entierement fictif ; ne pas le citer comme une source.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
