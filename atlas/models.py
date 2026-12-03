"""Modele relationnel de l'Atlas.

Principes structurants (cahier des charges, sections 3 a 7) :

* ``Mission`` = intention / programme d'activite ; ``SpaceObject`` = objet
  physique ; ``Launch`` = tir ; ``Event`` = etape datee. Ces quatre notions
  restent separees et reliees explicitement.
* Aucune date n'est ecrasee : ``EventDateHistory`` conserve les anciennes
  valeurs, ``ChangeLog`` journalise toute modification.
* Chaque donnee importante est reliee a une ``Source`` via ``Citation``.
  Une entite sans citation est signalee par l'audit, jamais inventee.
* Les nouvelles missions detectees passent par ``Candidate`` (file de
  validation) et ne deviennent jamais des missions automatiquement.

Tous les instants sont stockes en UTC (naifs) ; la precision et la
qualification de la date sont portees par des colonnes dediees.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


class Base(DeclarativeBase):
    pass


#: Marqueur TEXT explicite, partage avec ``atlas.plan_apply.DATE_INCONNUE``.
#: Il n'est jamais converti en date : une date absente reste absente.
DATE_INCONNUE = "date_inconnue"


class DateInconnue(str):
    """Valeur TEXT ``date_inconnue`` lisible comme une date par les lecteurs."""

    def isoformat(self, *_args, **_kwargs) -> str:  # noqa: D401 - compatibilite
        return str(self)


class DateOuDatetime(TypeDecorator):
    """Colonne ``DATE`` acceptant un instant documente, sans migration.

    Le schema Atlas declare ``missions.launch_actual_at`` en ``DATE`` ; certains
    plans documentent toutefois une heure de lancement a la seconde. Le type
    conserve alors la valeur TEXT complete et la restitue en ``datetime``,
    tandis qu'une valeur purement journaliere reste une ``date``. Aucune valeur
    n'est inventee et aucune migration n'est necessaire.
    """

    impl = Date
    cache_ok = True

    def bind_processor(self, dialect):
        def process(value):
            if value is None:
                return None
            if isinstance(value, datetime):
                return value.isoformat(sep=" ")
            if isinstance(value, date):
                return value.isoformat()
            return str(value)

        return process

    def result_processor(self, dialect, coltype):
        def process(value):
            if value is None:
                return None
            text = str(value)
            if len(text) == 10:
                return date.fromisoformat(text)
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed

        return process


class DateTimeOuInconnue(TypeDecorator):
    """Colonne ``DATETIME`` acceptant le marqueur ``date_inconnue``.

    Le schema impose ``NOT NULL`` sur les dates de consultation et de capture.
    Le marqueur est donc conserve tel quel en SQLite et restitue comme
    ``DateInconnue`` (une chaine avec ``isoformat``), sans fabriquer d'instant.
    """

    impl = DateTime
    cache_ok = True

    def bind_processor(self, dialect):
        def process(value):
            if value is None:
                return None
            if isinstance(value, DateInconnue):
                return str(value)
            if isinstance(value, datetime):
                return value.isoformat(sep=" ")
            return str(value)

        return process

    def result_processor(self, dialect, coltype):
        def process(value):
            if value is None:
                return None
            if value == DATE_INCONNUE:
                return DateInconnue(DATE_INCONNUE)
            if isinstance(value, datetime):
                return value
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed

        return process


def _utcnow() -> datetime:
    return datetime.utcnow().replace(microsecond=0)


class Country(Base):
    __tablename__ = "countries"

    id: Mapped[int] = mapped_column(primary_key=True)
    iso2: Mapped[str] = mapped_column(String(3), unique=True)
    name_fr: Mapped[str] = mapped_column(String(120))
    name_en: Mapped[str | None] = mapped_column(String(120))
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str | None] = mapped_column(Text)

    organisations: Mapped[list["Organisation"]] = relationship(back_populates="country")


class Organisation(Base):
    """Agence, entreprise, universite, laboratoire ou registre."""

    __tablename__ = "organisations"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(160), unique=True)
    name: Mapped[str] = mapped_column(String(240))
    name_fr: Mapped[str | None] = mapped_column(String(240))
    acronym: Mapped[str | None] = mapped_column(String(40))
    org_type: Mapped[str] = mapped_column(String(40), default="agence")
    country_id: Mapped[int | None] = mapped_column(ForeignKey("countries.id"))
    founded_year: Mapped[int | None] = mapped_column(Integer)
    website: Mapped[str | None] = mapped_column(String(400))
    description: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    note: Mapped[str | None] = mapped_column(Text)

    country: Mapped[Country | None] = relationship(back_populates="organisations")


class Destination(Base):
    """Corps celeste, orbite ou milieu d'operation."""

    __tablename__ = "destinations"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    body_type: Mapped[str] = mapped_column(String(40), default="corps-celeste")
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("destinations.id"))


class Programme(Base):
    __tablename__ = "programmes"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(160), unique=True)
    name: Mapped[str] = mapped_column(String(240))
    name_fr: Mapped[str | None] = mapped_column(String(240))
    organisation_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    category: Mapped[str | None] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(String(40))
    start_year: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("programmes.id"))

    organisation: Mapped[Organisation | None] = relationship()
    missions: Mapped[list["Mission"]] = relationship(back_populates="programme")


class Mission(Base):
    """Catalogue A : mission ou programme d'activite spatiale."""

    __tablename__ = "missions"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(160), unique=True)
    name: Mapped[str] = mapped_column(String(240))
    official_name: Mapped[str | None] = mapped_column(String(240))
    acronym: Mapped[str | None] = mapped_column(String(60))
    aliases_json: Mapped[str | None] = mapped_column(Text)

    programme_id: Mapped[int | None] = mapped_column(ForeignKey("programmes.id"))
    lead_organisation_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    destination_id: Mapped[int | None] = mapped_column(ForeignKey("destinations.id"))

    category: Mapped[str | None] = mapped_column(String(80))
    subcategory: Mapped[str | None] = mapped_column(String(80))
    mission_type: Mapped[str | None] = mapped_column(String(80))

    description: Mapped[str | None] = mapped_column(Text)
    objectives_primary: Mapped[str | None] = mapped_column(Text)
    objectives_secondary: Mapped[str | None] = mapped_column(Text)
    science_questions: Mapped[str | None] = mapped_column(Text)
    operations_summary: Mapped[str | None] = mapped_column(Text)
    architecture_summary: Mapped[str | None] = mapped_column(Text)
    expected_results: Mapped[str | None] = mapped_column(Text)
    results: Mapped[str | None] = mapped_column(Text)
    information_gaps: Mapped[str | None] = mapped_column(Text)

    # Distinction explicite des etapes d'un projet spatial (section 2).
    status: Mapped[str] = mapped_column(String(40), default="inconnu")
    outcome: Mapped[str | None] = mapped_column(String(40))
    phase: Mapped[str | None] = mapped_column(String(60))
    confidence: Mapped[str] = mapped_column(String(1), default="D")

    # Une mission peut legitimement n'avoir aucun objet spatial. Le motif est
    # explicite pour distinguer annulation avant/apres construction, materiel
    # reaffecte et mission jamais arrivee au lancement. L'absence n'est jamais
    # une erreur bloquante : l'audit la classe en information.
    object_absence_reason: Mapped[str | None] = mapped_column(String(60))
    object_absence_note: Mapped[str | None] = mapped_column(Text)

    announced_at: Mapped[date | None] = mapped_column(Date)
    approved_at: Mapped[date | None] = mapped_column(Date)
    funded_at: Mapped[date | None] = mapped_column(Date)
    development_start_at: Mapped[date | None] = mapped_column(Date)
    launch_planned_at: Mapped[date | None] = mapped_column(Date)
    launch_actual_at: Mapped[date | datetime | None] = mapped_column(DateOuDatetime())
    end_planned_at: Mapped[date | None] = mapped_column(Date)
    end_actual_at: Mapped[date | None] = mapped_column(Date)

    # La date stockee est une valeur canonique (premier jour du mois ou de
    # l'annee si la source ne donne pas le jour). La precision interdit de la
    # presenter comme une date journaliere certaine.
    launch_planned_precision: Mapped[str] = mapped_column(String(20), default="jour")
    launch_actual_precision: Mapped[str] = mapped_column(String(20), default="jour")
    end_planned_precision: Mapped[str] = mapped_column(String(20), default="jour")
    end_actual_precision: Mapped[str] = mapped_column(String(20), default="jour")

    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)
    notes: Mapped[str | None] = mapped_column(Text)

    programme: Mapped[Programme | None] = relationship(back_populates="missions")
    lead_organisation: Mapped[Organisation | None] = relationship(
        foreign_keys=[lead_organisation_id]
    )
    destination: Mapped[Destination | None] = relationship()
    events: Mapped[list["Event"]] = relationship(
        back_populates="mission", order_by="Event.actual_datetime_utc"
    )
    launches: Mapped[list["Launch"]] = relationship(back_populates="mission")
    object_links: Mapped[list["ObjectMission"]] = relationship(back_populates="mission")
    objectives: Mapped[list["MissionObjective"]] = relationship(
        back_populates="mission", cascade="all, delete-orphan"
    )
    instrument_links: Mapped[list["MissionInstrument"]] = relationship(
        back_populates="mission", cascade="all, delete-orphan"
    )


class MissionOrganisation(Base):
    """Partenariats : une mission peut avoir plusieurs organisations."""

    __tablename__ = "mission_organisations"
    __table_args__ = (UniqueConstraint("mission_id", "organisation_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int] = mapped_column(ForeignKey("missions.id", ondelete="CASCADE"))
    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    role: Mapped[str] = mapped_column(String(40), default="partenaire")
    note: Mapped[str | None] = mapped_column(Text)

    mission: Mapped[Mission] = relationship()
    organisation: Mapped[Organisation] = relationship()


class MissionObjective(Base):
    """Objectif initial, revise ou atteint, avec sa source propre."""

    __tablename__ = "mission_objectives"
    __table_args__ = (
        UniqueConstraint("mission_id", "stage", "objective_type", "description"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int] = mapped_column(
        ForeignKey("missions.id", ondelete="CASCADE"), index=True
    )
    objective_type: Mapped[str] = mapped_column(String(40), default="principal")
    stage: Mapped[str] = mapped_column(String(20), default="initial")
    description: Mapped[str] = mapped_column(Text)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    confidence: Mapped[str] = mapped_column(String(1), default="C")
    note: Mapped[str | None] = mapped_column(Text)

    mission: Mapped[Mission] = relationship(back_populates="objectives")
    source: Mapped["Source | None"] = relationship()


class Instrument(Base):
    """Instrument ou equipement scientifique identifiable.

    L'instrument est un catalogue distinct de la mission et de l'objet qui le
    transporte. Le lien ``MissionInstrument`` porte le role sur la mission.
    """

    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(180), unique=True)
    name: Mapped[str] = mapped_column(String(240))
    acronym: Mapped[str | None] = mapped_column(String(60))
    instrument_type: Mapped[str] = mapped_column(String(60), default="autre")
    # Taxonomie de charge utile, distincte du type physique de l'instrument.
    # Ex. : un ensemble d'experiences n'est pas un instrument de mesure.
    component_class: Mapped[str] = mapped_column(
        String(50), default="instrument-scientifique"
    )
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id"))
    principle: Mapped[str | None] = mapped_column(Text)
    measurement: Mapped[str | None] = mapped_column(Text)
    science_objective: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40), default="inconnu")
    primary_source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    confidence: Mapped[str] = mapped_column(String(1), default="C")
    notes: Mapped[str | None] = mapped_column(Text)

    primary_source: Mapped["Source | None"] = relationship()
    parent: Mapped["Instrument | None"] = relationship(
        remote_side="Instrument.id", back_populates="children"
    )
    children: Mapped[list["Instrument"]] = relationship(back_populates="parent")
    mission_links: Mapped[list["MissionInstrument"]] = relationship(
        back_populates="instrument", cascade="all, delete-orphan"
    )


class MissionInstrument(Base):
    """Presence documentee d'un instrument sur une mission et une plateforme."""

    __tablename__ = "mission_instruments"
    __table_args__ = (UniqueConstraint("mission_id", "instrument_id", "space_object_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int] = mapped_column(
        ForeignKey("missions.id", ondelete="CASCADE"), index=True
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    space_object_id: Mapped[int | None] = mapped_column(ForeignKey("space_objects.id"))
    role: Mapped[str | None] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(Text)

    mission: Mapped[Mission] = relationship(back_populates="instrument_links")
    instrument: Mapped[Instrument] = relationship(back_populates="mission_links")
    space_object: Mapped["SpaceObject | None"] = relationship()


class InstrumentOrganisation(Base):
    """Developpement, fourniture ou financement d'un instrument par une organisation."""

    __tablename__ = "instrument_organisations"
    __table_args__ = (UniqueConstraint("instrument_id", "organisation_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True
    )
    organisation_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    role: Mapped[str] = mapped_column(String(40), default="developpement")
    note: Mapped[str | None] = mapped_column(Text)

    instrument: Mapped[Instrument] = relationship()
    organisation: Mapped[Organisation] = relationship()


class ExternalLink(Base):
    """Lien documentaire polymorphe, sans confondre source secondaire et officielle."""

    __tablename__ = "external_links"
    __table_args__ = (UniqueConstraint("entity_type", "entity_id", "url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(40), index=True)
    entity_id: Mapped[int] = mapped_column(Integer, index=True)
    url: Mapped[str] = mapped_column(String(600))
    title: Mapped[str] = mapped_column(String(300))
    link_type: Mapped[str] = mapped_column(String(40), default="documentation")
    publisher: Mapped[str | None] = mapped_column(String(200))
    is_official: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    http_status: Mapped[int | None] = mapped_column(Integer)
    verification_result: Mapped[str | None] = mapped_column(String(50))
    relevance: Mapped[str | None] = mapped_column(String(30))
    final_url: Mapped[str | None] = mapped_column(String(600))
    content_type: Mapped[str | None] = mapped_column(String(120))
    is_pdf: Mapped[bool] = mapped_column(Boolean, default=False)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    notes: Mapped[str | None] = mapped_column(Text)

    source: Mapped["Source | None"] = relationship()


class ExternalLinkCheck(Base):
    """Historique append-only des controles HTTP d'un lien externe."""

    __tablename__ = "external_link_checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    link_id: Mapped[int] = mapped_column(
        ForeignKey("external_links.id", ondelete="CASCADE"), index=True
    )
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    http_status: Mapped[int | None] = mapped_column(Integer)
    result: Mapped[str] = mapped_column(String(50))
    relevance: Mapped[str | None] = mapped_column(String(30))
    final_url: Mapped[str | None] = mapped_column(String(600))
    content_type: Mapped[str | None] = mapped_column(String(120))
    is_pdf: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str | None] = mapped_column(Text)

    link: Mapped[ExternalLink] = relationship()


class MissionStatusHistory(Base):
    """Historique append-only des changements de statut d'une mission.

    Permet de distinguer une annulation d'un echec et de conserver la raison
    documentee, meme si le statut courant change plusieurs fois.
    """

    __tablename__ = "mission_status_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int] = mapped_column(
        ForeignKey("missions.id", ondelete="CASCADE"), index=True
    )
    old_status: Mapped[str | None] = mapped_column(String(40))
    new_status: Mapped[str] = mapped_column(String(40))
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    reason: Mapped[str | None] = mapped_column(Text)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    confidence: Mapped[str] = mapped_column(String(1), default="C")

    mission: Mapped[Mission] = relationship()
    source: Mapped["Source | None"] = relationship()


class MissionLaunchDateHistory(Base):
    """Dates de lancement previsionnelles successives, avec leur source.

    Une nouvelle valeur ne remplace jamais l'ancienne : l'ancienne ligne est
    marquee ``superseded_at`` et une nouvelle ligne est ajoutee.
    """

    __tablename__ = "mission_launch_date_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int] = mapped_column(
        ForeignKey("missions.id", ondelete="CASCADE"), index=True
    )
    planned_date: Mapped[date | None] = mapped_column(Date)
    date_precision: Mapped[str] = mapped_column(String(20), default="jour")
    status: Mapped[str] = mapped_column(String(40), default="previsionnelle")
    date_qualifier: Mapped[str] = mapped_column(String(40), default="previsionnelle")
    date_kind: Mapped[str] = mapped_column(String(40), default="previsionnelle")
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    published_at: Mapped[date | None] = mapped_column(Date)
    confidence: Mapped[str] = mapped_column(String(1), default="C")
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime)
    reason: Mapped[str | None] = mapped_column(Text)

    mission: Mapped[Mission] = relationship()
    source: Mapped["Source | None"] = relationship()


class MissionPhase(Base):
    """Phase documentee d'une mission (conception, developpement, etc.).

    Les dates absentes restent nulles : le Gantt n'invente aucune position.
    """

    __tablename__ = "mission_phases"
    __table_args__ = (UniqueConstraint("mission_id", "phase", "start_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int] = mapped_column(
        ForeignKey("missions.id", ondelete="CASCADE"), index=True
    )
    phase: Mapped[str] = mapped_column(String(40))
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    note: Mapped[str | None] = mapped_column(Text)

    mission: Mapped[Mission] = relationship()
    source: Mapped["Source | None"] = relationship()


class Launch(Base):
    """Tir d'un lanceur : peut emporter plusieurs objets, pour une ou plusieurs missions."""

    __tablename__ = "launches"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(200), unique=True)
    name: Mapped[str] = mapped_column(String(240))
    designator: Mapped[str | None] = mapped_column(String(40), index=True)
    external_id: Mapped[str | None] = mapped_column(String(120), index=True)

    provider_organisation_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("missions.id"))

    vehicle: Mapped[str | None] = mapped_column(String(120))
    vehicle_family: Mapped[str | None] = mapped_column(String(80))
    pad: Mapped[str | None] = mapped_column(String(160))
    site: Mapped[str | None] = mapped_column(String(200))
    site_country_id: Mapped[int | None] = mapped_column(ForeignKey("countries.id"))

    launch_datetime_utc: Mapped[datetime | None] = mapped_column(DateTime)
    date_precision: Mapped[str] = mapped_column(String(20), default="jour")
    date_qualifier: Mapped[str] = mapped_column(String(40), default="historique-verifiee")
    window_start_utc: Mapped[datetime | None] = mapped_column(DateTime)
    window_end_utc: Mapped[datetime | None] = mapped_column(DateTime)

    status: Mapped[str] = mapped_column(String(40), default="inconnu")
    #: Nature de l'enregistrement : tir orbital, essai au sol ou autre
    #: preparatoire. Ce champ est distinct de ``status`` (issue du tir) et
    #: permet de ne jamais compter un essai statique comme un lancement.
    launch_type: Mapped[str] = mapped_column(String(40), default="tir-orbital")
    outcome: Mapped[str | None] = mapped_column(String(40))
    confidence: Mapped[str] = mapped_column(String(1), default="D")
    notes: Mapped[str | None] = mapped_column(Text)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime)

    mission: Mapped[Mission | None] = relationship(back_populates="launches")
    provider: Mapped[Organisation | None] = relationship()
    objects: Mapped[list["SpaceObject"]] = relationship(back_populates="launch")


class SpaceObject(Base):
    """Catalogue B : objet spatial publiquement identifiable."""

    __tablename__ = "space_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(200), unique=True)
    name: Mapped[str] = mapped_column(String(240))
    object_type: Mapped[str] = mapped_column(String(40), default="satellite")
    cospar_id: Mapped[str | None] = mapped_column(String(40), index=True)
    norad_id: Mapped[str | None] = mapped_column(String(20), index=True)
    intl_designator: Mapped[str | None] = mapped_column(String(40))

    launch_id: Mapped[int | None] = mapped_column(ForeignKey("launches.id"))
    operator_organisation_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    manufacturer_organisation_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("missions.id"))

    mass_kg: Mapped[float | None] = mapped_column(Float)
    dimensions: Mapped[str | None] = mapped_column(String(200))
    orbit_class: Mapped[str | None] = mapped_column(String(60))
    orbit_details: Mapped[str | None] = mapped_column(String(240))
    status: Mapped[str | None] = mapped_column(String(60))
    launch_date: Mapped[date | None] = mapped_column(Date)
    decay_date: Mapped[date | None] = mapped_column(Date)
    confidence: Mapped[str] = mapped_column(String(1), default="D")
    notes: Mapped[str | None] = mapped_column(Text)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime)

    launch: Mapped[Launch | None] = relationship(back_populates="objects")
    mission: Mapped[Mission | None] = relationship()
    operator: Mapped[Organisation | None] = relationship(
        foreign_keys=[operator_organisation_id]
    )
    manufacturer: Mapped[Organisation | None] = relationship(
        foreign_keys=[manufacturer_organisation_id]
    )
    mission_links: Mapped[list["ObjectMission"]] = relationship(back_populates="space_object")


class ObjectMission(Base):
    """Lien explicite objet <-> mission (un objet peut servir plusieurs missions)."""

    __tablename__ = "object_missions"
    __table_args__ = (UniqueConstraint("object_id", "mission_id", "role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    object_id: Mapped[int] = mapped_column(ForeignKey("space_objects.id", ondelete="CASCADE"))
    mission_id: Mapped[int] = mapped_column(ForeignKey("missions.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(40), default="principal")

    space_object: Mapped[SpaceObject] = relationship(back_populates="mission_links")
    mission: Mapped[Mission] = relationship(back_populates="object_links")


class Event(Base):
    """Etape datee d'une mission, d'un objet ou d'un lancement."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("missions.id"))
    object_id: Mapped[int | None] = mapped_column(ForeignKey("space_objects.id"))
    launch_id: Mapped[int | None] = mapped_column(ForeignKey("launches.id"))

    event_type: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(240))
    description: Mapped[str | None] = mapped_column(Text)
    importance: Mapped[str] = mapped_column(String(20), default="normale")

    planned_date_original: Mapped[date | None] = mapped_column(Date)
    planned_date_current: Mapped[date | None] = mapped_column(Date)
    actual_datetime_utc: Mapped[datetime | None] = mapped_column(DateTime)
    timezone: Mapped[str | None] = mapped_column(String(60))
    date_precision: Mapped[str] = mapped_column(String(20), default="jour")
    date_qualifier: Mapped[str] = mapped_column(String(40), default="inconnue")
    confirmation_status: Mapped[str] = mapped_column(String(40), default="non-confirme")

    primary_source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    published_at: Mapped[date | None] = mapped_column(Date)
    collected_at: Mapped[datetime | None] = mapped_column(DateTime, default=_utcnow)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    notes: Mapped[str | None] = mapped_column(Text)
    #: Evenement canonique lorsque plusieurs libelles decrivent le meme fait.
    #: Le pointeur ne supprime aucun evenement et ne remplace pas son historique.
    canonical_event_id: Mapped[int | None] = mapped_column(Integer, index=True)

    mission: Mapped[Mission | None] = relationship(back_populates="events")
    primary_source: Mapped["Source | None"] = relationship()

    @property
    def effective_datetime(self) -> datetime | None:
        """Date utilisee pour le calendrier et les rappels (reelle sinon prevue)."""
        if self.actual_datetime_utc:
            return self.actual_datetime_utc
        if self.planned_date_current:
            return datetime.combine(self.planned_date_current, datetime.min.time())
        return None


class EventDateHistory(Base):
    """Historique des changements de date : aucune valeur n'est ecrasee."""

    __tablename__ = "event_date_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    field_name: Mapped[str] = mapped_column(String(60))
    old_value: Mapped[str | None] = mapped_column(String(80))
    new_value: Mapped[str | None] = mapped_column(String(80))
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    confidence: Mapped[str] = mapped_column(String(1), default="D")
    reason: Mapped[str | None] = mapped_column(Text)

    event: Mapped[Event] = relationship()


class Source(Base):
    """Registre documentaire : une entree par source interrogeable."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(160), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    organisation: Mapped[str | None] = mapped_column(String(200))
    organisation_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    url: Mapped[str] = mapped_column(String(600))
    source_type: Mapped[str] = mapped_column(String(40), default="html")
    level: Mapped[str] = mapped_column(String(1), default="C")
    temporal_coverage: Mapped[str | None] = mapped_column(String(200))
    access_method: Mapped[str | None] = mapped_column(String(200))
    update_frequency: Mapped[str | None] = mapped_column(String(80))
    reliability_note: Mapped[str | None] = mapped_column(Text)
    limitations: Mapped[str | None] = mapped_column(Text)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_http_status: Mapped[int | None] = mapped_column(Integer)
    last_check_note: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    citations: Mapped[list["Citation"]] = relationship(back_populates="source")


class Citation(Base):
    """Tracabilite : quelle source justifie quel champ de quelle entite."""

    __tablename__ = "citations"
    __table_args__ = (
        UniqueConstraint("entity_type", "entity_id", "field_name", "source_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[int] = mapped_column(Integer)
    field_name: Mapped[str] = mapped_column(String(60), default="*")
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    note: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(1), default="C")
    retrieved_at: Mapped[datetime | DateInconnue] = mapped_column(
        DateTimeOuInconnue(), default=_utcnow
    )

    source: Mapped[Source] = relationship(back_populates="citations")

    __mapper_args__ = {"confirm_deleted_rows": False}


class ChangeLog(Base):
    """Journal des modifications (valeurs ancienne et nouvelle conservees)."""

    __tablename__ = "change_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[int] = mapped_column(Integer)
    field_name: Mapped[str] = mapped_column(String(60))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    change_type: Mapped[str] = mapped_column(String(40), default="modification")
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    confidence: Mapped[str] = mapped_column(String(1), default="D")
    applied_by: Mapped[str] = mapped_column(String(80), default="system")
    review_status: Mapped[str] = mapped_column(String(40), default="a-valider")
    note: Mapped[str | None] = mapped_column(Text)

    source: Mapped[Source | None] = relationship()


class Anomaly(Base):
    """Anomalie d'integrite ou de couverture, avec priorite et statut."""

    __tablename__ = "anomalies"

    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(40), unique=True)
    kind: Mapped[str] = mapped_column(String(60), index=True)
    priority: Mapped[str] = mapped_column(String(10), default="moyenne")
    entity_type: Mapped[str | None] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    #: Seconde entite concernee (paire de similarite), pour ne pas dependre
    #: du seul titre pour retrouver l'autre fiche.
    related_entity_id: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[str | None] = mapped_column(Text)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    status: Mapped[str] = mapped_column(String(30), default="ouverte")
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    last_analyzed_at: Mapped[datetime | None] = mapped_column(DateTime)
    resolution_note: Mapped[str | None] = mapped_column(Text)
    #: Reexamen individuel d'une alerte de similarite. Ces colonnes sont
    #: nullables : les anomalies d'integrite ne sont pas concernees.
    review_status: Mapped[str | None] = mapped_column(String(40))
    review_method: Mapped[str | None] = mapped_column(String(60))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    reviewed_by: Mapped[str | None] = mapped_column(String(80))
    review_note: Mapped[str | None] = mapped_column(Text)
    review_evidence_json: Mapped[str | None] = mapped_column(Text)


class AnomalyReview(Base):
    """Historique append-only du reexamen d'une alerte.

    L'ancien statut et l'ancienne justification sont conserves tels quels :
    une correction ne reecrit jamais l'historique de la decision.
    """

    __tablename__ = "anomaly_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    anomaly_id: Mapped[int] = mapped_column(
        ForeignKey("anomalies.id", ondelete="CASCADE"), index=True
    )
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    reviewed_by: Mapped[str] = mapped_column(String(80), default="revue-humaine")
    review_status: Mapped[str] = mapped_column(String(40))
    review_method: Mapped[str] = mapped_column(String(60))
    previous_status: Mapped[str | None] = mapped_column(String(30))
    new_status: Mapped[str | None] = mapped_column(String(30))
    previous_resolution_note: Mapped[str | None] = mapped_column(Text)
    new_resolution_note: Mapped[str | None] = mapped_column(Text)
    justification: Mapped[str | None] = mapped_column(Text)
    evidence_json: Mapped[str | None] = mapped_column(Text)

    anomaly: Mapped["Anomaly"] = relationship()


class Candidate(Base):
    """File de validation : une annonce ne cree jamais une mission directement."""

    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(40), unique=True)
    kind: Mapped[str] = mapped_column(String(40), default="mission")
    name: Mapped[str] = mapped_column(String(300))
    payload_json: Mapped[str | None] = mapped_column(Text)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    external_ref: Mapped[str | None] = mapped_column(String(300))
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    status: Mapped[str] = mapped_column(String(30), default="en-attente")
    review_note: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)

    source: Mapped[Source | None] = relationship()


class CollectionRun(Base):
    """Journal d'execution : succes, partiel, echec. Un 'sans changement' est distinct d'un echec."""

    __tablename__ = "collection_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    collector: Mapped[str] = mapped_column(String(80))
    target: Mapped[str | None] = mapped_column(String(400))
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(30), default="en-cours")
    http_status: Mapped[int | None] = mapped_column(Integer)
    items_seen: Mapped[int] = mapped_column(Integer, default=0)
    changes_detected: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    snapshot_path: Mapped[str | None] = mapped_column(String(400))
    snapshot_sha256: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(Text)


class SourceSnapshot(Base):
    """Empreinte d'une source publique, pour detecter une page modifiee."""

    __tablename__ = "source_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    url: Mapped[str] = mapped_column(String(600))
    fetched_at: Mapped[datetime | DateInconnue] = mapped_column(
        DateTimeOuInconnue(), default=_utcnow
    )
    http_status: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    path: Mapped[str | None] = mapped_column(String(400))
    byte_size: Mapped[int | None] = mapped_column(Integer)
    changed: Mapped[bool] = mapped_column(Boolean, default=False)


class Alert(Base):
    """Rappel calcule (J-90 ... H-1) et son etat d'envoi."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    offset_label: Mapped[str] = mapped_column(String(10))
    scheduled_for_utc: Mapped[datetime] = mapped_column(DateTime)
    channel: Mapped[str] = mapped_column(String(60), default="lancements")
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    status: Mapped[str] = mapped_column(String(30), default="planifiee")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)

    event: Mapped[Event] = relationship()


class CoverageSnapshot(Base):
    """Indicateurs de couverture figes, avec leur methode de calcul."""

    __tablename__ = "coverage_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    generated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    dimension: Mapped[str] = mapped_column(String(40))
    bucket: Mapped[str] = mapped_column(String(80))
    metrics_json: Mapped[str] = mapped_column(Text)
    method_note: Mapped[str | None] = mapped_column(Text)
