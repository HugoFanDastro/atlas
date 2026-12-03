"""Normalisation de texte utilisee par les identifiants et la detection de doublons."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_PUNCT = re.compile(r"[^a-z0-9]+")
_MULTISPACE = re.compile(r"\s+")


def strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def slugify(value: str) -> str:
    """Produit un identifiant interne stable, lisible et sans accent."""
    base = strip_accents(value).lower()
    base = _PUNCT.sub("-", base).strip("-")
    return base or "sans-nom"


def normalize_name(value: str) -> str:
    """Normalise un nom pour comparer deux entrees (doublons potentiels).

    Supprime accents, casse, ponctuation et suffixes d'exploitation courants.
    Ne fusionne jamais rien : sert seulement a signaler une ressemblance.
    """
    text = strip_accents(value).lower()
    text = re.sub(r"\(.*?\)", " ", text)
    text = _PUNCT.sub(" ", text)
    text = _MULTISPACE.sub(" ", text).strip()
    for token in ("mission ", "programme ", "program "):
        if text.startswith(token):
            text = text[len(token):]
    return text


def fingerprint(*parts: str) -> str:
    """Empreinte courte et deterministe pour anomalies et alertes."""
    joined = "|".join(str(p).strip().lower() for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:24]


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
