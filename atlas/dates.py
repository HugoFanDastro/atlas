"""Dates canoniques et precisions.

SQLite stocke une date complete pour pouvoir trier et calculer. Lorsqu'une
source ne donne que le mois ou l'annee, la valeur canonique est le premier jour
de ce mois ou de cette annee ; ``precision`` interdit de l'afficher comme un
jour certain.
"""

from __future__ import annotations

from datetime import date, datetime

MONTHS_FR = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)


def canonical_date(year: int, month: int = 1, day: int = 1) -> date:
    """Valeur canonique d'une date partielle, sans pretendre au jour exact."""
    return date(year, month, day)


def _datetime_timespec(value: datetime) -> str:
    """Conserve les secondes seulement si elles portent une information."""
    return "seconds" if value.second or value.microsecond else "minutes"


def format_date(value: date | datetime | None, precision: str | None) -> str | None:
    """Formate une date selon sa precision (annee, mois, jour, heure).

    Une date partielle n'est jamais affichee comme un jour exact : ``mois``
    produit ``mai 1965`` et ``annee`` produit ``2028``. Une precision ``heure``
    conserve les secondes lorsqu'elles sont significatives, sans ajouter de
    ``:00`` artificiel aux instants a la minute. La valeur stockee reste la
    date canonique (premier jour du mois ou de l'annee) ; seul l'affichage
    interdit de la confondre avec un jour certain.
    """
    if value is None:
        return None
    if isinstance(value, str):
        # Marqueur explicite ``date_inconnue`` ou valeur TEXT deja formatee.
        return value
    precision = precision or "jour"
    if precision == "inconnue":
        return None
    if isinstance(value, datetime) and precision in {"heure", "minute", "seconde"}:
        timespec = {
            "heure": _datetime_timespec(value),
            "minute": "minutes",
            "seconde": "seconds",
        }[precision]
        return value.isoformat(sep=" ", timespec=timespec)
    if isinstance(value, datetime):
        value = value.date()
    if precision == "annee":
        return f"{value.year:04d}"
    if precision == "mois":
        return f"{MONTHS_FR[value.month - 1]} {value.year:04d}"
    if precision == "heure":
        return value.isoformat()
    return value.isoformat()


def precision_label(precision: str | None) -> str:
    return {
        "heure": "heure",
        "minute": "minute",
        "seconde": "seconde",
        "jour": "jour",
        "mois": "mois",
        "annee": "annee",
        "inconnue": "inconnue",
    }.get(precision or "jour", precision or "jour")


def validate_precision(precision: str | None) -> str:
    value = precision or "jour"
    allowed = {"heure", "minute", "seconde", "jour", "mois", "annee", "inconnue"}
    if value not in allowed:
        raise ValueError(f"Precision de date inconnue : {precision}")
    return value
