"""Parcours de demonstration hors ligne, entierement synthetique."""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from atlas.db import create_session_factory, open_db  # noqa: E402
from atlas.models import Mission, Source  # noqa: E402
from seed_demo import seed_demo  # noqa: E402


def test_seed_demo_cree_un_catalogue_fictif_et_lisible(tmp_path):
    database = tmp_path / "atlas-demo.db"
    counts = seed_demo(database)

    assert counts["missions"] == 1
    assert counts["launches"] == 1
    assert counts["space_objects"] == 1
    assert counts["events"] == 1
    assert counts["sources"] == 1
    assert len(counts) == 30

    engine = open_db(database, read_only=True)
    try:
        with create_session_factory(engine)() as session:
            mission = session.scalar(select(Mission))
            source = session.scalar(select(Source))
    finally:
        engine.dispose()

    assert mission is not None
    assert mission.slug == "demo-mission-synthetique-001"
    assert "demonstration" in mission.name.lower()
    assert source is not None
    assert "example.invalid" in source.url
    assert source.reliability_note and "fictive" in source.reliability_note.lower()
