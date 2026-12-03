"""Shared fixtures for the public Atlas test suite.

The public tests never use the private seed, the production database, the
snapshots or the network. They build an empty schema in a temporary directory and
exercise the autonomous code paths.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atlas.db import create_session_factory, init_db  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_snapshots(tmp_path, monkeypatch):
    """Keep tests from writing into the real ``data/snapshots`` directory."""
    import atlas.collectors.base as base

    monkeypatch.setattr(base, "SNAPSHOT_DIR", tmp_path / "snapshots")
    yield


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "atlas_test.db"


@pytest.fixture()
def empty_session(tmp_path):
    """A session bound to a freshly created, empty schema."""
    engine = init_db(tmp_path / "empty.db")
    factory = create_session_factory(engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
