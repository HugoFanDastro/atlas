"""Filiation documentaire et indépendance des sources.

Ce module reprend le mécanisme éprouvé en PROD02/PROD03 : une famille de
sources n'est **jamais** déduite du nombre d'URL, de titres ou d'identifiants.
Deux documents de la même institution, ou dont l'un dérive de l'autre, ne sont
pas indépendants.

États rendus :

* ``etablie``           : au moins deux familles primaires distinctes, toutes
                          documentées, sans dérivation ni agrégation déclarée ;
* ``probable``          : familles distinctes mais au moins une source dérivée
                          ou agrégée ;
* ``inconnue``          : source unique, famille ou origine non documentée ;
* ``dependance_etablie``: une seule famille, ou deux sources de même famille.

Aucun appel réseau, aucune écriture.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass(frozen=True)
class Filiation:
    famille: str
    origine: str
    relation: str  # primaire | secondaire | derive | agregat | inconnue


#: Correspondances par domaine. Le nom d'hôte est examiné du plus spécifique
#: au plus général. Une absence de correspondance reste ``inconnue``.
HOSTS: tuple[tuple[str, Filiation], ...] = (
    ("nssdc.gsfc.nasa.gov", Filiation("NASA", "NASA GSFC / NSSDCA", "primaire")),
    ("nasa.gov", Filiation("NASA", "NASA", "primaire")),
    ("nro.gov", Filiation("NRO", "National Reconnaissance Office", "primaire")),
    ("esa.int", Filiation("ESA", "Agence spatiale europeenne", "primaire")),
    ("jaxa.jp", Filiation("JAXA", "JAXA", "primaire")),
    ("isro.gov.in", Filiation("ISRO", "ISRO", "primaire")),
    ("celestrak.org", Filiation("CELESTRAK", "CelesTrak", "primaire")),
    ("planet4589.org", Filiation("GCAT", "Jonathan McDowell", "primaire")),
    ("space.skyrocket.de", Filiation("SKYROCKET", "Gunter Dirk Krebs", "secondaire")),
    ("astronautix.com", Filiation("ASTRONAUTIX", "Mark Wade", "secondaire")),
    ("wikipedia.org", Filiation("WIKIPEDIA", "Wikipedia", "agregat")),
    ("satcat.com", Filiation("SATCAT", "Satcat", "derive")),
    ("orbitalradar.com", Filiation("ORBITALRADAR", "Orbital Radar", "derive")),
    ("keeptrack.space", Filiation("KEEPTRACK", "KeepTrack", "derive")),
    ("b14643.eu", Filiation("B14643", "Bernd Leitenberger", "secondaire")),
    ("russianspaceweb.com", Filiation("RUSSIANSPACEWEB", "Anatoly Zak", "secondaire")),
    ("spacefacts.de", Filiation("SPACEFACTS", "Spacefacts", "secondaire")),
    ("kosmonavtika.com", Filiation("KOSMONAVTIKA", "Kosmonavtika", "secondaire")),
)

#: Repli par organisme lorsque l'URL est inconnue ou trop générique.
ORGANISATIONS: tuple[tuple[str, Filiation], ...] = (
    ("nssdca", Filiation("NASA", "NASA GSFC / NSSDCA", "primaire")),
    ("nasa", Filiation("NASA", "NASA", "primaire")),
    ("national reconnaissance office", Filiation("NRO", "National Reconnaissance Office", "primaire")),
    ("nro", Filiation("NRO", "National Reconnaissance Office", "primaire")),
    ("european space agency", Filiation("ESA", "Agence spatiale europeenne", "primaire")),
    ("esa", Filiation("ESA", "Agence spatiale europeenne", "primaire")),
    ("jaxa", Filiation("JAXA", "JAXA", "primaire")),
    ("isro", Filiation("ISRO", "ISRO", "primaire")),
    ("celestrak", Filiation("CELESTRAK", "CelesTrak", "primaire")),
    ("mcdowell", Filiation("GCAT", "Jonathan McDowell", "primaire")),
    ("gcat", Filiation("GCAT", "Jonathan McDowell", "primaire")),
    ("gunter", Filiation("SKYROCKET", "Gunter Dirk Krebs", "secondaire")),
    ("wikipedia", Filiation("WIKIPEDIA", "Wikipedia", "agregat")),
)


def _unwrap_archive(url: str) -> str:
    """Extrait l'URL d'origine d'un lien ``web.archive.org/web/.../URL``."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host != "archive.org" and not host.endswith(".archive.org"):
        return url
    match = re.search(r"/web/(?:[^/]+/)?(https?://.+)$", parsed.path)
    if match:
        return match.group(1)
    return url


def declarer(
    url: str | None,
    organisation: str | None = None,
    source_type: str | None = None,
) -> Filiation:
    """Déclare la famille réelle d'un document, sans supposer l'indépendance.

    Une URL d'archive est d'abord déroulée vers son document d'origine. Une URL
    inconnue ne fabrique jamais une famille : elle rend ``inconnue:<hote>``.
    """
    original = _unwrap_archive((url or "").strip())
    host = (urlparse(original).hostname or "").lower()
    if host:
        for domain, filiation in HOSTS:
            if host == domain or host.endswith("." + domain):
                return filiation
    organisation_key = (organisation or "").strip().casefold()
    if organisation_key:
        for needle, filiation in ORGANISATIONS:
            if needle in organisation_key:
                return filiation
    relation = "inconnue"
    if (source_type or "").strip().casefold() in {"agregat", "aggregateur", "aggregator"}:
        relation = "agregat"
    elif (source_type or "").strip().casefold() in {"derive", "mirror", "copie"}:
        relation = "derive"
    return Filiation(f"inconnue:{host or 'sans-hote'}", "", relation)


def evaluer_filiations(preuves: list[Filiation]) -> dict:
    """Évalue l'indépendance de plusieurs documents cités.

    Le retour contient toujours ``etat``, ``motif``, ``detail`` et ``familles``.
    Aucun état ``etablie`` n'est rendu avec une famille inconnue, une origine
    vide ou une source dérivée/agrégée.
    """
    if len(preuves) < 2:
        return {
            "etat": "inconnue",
            "motif": "source_unique",
            "detail": f"{len(preuves)} document cité",
            "familles": sorted({item.famille for item in preuves}),
        }
    inconnues = [
        item.famille
        for item in preuves
        if item.famille.startswith("inconnue") or not item.origine.strip()
    ]
    familles = {item.famille for item in preuves if not item.famille.startswith("inconnue")}
    if inconnues or not familles:
        return {
            "etat": "inconnue",
            "motif": "filiation_incomplete",
            "detail": "famille ou origine non documentée : " + ", ".join(sorted(set(inconnues))),
            "familles": sorted(familles),
        }
    if len(familles) == 1:
        return {
            "etat": "dependance_etablie",
            "motif": "famille_unique",
            "detail": f"toutes les preuves relèvent de {next(iter(familles))}",
            "familles": sorted(familles),
        }
    derivees = [item.famille for item in preuves if item.relation in {"derive", "agregat"}]
    if derivees:
        return {
            "etat": "probable",
            "motif": "source_derivee_ou_agregee",
            "detail": "source dérivée ou agrégée citée : " + ", ".join(sorted(set(derivees))),
            "familles": sorted(familles),
        }
    return {
        "etat": "etablie",
        "motif": "familles_distinctes_documentees",
        "detail": f"{len(familles)} familles distinctes, sans dérivation déclarée",
        "familles": sorted(familles),
    }


def evaluer(preuves: list[dict]) -> dict:
    """Variante pratique : ``preuves`` porte ``url``/``organisation``."""
    filiations = [
        declarer(
            item.get("url") or item.get("source_url"),
            item.get("organisation") or item.get("source_organisation"),
            item.get("source_type"),
        )
        for item in preuves
    ]
    return evaluer_filiations(filiations)
