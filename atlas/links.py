"""Verification reelle et historisee des liens externes.

Un HTTP 200 ne suffit pas : on enregistre separement le resultat technique et
la pertinence editoriale. Une page dont le contenu ne peut pas etre confirme
reste ``ok-a-verifier`` ; elle n'est jamais declaree pertinente par defaut et
n'est jamais supprimee.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import ExternalLink, ExternalLinkCheck, Mission, Organisation, Programme

USER_AGENT = (
    "AtlasSpatialMondial/1.0 (verification documentaire; "
    "contact: atlas-spatial@example.invalid)"
)
STOPWORDS = {
    "mission", "missions", "programme", "program", "programs", "space", "spatial",
    "science", "sciences", "official", "officiel", "site", "page", "about", "the",
    "and", "des", "les", "une", "pour", "avec", "dans", "sur", "aux", "par",
    "nasa", "esa", "jaxa", "isas", "cnes", "isro", "cnsa", "dlr", "asi",
    "https", "http", "www", "com", "org", "gov", "html", "php",
}


@dataclass
class LinkOutcome:
    result: str
    http_status: int | None
    final_url: str | None
    content_type: str | None
    is_pdf: bool
    relevance: str
    note: str


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.lower()).strip()


def relevance_terms(session: Session, link: ExternalLink) -> list[str]:
    """Termes attendus, derives de l'entite reliee et du titre du lien."""
    names: list[str] = [link.title or ""]
    entity = None
    if link.entity_type == "mission":
        entity = session.get(Mission, link.entity_id)
    elif link.entity_type == "programme":
        entity = session.get(Programme, link.entity_id)
    elif link.entity_type == "organisation":
        entity = session.get(Organisation, link.entity_id)
    if entity is not None:
        names.extend(
            [
                getattr(entity, "name", "") or "",
                getattr(entity, "official_name", "") or "",
                getattr(entity, "acronym", "") or "",
            ]
        )
    terms: list[str] = []
    for name in names:
        for token in re.findall(r"[a-zA-Z0-9]{3,}", _norm(name)):
            if len(token) < 3 or token in STOPWORDS or token.isdigit():
                continue
            if token not in terms:
                terms.append(token)
    # Un sigle officiel est distinctif meme s'il est court (DLR, MPS, JPL).
    acronym = _norm(getattr(entity, "acronym", "") or "") if entity is not None else ""
    if len(acronym) >= 2 and acronym not in terms:
        terms.append(acronym)
    return terms


def classify_relevance(text: str, terms: list[str], is_pdf: bool) -> str:
    if is_pdf:
        return "pdf-a-inspecter"
    if not terms:
        return "a-verifier"
    haystack = _norm(text)
    matched = [term for term in terms if term in haystack]
    # Un seul terme tres generique ne suffit pas. On exige au moins deux
    # marqueurs, sauf acronyme distinctif de plus de quatre caracteres.
    distinctive = [term for term in matched if len(term) >= 5]
    if len(matched) >= 2 or distinctive:
        return "pertinente"
    return "a-verifier"


def _content_type(response: requests.Response) -> str | None:
    value = response.headers.get("content-type")
    return value.split(";")[0].strip().lower() if value else None


def _is_pdf(url: str, content_type: str | None) -> bool:
    return urlparse(url).path.lower().endswith(".pdf") or content_type == "application/pdf"


def verify_link(
    session: Session,
    link: ExternalLink,
    *,
    timeout: float = 15.0,
    http_get=requests.get,
) -> LinkOutcome:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
        "Accept-Language": "fr,en;q=0.8",
    }
    try:
        response = http_get(
            link.url,
            headers=headers,
            timeout=timeout,
            allow_redirects=True,
        )
    except requests.Timeout:
        return LinkOutcome("delai-depasse", None, None, None, False, "non-verifiee",
                           "Delai d'attente depasse.")
    except requests.exceptions.SSLError as exc:
        return LinkOutcome("erreur-tls", None, None, None, False, "non-verifiee",
                           f"Erreur TLS : {type(exc).__name__}.")
    except requests.RequestException as exc:
        return LinkOutcome("erreur-reseau", None, None, None, False, "non-verifiee",
                           f"Erreur reseau : {type(exc).__name__}.")

    content_type = _content_type(response)
    is_pdf = _is_pdf(response.url, content_type)
    final_url = response.url
    status = response.status_code
    if status >= 500:
        result = "erreur-serveur"
    elif status == 404:
        result = "http-404"
    elif status == 403:
        result = "acces-interdit"
    elif status == 429:
        result = "http-429"
    elif status >= 400:
        result = f"http-{status}"
    elif is_pdf:
        result = "pdf-fonctionnel"
    elif 200 <= status < 300:
        result = "ok"
    else:
        result = f"http-{status}"

    relevance = "non-verifiee"
    note = ""
    if result == "ok" or result.startswith("http-") or result == "acces-interdit":
        try:
            text = response.text if not is_pdf else ""
            soup = BeautifulSoup(text[:500_000], "html.parser")
            page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
            h1 = soup.find("h1")
            evidence = " ".join(
                [page_title, h1.get_text(" ", strip=True) if h1 else "", text[:120_000]]
            )
            relevance = classify_relevance(evidence, relevance_terms(session, link), is_pdf)
            note = f"Titre de page : {page_title[:180]}" if page_title else "Titre de page absent."
            lowered = _norm(evidence[:20_000])
            is_error_page = (
                "an error has occurred" in lowered
                or "master catalog - errors and messages" in lowered
                or "page introuvable" in lowered and "lost your orbit" in lowered
            )
            if is_error_page:
                result = "ok-page-erreur"
                relevance = "non-pertinente"
                note = (note + " Page d'erreur applicative, pas la fiche attendue.").strip()
        except Exception as exc:  # une page illisible n'est pas une page verifiee
            relevance = "a-verifier"
            note = f"Contenu non analysable : {type(exc).__name__}."
    if status == 429:
        relevance = "non-verifiee"
        note = (note + " Limitation ou challenge anti-robot ; contenu non evalue.").strip()
    elif status == 403:
        relevance = "non-verifiee"
        note = (note + " Acces refuse ; contenu non evalue.").strip()
    elif result in {"http-404", "erreur-serveur", "erreur-reseau", "delai-depasse", "erreur-tls", "acces-interdit"}:
        relevance = "non-verifiee" if result in {"erreur-reseau", "delai-depasse", "erreur-tls", "acces-interdit"} else "non-pertinente"
    if final_url != link.url:
        note = (note + " " if note else "") + f"Redirection vers {final_url}."
    if result == "http-404":
        note = (note + " " if note else "") + "Page introuvable ; lien conserve, non supprime."
    return LinkOutcome(
        result=result,
        http_status=status,
        final_url=final_url,
        content_type=content_type,
        is_pdf=is_pdf,
        relevance=relevance,
        note=note.strip(),
    )


def record_outcome(
    session: Session,
    link: ExternalLink,
    outcome: LinkOutcome,
    checked_at: datetime | None = None,
) -> ExternalLinkCheck:
    checked_at = checked_at or datetime.now(timezone.utc).replace(tzinfo=None)
    link.verified_at = checked_at
    link.http_status = outcome.http_status
    link.verification_result = outcome.result
    link.relevance = outcome.relevance
    link.final_url = outcome.final_url
    link.content_type = outcome.content_type
    link.is_pdf = outcome.is_pdf
    check = ExternalLinkCheck(
        link_id=link.id,
        checked_at=checked_at,
        http_status=outcome.http_status,
        result=outcome.result,
        relevance=outcome.relevance,
        final_url=outcome.final_url,
        content_type=outcome.content_type,
        is_pdf=outcome.is_pdf,
        note=(outcome.note + f" Pertinence : {outcome.relevance}.").strip(),
    )
    session.add(check)
    session.flush()
    return check


def verify_all(
    session: Session,
    *,
    timeout: float = 15.0,
    limit: int | None = None,
    stale_days: int | None = None,
    http_get=requests.get,
    now: datetime | None = None,
) -> list[dict]:
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    stmt = select(ExternalLink).order_by(ExternalLink.id)
    links = list(session.scalars(stmt))
    if limit:
        links = links[:limit]
    if stale_days is not None:
        links = [
            link
            for link in links
            if link.verified_at is None or (now - link.verified_at).days >= stale_days
        ]
    results = []
    for link in links:
        outcome = verify_link(session, link, timeout=timeout, http_get=http_get)
        check = record_outcome(session, link, outcome, checked_at=now)
        results.append(
            {
                "id": link.id,
                "titre": link.title,
                "url": link.url,
                "resultat": outcome.result,
                "http": outcome.http_status,
                "pertinence": outcome.relevance,
                "url_finale": outcome.final_url,
                "type_contenu": outcome.content_type,
                "pdf": outcome.is_pdf,
                "note": outcome.note,
                "controle_id": check.id,
            }
        )
    session.commit()
    return results
