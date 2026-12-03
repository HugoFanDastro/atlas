"""Collecte : socle commun, journalisation et empreintes de sources.

Principes :
* une collecte « reussie sans changement » est distincte d'un echec ;
* chaque execution est journalisee dans ``collection_runs`` ;
* le texte/JSON collecte est conserve avec son empreinte SHA-256 lorsque
  cela est licite, afin de detecter une page modifiee ;
* aucun collecteur ne cree une mission : les nouveautes vont en file de
  validation (``candidates``).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from sqlalchemy.orm import Session

from atlas.config import SNAPSHOT_DIR
from atlas.models import CollectionRun, SourceSnapshot
from atlas.text import sha256_text

USER_AGENT = (
    "AtlasSpatialMondial/0.1 (+projet personnel de documentation spatiale; "
    "contact via le depot local; requetes limitees)"
)


def utcnow() -> datetime:
    return datetime.utcnow().replace(microsecond=0)


@dataclass
class FetchResult:
    url: str
    status: int | None
    text: str | None
    error: str | None = None
    fetched_at: datetime = field(default_factory=utcnow)

    @property
    def ok(self) -> bool:
        return self.error is None and self.status is not None and 200 <= self.status < 300


class Fetcher:
    """Client HTTP prudent : un user-agent identifiable, pas de rafale."""

    def __init__(self, min_interval_seconds: float = 2.0, timeout: float = 30.0):
        self.min_interval_seconds = min_interval_seconds
        self.timeout = timeout
        self._last_request: float = 0.0
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "*/*"})

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        remaining = self.min_interval_seconds - elapsed
        if remaining > 0:
            time.sleep(remaining)
        self._last_request = time.monotonic()

    def get(self, url: str, headers: dict[str, str] | None = None) -> FetchResult:
        self._throttle()
        try:
            response = self.session.get(url, timeout=self.timeout, headers=headers or {})
            response.encoding = response.encoding or "utf-8"
            return FetchResult(url=url, status=response.status_code, text=response.text)
        except requests.RequestException as exc:  # reseau, DNS, timeout
            return FetchResult(url=url, status=None, text=None, error=f"{type(exc).__name__}: {exc}")


def save_snapshot(text: str, name: str, data_dir: Path | None = None) -> tuple[Path, str]:
    """Ecrit un instantane horodate et renvoie (chemin, empreinte)."""
    directory = (data_dir or SNAPSHOT_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)[:80]
    path = directory / f"{stamp}_{safe}"
    path.write_text(text, encoding="utf-8")
    return path, sha256_text(text)


def detect_snapshot_change(
    session: Session, source_id: int | None, url: str, digest: str
) -> bool:
    """Compare l'empreinte a la derniere connue pour cette URL."""
    from sqlalchemy import select

    last = session.scalars(
        select(SourceSnapshot)
        .where(SourceSnapshot.url == url)
        .order_by(SourceSnapshot.fetched_at.desc())
        .limit(1)
    ).first()
    return bool(last and last.sha256 != digest)


def start_run(session: Session, collector: str, target: str | None) -> CollectionRun:
    run = CollectionRun(collector=collector, target=target, started_at=utcnow(), status="en-cours")
    session.add(run)
    session.flush()
    return run


def finish_run(
    session: Session,
    run: CollectionRun,
    status: str,
    http_status: int | None = None,
    items_seen: int = 0,
    changes_detected: int = 0,
    error: str | None = None,
    snapshot_path: Path | None = None,
    snapshot_sha256: str | None = None,
    note: str | None = None,
) -> CollectionRun:
    run.finished_at = utcnow()
    run.status = status
    run.http_status = http_status
    run.items_seen = items_seen
    run.changes_detected = changes_detected
    run.error = error
    run.snapshot_path = str(snapshot_path) if snapshot_path else None
    run.snapshot_sha256 = snapshot_sha256
    run.note = note
    session.flush()
    return run


def record_source_snapshot(
    session: Session,
    url: str,
    text: str,
    http_status: int | None,
    source_id: int | None = None,
    name: str | None = None,
    data_dir: Path | None = None,
) -> SourceSnapshot:
    path, digest = save_snapshot(text, name or url, data_dir)
    changed = detect_snapshot_change(session, source_id, url, digest)
    snap = SourceSnapshot(
        source_id=source_id,
        url=url,
        fetched_at=utcnow(),
        http_status=http_status,
        sha256=digest,
        path=str(path),
        byte_size=len(text.encode("utf-8")),
        changed=changed,
    )
    session.add(snap)
    session.flush()
    return snap


def payload_json(**kwargs: Any) -> str:
    return json.dumps(kwargs, ensure_ascii=False, default=str)
