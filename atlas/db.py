"""Connexion SQLite, ouverture controlee et initialisation explicite.

Trois usages sont volontairement separes :

* ``open_db`` ouvre une base existante et verifie son schema, sans jamais le
  modifier. C'est le point d'entree du web (``read_only=True``) et du worker.
* ``init_db`` cree le schema et, sur demande explicite, applique les backfills.
  Il est reserve a ``scripts/init_db.py`` et aux tests.
* ``create_db_engine`` ne fait que construire un moteur ; il ne cree rien.

Le web ouvre SQLite avec ``mode=ro`` et ``PRAGMA query_only=ON`` : toute
tentative d'ecriture est rejetee par SQLite, y compris un UPDATE accidentel.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from atlas.config import get_settings
from atlas.models import Base
from atlas.schema_upgrades import ensure_schema_upgrades, run_backfills

#: Delai d'attente SQLite en secondes. Le worker et le web peuvent se
#: rencontrer brievement ; 30 s laissent le temps a une transaction courte de
#: se terminer au lieu d'echouer immediatement sur ``database is locked``.
DEFAULT_TIMEOUT_SECONDS = 30.0

#: Tables sans lesquelles l'application ne peut pas fonctionner. Leur absence
#: signifie que ``scripts/init_db.py`` n'a pas ete execute.
REQUIRED_TABLES = frozenset(
    {
        "missions",
        "launches",
        "events",
        "sources",
        "citations",
        "source_snapshots",
    }
)


def build_url(db_path: Path, read_only: bool = False) -> str:
    """Construit l'URL SQLAlchemy, en mode lecture seule si demande."""
    path = Path(db_path)
    if read_only:
        return f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true"
    return f"sqlite:///{path.as_posix()}"


def create_db_engine(
    db_path: Path | None = None,
    *,
    read_only: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Engine:
    """Cree un moteur SQLite sans creer ni modifier le schema.

    ``read_only=True`` ajoute ``mode=ro`` et ``query_only=ON``. Le fichier doit
    alors exister ; aucune base vide n'est creee par accident.
    """
    path = Path(db_path) if db_path else get_settings().db_path
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        build_url(path, read_only=read_only),
        future=True,
        connect_args={"timeout": timeout},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _record):  # pragma: no cover - trivial
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        if read_only:
            cursor.execute("PRAGMA query_only=ON")
        else:
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


def verify_schema(engine: Engine) -> None:
    """Verifie la presence des tables indispensables, sans rien creer."""
    tables = set(inspect(engine).get_table_names())
    missing = sorted(REQUIRED_TABLES - tables)
    if missing:
        raise RuntimeError(
            "Schema Atlas incomplet ("
            + ", ".join(missing)
            + "). Executer : python scripts/init_db.py --no-seed"
        )


def open_db(
    db_path: Path | None = None,
    *,
    read_only: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Engine:
    """Ouvre une base existante et verifie son schema (aucune ecriture)."""
    engine = create_db_engine(db_path, read_only=read_only, timeout=timeout)
    try:
        verify_schema(engine)
    except Exception:
        engine.dispose()
        raise
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_db(
    db_path: Path | None = None,
    engine: Engine | None = None,
    *,
    backfill: bool = False,
) -> Engine:
    """Initialisation explicite du schema.

    Le schema est toujours cree ou complete ; les backfills ne sont executes
    que si ``backfill=True``. Cette fonction n'est jamais appelee par le web ni
    par le worker.
    """
    eng = engine or create_db_engine(db_path)
    Base.metadata.create_all(eng)
    ensure_schema_upgrades(eng)
    if backfill:
        run_backfills(eng)
    verify_schema(eng)
    return eng


@contextmanager
def session_scope(db_path: Path | None = None) -> Iterator[Session]:
    engine = create_db_engine(db_path)
    factory = create_session_factory(engine)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        engine.dispose()


def default_db_path() -> Path:
    path = get_settings().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def database_stats(db_path: Path | None = None) -> dict[str, int]:
    """Compte les lignes de toutes les tables du schema.

    Le bilan doit refleter le schema complet : une base peut etre saine avec
    les neuf tables historiques et incomplete pour autant. ``init_db`` affiche
    donc les trente tables, y compris celles qui sont encore vides.
    """
    from sqlalchemy import func, select

    from atlas.models import Base

    engine = open_db(db_path)
    try:
        with create_session_factory(engine)() as session:
            stats: dict[str, int] = {}
            for name, table in sorted(Base.metadata.tables.items()):
                stats[name] = session.scalar(select(func.count()).select_from(table)) or 0
            return stats
    finally:
        engine.dispose()
