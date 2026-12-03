"""Etat final des executions et delais par source.

PROD09 a laisse ``EXECUTION.json`` a ``en_cours`` apres le scellement et a
transmis 120 s aux fiches NSSDCA alors que le budget prevoyait 45 s. Ces deux
defauts sont traites ici, sans reecrire aucune preuve existante.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

#: Delais par type de source, en secondes. Le GCAT complet est volumineux ;
#: NSSDCA est une fiche unique. Ces valeurs sont des budgets, pas des mesures.
DELAIS_PAR_SOURCE: dict[str, float] = {
    "nssdca": 45.0,
    "gcat": 300.0,
    "defaut": 60.0,
}


def delai_pour_source(source: str | None) -> float:
    """Retourne le delai applicable a un libelle de source."""
    normalized = (source or "").strip().lower()
    if "nssdca" in normalized:
        return DELAIS_PAR_SOURCE["nssdca"]
    if "gcat" in normalized or "psatcat" in normalized:
        return DELAIS_PAR_SOURCE["gcat"]
    return DELAIS_PAR_SOURCE["defaut"]


def delais_pour_dossiers(dossiers: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    """Associe un delai a chaque dossier sans modifier la liste d'entree."""
    result: dict[str, float] = {}
    for index, dossier in enumerate(dossiers):
        identifiant = str(
            dossier.get("id")
            or dossier.get("dossier")
            or dossier.get("candidate_id")
            or f"dossier-{index}"
        )
        source = str(
            dossier.get("source")
            or dossier.get("adaptateur")
            or dossier.get("type_source")
            or ""
        )
        result[identifiant] = delai_pour_source(source)
    return result


def marquer_scelle(
    etat: Mapping[str, Any],
    *,
    sceau_verifie: bool,
    maintenant: datetime | None = None,
) -> dict[str, Any]:
    """Retourne une copie de l'etat avec ``statut: scelle`` si le sceau est OK.

    Un sceau non verifie ne produit jamais ``scelle`` : l'etat est conserve et
    un motif est ajoute. La fonction ne touche pas au fichier d'origine.
    """
    result = dict(etat)
    if sceau_verifie is not True:
        result["statut"] = etat.get("statut") or "en_cours"
        result["scelle_verifie"] = False
        result["motif_statut"] = "sceau_non_verifie"
        return result
    result["statut"] = "scelle"
    result["scelle_verifie"] = True
    result["scelle_utc"] = (maintenant or datetime.now(timezone.utc)).isoformat()
    result.pop("motif_statut", None)
    return result
