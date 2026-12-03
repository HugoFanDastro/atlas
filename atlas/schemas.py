"""Schemas Pydantic utilises pour valider les entrees avant insertion.

Ils servent de garde-fou : une mission sans statut autorise, une date
anterieure a l'ere spatiale ou une qualification inconnue sont rejetees.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from atlas.config import DATE_QUALIFIERS, MISSION_STATUSES, OBJECT_TYPES, SPACE_AGE_START

SourceLevel = Literal["A", "B", "C", "D"]


class SourceIn(BaseModel):
    slug: str = Field(min_length=2, max_length=160)
    title: str = Field(min_length=3, max_length=300)
    url: str
    level: SourceLevel
    source_type: str = "html"

    @field_validator("url")
    @classmethod
    def must_be_http(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("une source doit avoir une URL http(s)")
        return value


class MissionIn(BaseModel):
    slug: str
    name: str
    status: str
    confidence: SourceLevel = "D"
    launch_actual_at: date | None = None

    @field_validator("status")
    @classmethod
    def status_allowed(cls, value: str) -> str:
        if value not in MISSION_STATUSES:
            raise ValueError(f"statut de mission inconnu : {value}")
        return value

    @field_validator("launch_actual_at")
    @classmethod
    def after_space_age(cls, value: date | None) -> date | None:
        if value and value.isoformat() < SPACE_AGE_START:
            raise ValueError("le perimetre commence le 4 octobre 1957 (Spoutnik 1)")
        return value


class DateIn(BaseModel):
    """Date qualifiee : la qualification est obligatoire (section 5)."""

    value: date | None = None
    qualifier: str = "inconnue"
    precision: Literal["heure", "jour", "mois", "annee", "inconnue"] = "jour"

    @field_validator("qualifier")
    @classmethod
    def qualifier_allowed(cls, value: str) -> str:
        if value not in DATE_QUALIFIERS:
            raise ValueError(f"qualification de date inconnue : {value}")
        return value


class ObjectIn(BaseModel):
    slug: str
    name: str
    object_type: str = "satellite"
    cospar_id: str | None = None
    norad_id: str | None = None

    @field_validator("object_type")
    @classmethod
    def type_allowed(cls, value: str) -> str:
        if value not in OBJECT_TYPES:
            raise ValueError(f"type d'objet inconnu : {value}")
        return value
