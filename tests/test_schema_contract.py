"""Contrat exact du schema public : trente tables, ni plus ni moins."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from atlas.db import init_db  # noqa: E402
from atlas.models import Base  # noqa: E402
from check_schema import EXPECTED_TABLES, check_schema  # noqa: E402


def test_contrat_correspond_au_metadata_du_modele():
    assert set(EXPECTED_TABLES) == set(Base.metadata.tables)
    assert len(EXPECTED_TABLES) == 30


def test_base_neuve_respecte_le_contrat_exact(tmp_path):
    database = tmp_path / "atlas.db"
    engine = init_db(database)
    engine.dispose()
    assert check_schema(database) == 0
