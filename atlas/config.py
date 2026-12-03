"""Configuration centrale du projet.

Aucune valeur secrete n'est stockee dans ce fichier : uniquement des noms de
variables d'environnement, resolues a l'execution.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
REPORTS_DIR = PROJECT_ROOT / "reports"
LOGS_DIR = PROJECT_ROOT / "logs"
BACKUP_DIR = PROJECT_ROOT / "backups"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
OUTBOX_DIR = DATA_DIR / "discord_outbox"
CONFIG_DIR = PROJECT_ROOT / "config"
DOCS_DIR = PROJECT_ROOT / "docs"

#: Debut strict du perimetre : Spoutnik 1.
SPACE_AGE_START = "1957-10-04"

#: Salons Discord prevus par le cahier des charges, avec la variable
#: d'environnement qui porte le webhook correspondant.
DISCORD_CHANNELS: dict[str, str] = {
    "lancements": "DISCORD_WEBHOOK_LANCEMENTS",
    "missions": "DISCORD_WEBHOOK_MISSIONS",
    "evenements-scientifiques": "DISCORD_WEBHOOK_EVENEMENTS_SCIENTIFIQUES",
    "modifications-calendrier": "DISCORD_WEBHOOK_MODIFICATIONS_CALENDRIER",
    "missions-historiques": "DISCORD_WEBHOOK_MISSIONS_HISTORIQUES",
    "objets-spatiaux": "DISCORD_WEBHOOK_OBJETS_SPATIAUX",
    "alertes-systeme": "DISCORD_WEBHOOK_ALERTES_SYSTEME",
    "rapports": "DISCORD_WEBHOOK_RAPPORTS",
}

#: Rappels relatifs a un evenement date (en jours avant, puis heures).
REMINDER_OFFSETS: tuple[tuple[str, int], ...] = (
    ("J-90", 90 * 24),
    ("J-30", 30 * 24),
    ("J-14", 14 * 24),
    ("J-7", 7 * 24),
    ("J-2", 2 * 24),
    ("J-1", 24),
    ("H-1", 1),
)

#: Niveaux de source du cahier des charges (section 13).
SOURCE_LEVELS = {
    "A": "Source primaire officielle (agence, operateur, registre intergouvernemental)",
    "B": "Archive institutionnelle ou publication scientifique",
    "C": "Source independante specialisee, recoupee",
    "D": "Information provisoire ou non verifiee",
}

#: Statuts de mission autorises.
MISSION_STATUSES = (
    "proposee",
    "annoncee",
    "selectionnee",
    "approuvee",
    "financee",
    "en-developpement",
    "en-attente-de-lancement",
    "en-vol",
    "en-cours",
    "prolongee",
    "terminee",
    "echec",
    "echec-partiel",
    "annulee",
    "abandonnee",
    "reportee",
    "inconnu",
)

#: Nature d'un enregistrement de la table ``launches``. Un tir orbital et un
#: essai au sol ne sont jamais additionnes dans les statistiques de lancement.
LAUNCH_TYPES = {
    "tir-orbital": "Tir destine a placer une charge utile en orbite ou sur une trajectoire spatiale",
    "tir-suborbital": "Tir suborbital documente, sans mise en orbite",
    "essai-au-sol": "Essai statique au sol, sans tir effectif",
    "autre-preparatoire": "Autre evenement preparatoire documente, sans tir orbital",
}

#: Statut de reexamen d'une alerte de similarite. Il est distinct du statut
#: technique ``ouverte/resolue/neutralisee`` : une neutralisation par regle
#: n'est jamais presentee comme une verification documentaire.
ANOMALY_REVIEW_STATUSES = (
    "doublon_confirme",
    "distinct_confirme",
    "neutralise_par_regle",
    "a_reexaminer",
)
ANOMALY_REVIEW_STATUS_LABELS = {
    "doublon_confirme": "Doublon confirme",
    "distinct_confirme": "Missions distinctes confirmees",
    "neutralise_par_regle": "Neutralise par une regle (non verifie)",
    "a_reexaminer": "A reexaminer (preuves insuffisantes)",
}
ANOMALY_REVIEW_METHODS = (
    "reexamen-sur-pieces",
    "regle-algorithmique",
    "non-verifiable",
)
#: Un statut terminal ne doit pas etre rouvert par une nouvelle passe de la
#: detection automatique : la decision a ete prise sur pieces.
ANOMALY_REVIEW_TERMINAL = ("doublon_confirme", "distinct_confirme", "neutralise_par_regle")

#: Motifs explicites d'absence d'objet spatial. Une absence n'est jamais une erreur.
OBJECT_ABSENCE_REASONS = {
    "annulee-avant-construction": "Mission annulee avant construction d'un objet",
    "annulee-apres-construction": "Mission annulee apres construction, sans objet en orbite",
    "materiel-reaffecte": "Materiel construit puis reaffecte a une autre mission",
    "jamais-atteint-phase-lancement": "Mission jamais parvenue a la phase de lancement",
    "objet-non-identifie": "Objet probable mais non identifie dans les sources",
    "non-documente": "Absence constatee, motif non documente",
}

#: Types de dates historisees. `annonce-initiale` renseigne announced_at ;
#: `previsionnelle` et `report` renseignent launch_planned_at.
MISSION_DATE_KINDS = ("annonce-initiale", "previsionnelle", "report", "date-reelle")

#: Statut d'une ligne de prevision. Une prevision n'est jamais une realisation.
MISSION_FORECAST_STATUSES = (
    "annoncee",
    "previsionnelle",
    "confirmee",
    "reportee",
    "realisee",
    "annulee",
    "inconnue",
)

#: Precisions autorisees pour une date. La valeur stockee peut etre le premier
#: jour du mois ou de l'annee : l'affichage doit respecter la precision.
DATE_PRECISIONS = ("heure", "minute", "seconde", "jour", "mois", "annee", "inconnue")

#: Qualifications de date (section 5).
DATE_QUALIFIERS = (
    "confirmee",
    "annoncee-officiellement",
    "previsionnelle",
    "fenetre-de-lancement",
    "indicative",
    "historique-verifiee",
    "inconnue",
    "contradictoire",
)

#: Etapes d'un objectif : ne jamais confondre l'intention et le resultat.
OBJECTIVE_STAGES = ("initial", "revise", "atteint")
OBJECTIVE_TYPES = ("principal", "secondaire", "question-scientifique")

#: Types d'instruments et statuts documentaires.
INSTRUMENT_TYPES = (
    "camera",
    "spectrometre",
    "spectrographe",
    "photometre",
    "radar",
    "magnetometre",
    "radiometre",
    "analyseur-particules",
    "altimetre-laser",
    "interferometre",
    "microscope",
    "sismometre",
    "experience-sol",
    "equipement",
    "ensemble",
    "systeme-deploiement",
    "charge-utile",
    "sous-systeme",
    "vehicule-spatial",
    "demonstrateur-technologique",
    "plateforme",
    "autre",
)
INSTRUMENT_STATUSES = (
    "confirme", "selectionne", "propose", "annule", "retire", "inactif",
    "hors-service", "inconnu",
)

#: Taxonomie de charge utile. Elle est volontairement plus large que le type
#: physique afin de ne pas confondre un instrument, un ensemble et un support.
INSTRUMENT_CLASSES = (
    "instrument-scientifique",
    "ensemble-experiences",
    "charge-utile",
    "sous-systeme",
    "equipement",
    "plateforme",
    "vehicule-spatial",
    "systeme-deploiement",
    "demonstrateur-technologique",
)
INSTRUMENT_CLASS_LABELS = {
    "instrument-scientifique": "Instrument scientifique",
    "ensemble-experiences": "Ensemble d'experiences",
    "charge-utile": "Charge utile",
    "sous-systeme": "Sous-systeme",
    "equipement": "Equipement",
    "plateforme": "Plateforme",
    "vehicule-spatial": "Vehicule spatial",
    "systeme-deploiement": "Systeme de deploiement",
    "demonstrateur-technologique": "Demonstrateur technologique",
}

#: Types de liens documentaires. Un lien secondaire n'est jamais marque officiel.
LINK_TYPES = (
    "site-officiel",
    "fiche-agence",
    "page-programme",
    "page-instruments",
    "publication",
    "resultats",
    "donnees",
    "archive",
    "documentation",
)

#: Entites pouvant porter un lien externe.
LINK_ENTITY_TYPES = ("mission", "programme", "organisation", "instrument", "space_object")

#: Types d'objets spatiaux distincts des missions.
OBJECT_TYPES = (
    "satellite",
    "sonde",
    "vaisseau-habite",
    "module",
    "station",
    "atterrisseur",
    "rover",
    "etage-de-lanceur",
    "cubesat",
    "charge-utile",
    "debris-catalogue",
    "telescope",
    "instrument",
    "autre",
)


def load_dotenv(path: Path | None = None) -> None:
    """Charge un fichier .env minimal, sans ecraser l'environnement existant.

    Implementation volontairement sans dependance (python-dotenv non requis).
    Les lignes vides et commentaires sont ignores ; les secrets ne sont jamais
    affiches ni journalises.
    """
    env_path = path or (PROJECT_ROOT / ".env")
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    db_path: Path
    data_dir: Path
    ll2_base_url: str
    ll2_token: str | None
    discord_dry_run: bool
    discord_webhooks: dict[str, str] = field(default_factory=dict)
    discord_default_webhook: str | None = None


def get_settings() -> Settings:
    load_dotenv()
    db_path = Path(os.environ.get("ATLAS_DB_PATH") or (DATA_DIR / "atlas.db"))
    data_dir = Path(os.environ.get("ATLAS_DATA_DIR") or DATA_DIR)
    webhooks = {}
    for channel, env_name in DISCORD_CHANNELS.items():
        value = os.environ.get(env_name, "").strip()
        if value:
            webhooks[channel] = value
    dry = os.environ.get("ATLAS_DISCORD_DRY_RUN", "1").strip().lower()
    return Settings(
        db_path=db_path,
        data_dir=data_dir,
        ll2_base_url=os.environ.get("LL2_BASE_URL", "https://ll.thespacedevs.com/2.3.0").rstrip("/"),
        ll2_token=os.environ.get("LL2_API_TOKEN") or None,
        discord_dry_run=dry not in {"0", "false", "no"},
        discord_webhooks=webhooks,
        discord_default_webhook=os.environ.get("DISCORD_WEBHOOK_DEFAULT", "").strip() or None,
    )


def ensure_directories() -> None:
    for directory in (DATA_DIR, REPORTS_DIR, LOGS_DIR, BACKUP_DIR, SNAPSHOT_DIR, OUTBOX_DIR):
        directory.mkdir(parents=True, exist_ok=True)
