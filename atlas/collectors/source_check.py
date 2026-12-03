"""Controle technique du registre des sources.

Une requete par source, empreinte conservee, statut HTTP et note enregistres.
Une page indisponible cree une anomalie ; elle ne supprime jamais de donnee
et ne vaut jamais preuve d'annulation (section 5 du cahier des charges).

Rotation des controles
----------------------
Le registre compte bien plus de sources qu'un cycle n'en controle. Trier par
identifiant puis garder les N premieres reviendrait a ne jamais verifier les
autres. La selection est donc une **file de priorite persistante** :

1. sources jamais controlees d'abord (``last_checked_at IS NULL``) ;
2. puis la verification la plus ancienne ;
3. puis l'identifiant, pour un ordre deterministe a etat egal.

``last_checked_at`` est ecrit pour chaque source, en succes comme en echec (il
mesure *quand* le controle a eu lieu, pas son resultat). Une source en panne
repasse donc en fin de file au lieu de monopoliser les cycles. L'historique
complet reste dans ``collection_runs`` et ``source_snapshots``.

Chaque controle est valide immediatement (``commit_each``) : si la boucle est
interrompue, la progression deja faite n'est pas perdue et le cycle suivant
reprend apres les sources deja traitees. Une exception inattendue est
journalisee dans le resultat du cycle, sans arreter les sources suivantes.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.collectors.base import Fetcher, finish_run, record_source_snapshot, start_run
from atlas.collectors.document_guard import classify_document
from atlas.models import Source
from atlas.provenance import upsert_anomaly


def select_sources_for_check(session: Session, limit: int | None = None) -> list[Source]:
    """Selectionne les sources a controler selon la rotation documentee.

    Deterministe : a etat identique, la meme liste est renvoyee. Persistante :
    l'etat lu est celui de la base, pas celui du processus.
    """
    stmt = (
        select(Source)
        .where(Source.is_active.is_(True))
        .order_by(
            Source.last_checked_at.is_(None).desc(),
            Source.last_checked_at.asc(),
            Source.id.asc(),
        )
    )
    if limit:
        stmt = stmt.limit(max(1, int(limit)))
    return list(session.scalars(stmt))


def check_source(session: Session, source: Source, fetcher: Fetcher, max_sources: int | None = None) -> dict:
    run = start_run(session, "source_check", source.url)
    result = fetcher.get(source.url)
    if not result.ok:
        detail = result.error or f"HTTP {result.status}"
        source.last_checked_at = run.started_at
        source.last_http_status = result.status
        source.last_check_note = f"echec : {detail}"
        upsert_anomaly(
            session, kind="source-indisponible",
            title=f"Source injoignable : {source.slug}",
            detail=detail, priority="haute",
            entity_type="source", entity_id=source.id,
        )
        finish_run(session, run, status="echec", http_status=result.status, error=detail,
                   note="Aucune donnee modifiee. Un echec n'est pas une absence de changement.")
        return {"source": source.slug, "status": "echec", "http": result.status}

    text = result.text or ""
    qualification = classify_document(text, result.status)
    is_error_page = qualification["statut"] == "erreur_source"
    snapshot = record_source_snapshot(
        session, url=source.url, text=text, http_status=result.status,
        source_id=source.id, name=f"{source.slug}.snapshot",
    )
    source.last_checked_at = run.started_at
    source.last_http_status = result.status
    if is_error_page:
        source.last_check_note = "page d'erreur du catalogue (contenu inexploitable)"
        upsert_anomaly(
            session, kind="source-indisponible",
            title=f"Fiche indisponible malgre HTTP {result.status} : {source.slug}",
            detail="La page renvoie une erreur applicative du catalogue, pas la fiche attendue.",
            priority="moyenne", entity_type="source", entity_id=source.id,
        )
        finish_run(session, run, status="partiel", http_status=result.status,
                   snapshot_path=Path(snapshot.path),
                   snapshot_sha256=snapshot.sha256,
                   note="HTTP 200 mais contenu d'erreur : source non exploitable.")
        return {"source": source.slug, "status": "partiel", "http": result.status}

    source.last_check_note = "page joignable et exploitable"
    if snapshot.changed:
        upsert_anomaly(
            session, kind="source-modifiee",
            title=f"Contenu modifie : {source.slug}",
            detail="L'empreinte SHA-256 differe du dernier controle. Verifier les faits cites.",
            priority="basse", entity_type="source", entity_id=source.id,
        )
    finish_run(
        session, run, status="succes",
        http_status=result.status, items_seen=1,
        changes_detected=int(snapshot.changed),
        snapshot_path=Path(snapshot.path),
        snapshot_sha256=snapshot.sha256,
        note="Contenu modifie." if snapshot.changed else "Aucun changement d'empreinte.",
    )
    return {
        "source": source.slug,
        "status": "succes",
        "http": result.status,
        "changed": snapshot.changed,
    }


def check_all(
    session: Session,
    limit: int | None = None,
    min_interval: float = 1.5,
    fetcher: Fetcher | None = None,
    commit_each: bool = True,
) -> list[dict]:
    """Controle les ``limit`` sources les moins recemment verifiees.

    ``limit`` borne un cycle, pas le registre : les cycles successifs
    progressent dans l'ensemble des sources. ``commit_each`` valide chaque
    controle pour que la progression survive a une interruption.
    """
    fetcher = fetcher or Fetcher(min_interval_seconds=min_interval)
    sources = select_sources_for_check(session, limit)
    results: list[dict] = []
    for source in sources:
        slug = source.slug
        try:
            results.append(check_source(session, source, fetcher))
        except Exception as exc:  # source inattendue : ne bloque pas le cycle
            session.rollback()
            results.append(
                {
                    "source": slug,
                    "status": "echec",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        if commit_each:
            session.commit()
    return results
