"""Collecteur de la chronologie planetaire du NSSDCA (NASA).

La page HTML charge ses donnees en JavaScript ; le collecteur utilise donc le
**flux XML officiel** expose par le NSSDCA (schema `planetary_chronology.xsd`),
ce qui est plus fiable qu'un scraping de page.

Chaque entree porte : nom, date, cibles, statut, agence, objectif, lien NMC.
Les missions inconnues de l'Atlas partent en file de validation, par lots
bornes : aucune ecriture directe dans le catalogue.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime

import feedparser  # noqa: F401  (dependance declaree du projet, non requise ici)

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.collectors.base import Fetcher, finish_run, payload_json, record_source_snapshot, start_run
from atlas.models import Candidate, Mission, Source
from atlas.provenance import upsert_anomaly
from atlas.text import fingerprint, normalize_name

COLLECTOR = "nssdca_chronology"
XML_URL = "https://nssdc.gsfc.nasa.gov/planetary/chronology.xml"
HTML_URL = "https://nssdc.gsfc.nasa.gov/planetary/chronology.html"
NS = "urn:us:gov:nasa:nssdc:lunar"

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_DATE = re.compile(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})")
_YEAR_HEADING = re.compile(r"^(\d{4})\s*$")


def _text(element: ET.Element, tag: str) -> str:
    child = element.find(f"{{{NS}}}{tag}")
    return child.text.strip() if child is not None and child.text else ""


def parse_chronology_xml(xml_text: str) -> list[dict]:
    """Parse le flux XML officiel NSSDCA en lignes normalisees."""
    root = ET.fromstring(xml_text)
    entries: list[dict] = []
    for element in root.findall(f"{{{NS}}}Planetary"):
        name = _text(element, "Name")
        date_text = _text(element, "Date")
        if not name or not date_text:
            continue
        try:
            when = datetime.strptime(date_text[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        entries.append(
            {
                "name": name,
                "alternate_name": _text(element, "AlternateName"),
                "date": when.isoformat(),
                "year": when.year,
                "targets": [
                    (t.text or "").strip()
                    for t in element.findall(f"{{{NS}}}Target")
                    if (t.text or "").strip()
                ],
                "status": _text(element, "Status"),
                "agency": _text(element, "Agency"),
                "objective": _text(element, "Objective")[:600],
                "nmc_url": _text(element, "NmcUrl"),
                "project_url": _text(element, "ProjectUrl"),
                "human": _text(element, "Human"),
            }
        )
    return entries


# --- Ancien parseur HTML -----------------------------------------------------
# Conserve pour les pages statiques et les tests ; la page actuelle du NSSDCA
# etant rendue en JavaScript, il ne peut plus servir de source principale.


def parse_date(text: str) -> datetime | None:
    match = _DATE.search(text)
    if not match:
        return None
    day, month_name, year = match.groups()
    month = _MONTHS.get(month_name.lower())
    if not month:
        return None
    try:
        return datetime(int(year), month, int(day))
    except ValueError:
        return None


def parse_chronology(html: str) -> list[dict]:
    """Extrait (mission, date, description) d'une chronologie HTML statique."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = soup.get_text("\n")
    entries: list[dict] = []
    for raw in (line.strip() for line in text.splitlines()):
        if not raw or _YEAR_HEADING.match(raw):
            continue
        match = _DATE.search(raw)
        if not match:
            continue
        when = parse_date(raw)
        if when is None:
            continue
        head = re.sub(r"^\d{4}\s+", "", raw[: match.start()].rstrip(" -–—\u2013")).strip()
        tail = raw[match.end():].lstrip(" -–—\u2013")
        if not head or len(head) > 120:
            continue
        entries.append(
            {
                "name": head,
                "date": when.date().isoformat(),
                "description": tail[:400],
                "year": when.year,
            }
        )
    return entries


def _known_names(session: Session) -> set[str]:
    known: set[str] = set()
    for mission in session.scalars(select(Mission)):
        known.add(normalize_name(mission.name))
        if mission.official_name:
            known.add(normalize_name(mission.official_name))
        if mission.acronym:
            known.add(normalize_name(mission.acronym))
        if mission.aliases_json:
            try:
                for alias in json.loads(mission.aliases_json):
                    known.add(normalize_name(str(alias)))
            except (ValueError, TypeError):
                pass
    return known


def collect(session: Session, fetcher: Fetcher | None = None, limit: int = 25, apply: bool = False) -> dict:
    """Ajoute au plus ``limit`` missions candidates issues du flux officiel."""
    run = start_run(session, COLLECTOR, XML_URL)
    fetcher = fetcher or Fetcher(min_interval_seconds=2.0)
    result = fetcher.get(XML_URL)

    if not result.ok:
        finish_run(session, run, status="echec", http_status=result.status,
                   error=result.error or f"HTTP {result.status}",
                   note="Source indisponible : aucune conclusion sur les missions.")
        return {"status": "echec", "error": result.error or result.status, "run_id": run.id}

    try:
        entries = parse_chronology_xml(result.text or "")
    except ET.ParseError as exc:
        finish_run(session, run, status="echec", http_status=result.status,
                   error=f"XML invalide : {exc}",
                   note="Un flux illisible n'est pas une source vide.")
        return {"status": "echec", "error": "XML invalide", "run_id": run.id}

    source = session.scalar(select(Source).where(Source.slug == "nasa-planetary-chronology"))
    snapshot = record_source_snapshot(
        session, url=XML_URL, text=result.text or "", http_status=result.status,
        source_id=source.id if source else None, name="nssdca_chronology.xml",
    )

    if not entries:
        upsert_anomaly(
            session, kind="source-non-exploitable",
            title="Flux de chronologie NSSDCA sans entree exploitable",
            detail="Le flux est joignable mais le parseur n'extrait aucune mission : verifier le schema XML.",
            priority="moyenne", entity_type="source", entity_id=source.id if source else None,
        )
        finish_run(session, run, status="partiel", http_status=result.status,
                   snapshot_path=__import__("pathlib").Path(snapshot.path),
                   snapshot_sha256=snapshot.sha256,
                   note="0 entree extraite : echec de parsing, pas absence de missions.")
        return {"status": "partiel", "items": 0, "new_candidates": 0, "run_id": run.id}

    known = _known_names(session)
    pending = [e for e in entries if normalize_name(e["name"]) not in known]
    created = 0
    already_queued = 0
    for entry in pending:
        fp = fingerprint("nssdca", normalize_name(entry["name"]), str(entry["year"]))
        if session.scalar(select(Candidate).where(Candidate.fingerprint == fp)):
            already_queued += 1
            continue
        if created >= limit:
            break
        session.add(
            Candidate(
                fingerprint=fp,
                kind="mission",
                name=entry["name"],
                payload_json=payload_json(**entry, origin=XML_URL),
                source_id=source.id if source else None,
                external_ref=entry["nmc_url"] or f"{XML_URL}#{entry['date']}:{entry['name']}",
                status="en-attente",
            )
        )
        created += 1

    if source is not None:
        source.last_checked_at = run.started_at
        source.last_http_status = result.status
        source.last_check_note = f"flux XML du {run.started_at:%Y-%m-%d} : {len(entries)} entrees"

    remaining = max(0, len(pending) - already_queued - created)
    finish_run(
        session, run,
        status="succes" if created == 0 else "succes-avec-changements",
        http_status=result.status,
        items_seen=len(entries),
        changes_detected=created,
        snapshot_path=__import__("pathlib").Path(snapshot.path),
        snapshot_sha256=snapshot.sha256,
        note=(
            f"{len(entries)} entrees officielles ; {created} candidat(s) ajoute(s) ; "
            f"{already_queued} deja en file ; {remaining} restant(s) pour les prochains lots."
        ),
    )
    return {
        "status": "succes",
        "items": len(entries),
        "new_candidates": created,
        "already_queued": already_queued,
        "remaining": remaining,
        "snapshot": snapshot.path,
        "run_id": run.id,
    }
