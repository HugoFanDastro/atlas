"""Collecteur RSS (actualites et annonces).

Les articles ne creent jamais de mission : ils alimentent la file de
validation ``candidates`` avec leur lien, et servent au centre de veille.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

import feedparser

from atlas.collectors.base import Fetcher, finish_run, payload_json, record_source_snapshot, start_run
from atlas.models import Candidate
from atlas.provenance import upsert_anomaly
from atlas.text import fingerprint

COLLECTOR = "rss_news"

#: Flux publics de veille. A completer progressivement, chaque flux etant
#: verifie avant ajout (une URL morte est une source indisponible, pas un vide).
FEEDS = {
    "nasa-breaking-news": "https://www.nasa.gov/news-release/feed/",
    "esa-space-science": "https://www.esa.int/rssfeed/Our_Activities/Space_Science",
}


def collect_feed(session: Session, feed_slug: str, url: str, fetcher: Fetcher, source_id: int | None = None) -> dict:
    run = start_run(session, f"{COLLECTOR}:{feed_slug}", url)
    result = fetcher.get(url)
    if not result.ok:
        finish_run(session, run, status="echec", http_status=result.status,
                   error=result.error or f"HTTP {result.status}",
                   note="Flux indisponible : ne signifie pas qu'aucune actualite n'existe.")
        upsert_anomaly(
            session,
            kind="source-indisponible",
            title=f"Flux RSS injoignable : {feed_slug}",
            detail=result.error or f"HTTP {result.status}",
            priority="moyenne",
            entity_type="source",
            entity_id=source_id,
        )
        return {"feed": feed_slug, "status": "echec"}

    parsed = feedparser.parse(result.text or "")
    new_count = 0
    for entry in parsed.entries[:50]:
        link = entry.get("link") or ""
        title = entry.get("title") or "(sans titre)"
        fp = fingerprint("rss", feed_slug, link or title)
        if session.scalar(select(Candidate).where(Candidate.fingerprint == fp)):
            continue
        session.add(
            Candidate(
                fingerprint=fp,
                kind="actualite",
                name=title[:300],
                payload_json=payload_json(
                    feed=feed_slug,
                    link=link,
                    published=entry.get("published"),
                    summary=(entry.get("summary") or "")[:800],
                ),
                source_id=source_id,
                external_ref=link,
                status="en-attente",
            )
        )
        new_count += 1

    snapshot = record_source_snapshot(
        session, url=url, text=result.text or "", http_status=result.status,
        source_id=source_id, name=f"{feed_slug}.xml",
    )
    finish_run(
        session, run,
        status="succes" if new_count == 0 else "succes-avec-changements",
        http_status=result.status,
        items_seen=len(parsed.entries),
        changes_detected=new_count,
        snapshot_path=__import__("pathlib").Path(snapshot.path),
        snapshot_sha256=snapshot.sha256,
        note=f"{new_count} nouvelle(s) entree(s) en file de validation.",
    )
    return {"feed": feed_slug, "status": "succes", "items": len(parsed.entries), "new": new_count}


def collect(session: Session, fetcher: Fetcher | None = None, feeds: dict[str, str] | None = None) -> dict:
    fetcher = fetcher or Fetcher(min_interval_seconds=2.0)
    results = []
    for slug, url in (feeds or FEEDS).items():
        results.append(collect_feed(session, slug, url, fetcher))
    return {"status": "succes" if all(r["status"] == "succes" for r in results) else "partiel", "feeds": results}
