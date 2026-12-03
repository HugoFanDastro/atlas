"""Rotation persistante des sources : plusieurs cycles progressent dans le registre."""

from datetime import datetime, timedelta

from sqlalchemy import select

from atlas.collectors.base import FetchResult
from atlas.collectors.source_check import check_all, select_sources_for_check
from atlas.db import create_session_factory
from atlas.models import Source


class FakeFetcher:
    def __init__(self, fail_urls=(), raise_after=None):
        self.fail_urls = set(fail_urls)
        self.raise_after = raise_after
        self.calls = []

    def get(self, url, headers=None):
        if self.raise_after is not None and len(self.calls) >= self.raise_after:
            raise RuntimeError("connexion interrompue")
        self.calls.append(url)
        if url in self.fail_urls:
            return FetchResult(url=url, status=503, text="", error="HTTP 503")
        return FetchResult(url=url, status=200, text=f"contenu {url}")


def add_sources(session, count, inactive=()):
    for index in range(count):
        session.add(
            Source(
                slug=f"src-{index}",
                title=f"Source {index}",
                url=f"https://example.test/{index}",
                is_active=index not in inactive,
            )
        )
    session.flush()
    return list(session.scalars(select(Source).order_by(Source.id)))


def test_never_checked_sources_come_first_in_a_deterministic_order(empty_session):
    add_sources(empty_session, 12)
    empty_session.commit()

    first = [source.slug for source in select_sources_for_check(empty_session, 8)]
    again = [source.slug for source in select_sources_for_check(empty_session, 8)]

    assert first == [f"src-{index}" for index in range(8)]
    assert first == again


def test_successive_runs_do_not_select_the_same_sources(empty_session):
    add_sources(empty_session, 12)
    empty_session.commit()
    fetcher = FakeFetcher()

    first = [row["source"] for row in check_all(empty_session, limit=5, fetcher=fetcher)]
    second = [row["source"] for row in check_all(empty_session, limit=5, fetcher=fetcher)]
    third = [row["source"] for row in check_all(empty_session, limit=5, fetcher=fetcher)]

    assert len(first) == len(second) == 5
    assert not set(first) & set(second)
    assert len(set(first) | set(second) | set(third)) == 12

    fourth = [source.slug for source in select_sources_for_check(empty_session, 5)]
    assert len(fourth) == 5
    assert set(fourth) != set(third)


def test_a_failing_source_goes_to_the_back_of_the_queue(empty_session):
    add_sources(empty_session, 3)
    empty_session.commit()
    fetcher = FakeFetcher(fail_urls={"https://example.test/0"})

    result = check_all(empty_session, limit=1, fetcher=fetcher)
    assert result[0]["status"] == "echec"

    source = empty_session.scalar(select(Source).where(Source.slug == "src-0"))
    assert source.last_checked_at is not None  # le controle a eu lieu, meme en echec
    assert source.last_http_status == 503

    following = [item.slug for item in select_sources_for_check(empty_session, 1)]
    assert following == ["src-1"]


def test_oldest_check_is_prioritised_over_identifier(empty_session):
    sources = add_sources(empty_session, 3)
    now = datetime.utcnow().replace(microsecond=0)
    sources[0].last_checked_at = now
    sources[1].last_checked_at = now - timedelta(days=30)
    sources[2].last_checked_at = now - timedelta(days=1)
    empty_session.commit()

    selected = [source.slug for source in select_sources_for_check(empty_session, 1)]
    assert selected == ["src-1"]


def test_inactive_sources_are_not_checked(empty_session):
    add_sources(empty_session, 3, inactive={1})
    empty_session.commit()

    selected = [source.slug for source in select_sources_for_check(empty_session, 3)]
    assert selected == ["src-0", "src-2"]


def test_interruption_keeps_the_progress_already_validated(empty_session):
    add_sources(empty_session, 4)
    empty_session.commit()
    fetcher = FakeFetcher(raise_after=2)

    results = check_all(empty_session, limit=4, fetcher=fetcher)

    assert [row["status"] for row in results] == ["succes", "succes", "echec", "echec"]
    assert results[2]["error"].startswith("RuntimeError")

    engine = empty_session.get_bind()
    with create_session_factory(engine)() as fresh:
        checked = list(
            fresh.scalars(select(Source).where(Source.last_checked_at.is_not(None)))
        )
        assert [source.slug for source in checked] == ["src-0", "src-1"]
