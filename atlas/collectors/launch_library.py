"""Collecteur Launch Library 2 (The Space Devs).

API JSON officielle de la base independante : utilisee pour decouvrir des
lancements et detecter des reports. Le quota anonyme est faible (~15 req/h) :
la pagination est donc **bornee** et espacee, jamais exhaustive.

Pagination
----------
``launches/upcoming/`` renvoie ``count``, ``next``, ``previous`` et
``results``. Le collecteur suit ``next`` page par page :

* ``limit`` est la taille de page (plafonnee a 100, maximum de l'API) ;
* ``max_pages`` borne le nombre de requetes d'un cycle (quota) ;
* les identifiants deja vus sont dedupliques (l'ordre peut glisser entre deux
  pages lorsqu'un lancement est insere) ;
* un arret premature (erreur HTTP, 429, JSON illisible, budget de pages)
  produit un statut ``partiel`` et ``complete = False`` : une pagination
  interrompue n'est jamais presentee comme une collecte complete ;
* une interruption brutale (exception non rattrapee) n'ecrit rien : le
  collecteur n'est valide qu'a la fin, par l'appelant, avec ``session.commit``.

Aucune ecriture directe dans ``missions`` : les nouveautes deviennent des
``candidates``. Les changements de date sont journalises avec l'ancienne et
la nouvelle valeur, puis laisses en revue humaine.
"""

from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.collectors.base import Fetcher, finish_run, payload_json, record_source_snapshot, start_run
from atlas.models import Candidate, ChangeLog, Launch, Source
from atlas.provenance import record_change, upsert_anomaly
from atlas.text import fingerprint

COLLECTOR = "launch_library_2"

#: Maximum accepte par l'API pour ``limit``.
MAX_PAGE_SIZE = 100

#: Nombre de pages suivi par defaut : 5 requetes par cycle, compatible avec le
#: quota anonyme lorsque le worker espace les collectes de plusieurs heures.
DEFAULT_MAX_PAGES = 5


def parse_ll2_payload(payload: dict) -> list[dict]:
    """Normalise la reponse LL2 en lignes simples (fonction pure, testable)."""
    rows = []
    for item in payload.get("results", []) or []:
        rocket = item.get("rocket") or {}
        configuration = rocket.get("configuration") or {}
        provider = item.get("launch_service_provider") or {}
        pad = item.get("pad") or {}
        location = pad.get("location") or {}
        mission = item.get("mission") or {}
        status = item.get("status") or {}
        rows.append(
            {
                "external_id": item.get("id"),
                "name": item.get("name"),
                "designator": item.get("launch_designator"),
                "net": item.get("net"),
                "status": status.get("name") or status.get("abbrev"),
                "provider": provider.get("name"),
                "vehicle": configuration.get("full_name") or configuration.get("name"),
                "pad": pad.get("name"),
                "site": location.get("name"),
                "mission_name": mission.get("name"),
                "mission_type": mission.get("type"),
                "mission_description": mission.get("description"),
                "info_urls": [u.get("url") for u in (mission.get("info_urls") or []) if u.get("url")],
                "slug": item.get("slug"),
            }
        )
    return rows


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _page_url(base_url: str, page_size: int, offset: int) -> str:
    return f"{base_url.rstrip('/')}/launches/upcoming/?" + urlencode(
        {"limit": page_size, "mode": "detailed", "offset": offset}
    )


def _next_offset(payload: dict, offset: int, page_size: int) -> int | None:
    """Lit le decalage de ``next`` ; ``None`` signifie « derniere page ».

    L'URL de ``next`` est utilisee uniquement pour son parametre ``offset`` :
    la requete suivante est reconstruite sur ``base_url``, ce qui evite de
    suivre une URL externe fournie par la reponse.
    """
    nxt = payload.get("next")
    if not nxt:
        return None
    if isinstance(nxt, str):
        values = parse_qs(urlparse(nxt).query).get("offset")
        if values:
            try:
                return int(values[0])
            except (TypeError, ValueError):
                pass
    return offset + page_size


def collect(
    session: Session,
    fetcher: Fetcher | None = None,
    limit: int = 20,
    base_url: str = "https://ll.thespacedevs.com/2.3.0",
    token: str | None = None,
    apply: bool = False,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> dict:
    """Parcourt les lancements a venir page par page, sans depasser le quota.

    ``limit`` est la taille de page ; ``max_pages`` le nombre de requetes
    autorisees pour ce cycle. Le resultat indique ``pages`` et ``complete``.
    """
    try:
        page_size = max(1, min(int(limit), MAX_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = 20
    try:
        page_budget = max(1, int(max_pages))
    except (TypeError, ValueError):
        page_budget = DEFAULT_MAX_PAGES

    first_url = _page_url(base_url, page_size, 0)
    run = start_run(session, COLLECTOR, first_url)
    fetcher = fetcher or Fetcher(min_interval_seconds=1.0)
    headers = {"Authorization": f"Token {token}"} if token else {}

    offset = 0
    pages = 0
    rows: list[dict] = []
    seen: set[str] = set()
    snapshots: list[dict] = []
    errors: list[str] = []
    complete = False

    while pages < page_budget:
        url = _page_url(base_url, page_size, offset)
        result = fetcher.get(url, headers=headers)
        if not result.ok:
            detail = result.error or f"HTTP {result.status}"
            if pages == 0:
                finish_run(
                    session,
                    run,
                    status="echec",
                    http_status=result.status,
                    error=detail,
                    note="Aucune donnee n'a ete modifiee. Un echec n'est pas une absence de changement.",
                )
                return {"status": "echec", "error": detail, "run_id": run.id, "pages": 0, "complete": False}
            errors.append(f"page {pages + 1} (offset {offset}) : {detail}")
            break

        try:
            payload = json.loads(result.text or "{}")
        except ValueError as exc:
            if pages == 0:
                finish_run(session, run, status="echec", http_status=result.status, error=f"JSON invalide: {exc}")
                return {"status": "echec", "error": "JSON invalide", "run_id": run.id, "pages": 0, "complete": False}
            errors.append(f"page {pages + 1} (offset {offset}) : JSON invalide")
            break
        if not isinstance(payload, dict):
            if pages == 0:
                finish_run(session, run, status="echec", http_status=result.status, error="Reponse JSON inattendue")
                return {"status": "echec", "error": "Reponse JSON inattendue", "run_id": run.id, "pages": 0, "complete": False}
            errors.append(f"page {pages + 1} (offset {offset}) : reponse inattendue")
            break

        page_rows = parse_ll2_payload(payload)
        pages += 1
        snapshots.append(payload)
        for row in page_rows:
            external_id = row["external_id"]
            if not external_id or external_id in seen:
                continue
            seen.add(external_id)
            rows.append(row)

        next_offset = _next_offset(payload, offset, page_size)
        if next_offset is None:
            complete = True
            break
        if next_offset <= offset:
            errors.append(f"pagination non progressive a l'offset {offset}")
            break
        offset = next_offset

    source = session.scalar(select(Source).where(Source.slug == "ll2-api"))
    snapshot = record_source_snapshot(
        session,
        url=first_url,
        text=json.dumps(snapshots, ensure_ascii=False, default=str),
        http_status=200,
        source_id=source.id if source else None,
        name="ll2_upcoming.json",
    )

    new_count = 0
    changes = 0
    for row in rows:
        fp = fingerprint("ll2", row["external_id"])
        existing_launch = session.scalar(select(Launch).where(Launch.external_id == row["external_id"]))
        candidate = session.scalar(select(Candidate).where(Candidate.fingerprint == fp))
        if existing_launch is None and candidate is None:
            session.add(
                Candidate(
                    fingerprint=fp,
                    kind="lancement",
                    name=row["name"] or row["mission_name"] or "lancement sans nom",
                    payload_json=payload_json(**row),
                    source_id=source.id if source else None,
                    external_ref=row["external_id"],
                    status="en-attente",
                )
            )
            new_count += 1
        elif existing_launch is not None:
            new_net = _parse_dt(row["net"])
            if new_net and existing_launch.launch_datetime_utc and new_net != existing_launch.launch_datetime_utc:
                record_change(
                    session,
                    "launch",
                    existing_launch.id,
                    "launch_datetime_utc",
                    existing_launch.launch_datetime_utc,
                    new_net,
                    change_type="report",
                    source_slug="ll2-api",
                    confidence="C",
                    note="Date NET detectee via LL2 ; validation humaine requise.",
                )
                if apply:
                    existing_launch.launch_datetime_utc = new_net
                changes += 1
            new_status = (row["status"] or "").lower()
            if new_status and existing_launch.status and new_status not in existing_launch.status.lower():
                record_change(
                    session,
                    "launch",
                    existing_launch.id,
                    "status",
                    existing_launch.status,
                    row["status"],
                    change_type="statut",
                    source_slug="ll2-api",
                    confidence="C",
                )
                changes += 1

    if source is not None:
        source.last_checked_at = run.started_at
        source.last_http_status = 200
        source.last_check_note = (
            f"collecte LL2 le {run.started_at:%Y-%m-%d} : {len(rows)} lancements "
            f"({pages} page(s), {'complete' if complete else 'partielle'})"
        )

    if snapshot.changed:
        upsert_anomaly(
            session,
            kind="source-modifiee",
            title=f"Le flux LL2 a change depuis le dernier instantane ({len(rows)} lancements)",
            detail="Empreinte SHA-256 differente. Verifier les reports et nouveautes en file de validation.",
            priority="basse",
            entity_type="source",
            entity_id=source.id if source else None,
            source_slug="ll2-api",
        )

    if complete and not errors:
        status = "succes-avec-changements" if (new_count or changes) else "succes"
    else:
        status = "partiel"

    note_parts = [f"{new_count} candidat(s) en file", f"{changes} changement(s) detecte(s)"]
    note_parts.append(f"{pages} page(s) lues, {len(rows)} lancement(s) unique(s)")
    if not complete:
        note_parts.append("collecte PARTIELLE : derniere page non atteinte")
    if errors:
        note_parts.append("detail : " + " | ".join(errors))

    finish_run(
        session,
        run,
        status=status,
        http_status=200,
        items_seen=len(rows),
        changes_detected=changes + new_count,
        snapshot_path=snapshot.path and __import__("pathlib").Path(snapshot.path),
        snapshot_sha256=snapshot.sha256,
        note=" ; ".join(note_parts),
    )
    return {
        # Contrat de retour inchange : « succes » des lors que la pagination a
        # abouti ; le detail (changements, pages) figure dans le journal.
        "status": "succes" if complete else "partiel",
        "items": len(rows),
        "new_candidates": new_count,
        "changes": changes,
        "pages": pages,
        "complete": complete,
        "errors": errors,
        "snapshot": snapshot.path,
        "run_id": run.id,
    }
