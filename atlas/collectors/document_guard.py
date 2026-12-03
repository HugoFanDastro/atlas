"""Garde-fou documentaire : une reponse HTTP 200 n'est pas un document valide.

Le cas PROD09 A1 a montre qu'une page NSSDCA « Errors and Messages » pouvait
etre classee comme absence de mission. Ce module classe le contenu avant toute
extraction et interdit une conclusion d'absence sur une page d'erreur.

Le classement est volontairement fonde sur des marqueurs explicites NSSDCA,
pas sur la seule presence de HTML : un document valide peut contenir du HTML.
"""

from __future__ import annotations

import re
from typing import Any

_ERROR_TITLE = re.compile(r"(?is)<title[^>]*>.*?(?:errors?\s+and\s+messages|error\s+has\s+occurred).*?</title>")
_NSSDCA_ERROR_BODY = re.compile(r"(?is)(?:errors?\s+and\s+messages|an\s+error\s+has\s+occurred)")
_NSSDCA_MARKER = re.compile(r"(?is)\bNSSDCA\b|NASA\s*-\s*NSSDCA|Master\s+Catalog")


def _as_text(document: str | bytes | None) -> str:
    if document is None:
        return ""
    if isinstance(document, bytes):
        return document.decode("utf-8", "replace")
    return document


def classify_document(
    document: str | bytes | None,
    http_status: int | None = 200,
    *,
    expected: str | None = None,
) -> dict[str, Any]:
    """Classe un document avant extraction.

    ``statut`` vaut ``valide``, ``erreur_source``, ``document_vide``,
    ``echec_http`` ou ``indetermine``. Seul ``valide`` autorise une
    conclusion d'absence ou une extraction de champs. ``expected`` peut valoir
    ``nssdca``, ``tsv`` ou ``json`` pour documenter l'attendu sans transformer
    une page HTML en document structure.
    """
    text = _as_text(document)
    if http_status is not None and not (200 <= int(http_status) < 300):
        return {
            "statut": "echec_http",
            "motif": f"http_{http_status}",
            "absence_concluante": False,
            "extraction_autorisee": False,
            "document_erreur": None,
            "attendu": expected,
        }
    if not text.strip():
        return {
            "statut": "document_vide",
            "motif": "corps_vide",
            "absence_concluante": False,
            "extraction_autorisee": False,
            "document_erreur": None,
            "attendu": expected,
        }

    title = _ERROR_TITLE.search(text)
    nssdca_error = bool(
        title
        or (
            _NSSDCA_MARKER.search(text)
            and _NSSDCA_ERROR_BODY.search(text)
        )
    )
    if nssdca_error:
        return {
            "statut": "erreur_source",
            "motif": "page_erreur_nssdca_malgre_http_200",
            "absence_concluante": False,
            "extraction_autorisee": False,
            "document_erreur": "NASA NSSDCA - Errors and Messages",
            "attendu": expected,
        }

    if expected == "json":
        stripped = text.lstrip()
        if not stripped.startswith(("{", "[")):
            return {
                "statut": "indetermine",
                "motif": "json_attendu_contenu_non_json",
                "absence_concluante": False,
                "extraction_autorisee": False,
                "document_erreur": None,
                "attendu": expected,
            }
    if expected == "tsv":
        first = text.splitlines()[0] if text.splitlines() else ""
        if "\t" not in first:
            return {
                "statut": "indetermine",
                "motif": "tsv_attendu_sans_tabulation",
                "absence_concluante": False,
                "extraction_autorisee": False,
                "document_erreur": None,
                "attendu": expected,
            }

    return {
        "statut": "valide",
        "motif": "contenu_non_identifie_comme_erreur",
        "absence_concluante": True,
        "extraction_autorisee": True,
        "document_erreur": None,
        "attendu": expected,
    }


def is_error_page(document: str | bytes | None) -> bool:
    """Raccourci utilise par les collecteurs : vrai seulement pour une erreur."""
    return classify_document(document)["statut"] == "erreur_source"
