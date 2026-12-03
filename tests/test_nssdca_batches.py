"""Collecteur NSSDCA : lots bornes, idempotence et respect du perimetre."""

from sqlalchemy import select

from atlas.collectors.base import FetchResult
from atlas.collectors.nssdca_chronology import collect as collect_nssdca
from atlas.models import Candidate, Mission

XML = """<?xml version="1.0" encoding="UTF-8"?>
<Chronology xmlns="urn:us:gov:nasa:nssdc:lunar">
  <Planetary>
    <Name>Pioneer 4</Name>
    <Date>1959-03-03T00:00:00</Date>
    <Agency>NASA</Agency>
    <Status>Successful</Status>
    <NmcUrl>https://nssdc.gsfc.nasa.gov/nmc/spacecraft/display.action?id=1959-013A</NmcUrl>
  </Planetary>
  <Planetary>
    <Name>Ranger 7</Name>
    <Date>1964-07-28T00:00:00</Date>
    <Agency>NASA</Agency>
    <Status>Successful</Status>
    <NmcUrl>https://nssdc.gsfc.nasa.gov/nmc/spacecraft/display.action?id=1964-041A</NmcUrl>
  </Planetary>
  <Planetary>
    <Name>Luna 9</Name>
    <Date>1966-01-31T00:00:00</Date>
    <Agency>USSR</Agency>
    <Status>Successful</Status>
    <NmcUrl>https://nssdc.gsfc.nasa.gov/nmc/spacecraft/display.action?id=1966-006A</NmcUrl>
  </Planetary>
</Chronology>
"""


class XmlFetcher:
    def __init__(self, text=XML, status=200, error=None):
        self.result = FetchResult(url="https://nssdc.gsfc.nasa.gov/planetary/chronology.xml",
                                  status=status, text=text, error=error)
        self.calls = 0

    def get(self, url, headers=None):
        self.calls += 1
        return self.result


def test_batches_are_bounded_and_converge_without_duplicates(empty_session):
    fetcher = XmlFetcher()

    first = collect_nssdca(empty_session, fetcher=fetcher, limit=1)
    empty_session.commit()
    assert first["new_candidates"] == 1
    assert first["remaining"] == 2

    second = collect_nssdca(empty_session, fetcher=fetcher, limit=25)
    empty_session.commit()
    assert second["new_candidates"] == 2
    assert second["already_queued"] == 1
    assert second["remaining"] == 0

    # Un troisieme cycle ne recree aucun candidat : l'empreinte (nom, annee) suffit.
    third = collect_nssdca(empty_session, fetcher=fetcher, limit=25)
    empty_session.commit()
    assert third["new_candidates"] == 0
    assert third["already_queued"] == 3
    assert empty_session.query(Candidate).count() == 3


def test_missions_already_in_the_catalogue_are_not_queued(empty_session):
    empty_session.add(Mission(slug="pioneer-4", name="Pioneer 4", status="terminee"))
    empty_session.commit()

    out = collect_nssdca(empty_session, fetcher=XmlFetcher(), limit=25)
    empty_session.commit()

    assert out["new_candidates"] == 2
    names = {candidate.name for candidate in empty_session.scalars(select(Candidate))}
    assert names == {"Ranger 7", "Luna 9"}


def test_source_unavailable_is_an_error_not_an_empty_source(empty_session):
    out = collect_nssdca(empty_session, fetcher=XmlFetcher(status=503, text="", error="HTTP 503"), limit=25)
    empty_session.commit()

    assert out["status"] == "echec"
    assert empty_session.query(Candidate).count() == 0
