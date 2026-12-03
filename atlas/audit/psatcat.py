"""Lecture stricte du catalogue GCAT ``psatcat`` et normalisations prudentes.

Le fichier GCAT est un TSV a en-tete commente (``#JCAT``), suivi eventuellement
d'une ligne de commentaire ``# Updated ...``. Ce module ne suppose pas que la
colonne ``Piece`` est toujours une designation COSPAR : elle peut etre une
designation de piece GCAT ancienne (par exemple ``1958 ZET``). Une valeur
``Piece`` au format COSPAR reste donc une **candidate**, jamais un identifiant
valide par le seul catalogue.

Aucune fonction n'ecrit de fichier ni ne contacte le reseau.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Mapping

#: Ordre exact des 28 colonnes du psatcat complet observe en PROD09.
EXPECTED_HEADER: tuple[str, ...] = (
    "JCAT", "Piece", "Name", "LDate", "TLast", "TOp", "TDate", "TF",
    "Program", "Plane", "Att", "Mvr", "Class", "Category", "Result",
    "Control", "Discipline", "UNState", "UNReg", "UNPeriod", "UNPerigee",
    "UNApogee", "UNInc", "DispEpoch", "DispPeri", "DispApo", "DispInc",
    "Comment",
)

_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}
_DATE_RE = re.compile(
    r"^(?P<year>\d{4})(?P<decade>s)?(?P<uncertain_year>\?)?"
    r"(?:\s+(?P<quarter>Q[1-4])(?P<uncertain_quarter>\?)?)?"
    r"(?:\s+(?P<month>[A-Za-z]{3})(?P<uncertain_month>\?)?)?"
    r"(?:\s+(?P<day>\d{1,2})(?P<uncertain_day>\?)?)?"
    r"(?:\s+(?P<time>\d{3,4})(?::(?P<seconds>\d{2}))?(?P<uncertain_time>\?)?)?$"
)
_COSPAR_RE = re.compile(r"^(?P<year>\d{4})-(?P<seq>\d{3})(?P<suffix>[A-Z]{1,3})$")
_LAUNCH_PREFIX_RE = re.compile(r"^(?P<year>\d{4})-(?P<seq>\d{3})[A-Z]{1,3}$")
_SENTINELS = {"-", "*", "?"}


class PsatcatFormatError(ValueError):
    """Le document n'est pas un psatcat au schema attendu."""


@dataclass(frozen=True)
class PsatcatRow:
    values: Mapping[str, str]
    line_number: int
    jcat: str
    piece: str
    name: str

    def get(self, field: str, default: str = "") -> str:
        return self.values.get(field, default)


@dataclass
class PsatcatCatalogue:
    header: tuple[str, ...]
    rows: list[PsatcatRow]
    comments: list[str] = field(default_factory=list)
    sha256: str | None = None

    def by_jcat(self) -> dict[str, PsatcatRow]:
        return {row.jcat: row for row in self.rows}

    @property
    def launch_groups(self) -> dict[str, list[PsatcatRow]]:
        """Groupes ``AAAA-NNN`` des pieces au format COSPAR recent.

        Les 171 pieces anciennes (``1957 ALP 2``, ``1958 ZET``) ne sont pas
        forcees dans un groupe de lancement.
        """
        groups: dict[str, list[PsatcatRow]] = {}
        for row in self.rows:
            match = _LAUNCH_PREFIX_RE.match(row.piece)
            if match:
                groups.setdefault(f"{match.group('year')}-{match.group('seq')}", []).append(row)
        return groups


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_psatcat_header(text: str) -> tuple[str, ...]:
    """Retourne l'en-tete sans le ``#`` initial, sans lire les donnees."""
    first = next((line for line in text.splitlines() if line.strip()), "")
    if not first:
        raise PsatcatFormatError("document vide")
    cells = tuple(cell.lstrip("#") if i == 0 else cell for i, cell in enumerate(first.split("\t")))
    if cells != EXPECTED_HEADER:
        raise PsatcatFormatError(
            "schema psatcat inattendu : " + ", ".join(cells[:5]) + "..."
        )
    return cells


def parse_psatcat(text: str, *, compute_sha256: bool = True) -> PsatcatCatalogue:
    """Parse un psatcat complet en conservant les valeurs brutes.

    Les lignes vides et les commentaires ``#`` sont ecartes. Une largeur de
    ligne differente de 28 colonnes est refusee : une ligne malformee ne doit
    jamais etre interpretee comme une absence de champ.
    """
    lines = text.splitlines()
    header = read_psatcat_header(text)
    comments: list[str] = []
    rows: list[PsatcatRow] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        if line.startswith("#"):
            if number != 1:
                comments.append(line)
            continue
        cells = line.split("\t")
        if len(cells) != len(header):
            raise PsatcatFormatError(
                f"ligne {number} : {len(cells)} colonnes au lieu de {len(header)}"
            )
        values = dict(zip(header, cells))
        jcat = values["JCAT"].strip()
        if not jcat:
            raise PsatcatFormatError(f"ligne {number} : JCAT vide")
        if jcat in seen:
            raise PsatcatFormatError(f"ligne {number} : JCAT duplique {jcat}")
        seen.add(jcat)
        rows.append(
            PsatcatRow(
                values=values,
                line_number=number,
                jcat=jcat,
                piece=values["Piece"].strip(),
                name=values["Name"].strip(),
            )
        )
    if not rows:
        raise PsatcatFormatError("aucune ligne de donnees")
    return PsatcatCatalogue(
        header=header,
        rows=rows,
        comments=comments,
        sha256=_sha256_text(text) if compute_sha256 else None,
    )


def field_state(raw: str | None) -> str:
    """Distingue les sentinelles GCAT d'une valeur reellement renseignee.

    ``-`` signifie non renseigne / non applicable dans le catalogue, ``*``
    inconnu, et ``?`` une valeur douteuse. Aucun de ces marqueurs ne doit etre
    converti en valeur metier.
    """
    value = "" if raw is None else str(raw).strip()
    if not value:
        return "vide"
    if value == "-":
        return "non_renseigne"
    if value == "*":
        return "inconnu"
    if "?" in value:
        return "ambigu"
    return "renseigne"


def parse_gcat_date(raw: str | None) -> dict:
    """Normalise une date GCAT sans inventer de precision.

    Retourne toujours la valeur brute et un etat. Les formats observes sont
    ``YYYY``, ``YYYYs``, ``YYYY Qn``, ``YYYY Mon``, ``YYYY Mon D``,
    ``YYYY Mon D HHMM`` et ``HHMM[:SS]``. Une date sans jour reste au mois ;
    une heure sans fuseau n'est jamais convertie en UTC.
    """
    original = "" if raw is None else str(raw)
    value = re.sub(r"\s+\?", "?", original.strip())
    base = {
        "raw": original,
        "state": field_state(value),
        "iso": None,
        "precision": "inconnue",
        "qualifier": "inconnue",
        "reason": None,
    }
    if base["state"] not in ("renseigne", "ambigu"):
        base["reason"] = base["state"]
        return base
    match = _DATE_RE.match(value)
    if not match:
        base["state"] = "format_invalide"
        base["reason"] = "format_date_non_reconnu"
        return base
    year = int(match.group("year"))
    month_text = match.group("month")
    month = None
    if month_text:
        month_key = month_text[:1].upper() + month_text[1:].lower()
        month = _MONTHS.get(month_key)
        if month is None:
            base["state"] = "format_invalide"
            base["reason"] = "mois_non_reconnu"
            return base
    uncertain = any(
        match.group(field)
        for field in (
            "uncertain_year", "uncertain_quarter", "uncertain_month",
            "uncertain_day", "uncertain_time",
        )
    )
    state = "ambigu" if uncertain else "renseigne"
    if match.group("decade"):
        base.update(
            state=state,
            iso=f"{year:04d}s",
            precision="decennie",
            qualifier="decennie_incertaine" if uncertain else "decennie",
        )
        return base
    quarter = match.group("quarter")
    if quarter:
        base.update(
            state=state,
            iso=f"{year:04d}-{quarter}",
            precision="trimestre",
            qualifier="trimestre_incertain" if uncertain else "trimestre",
        )
        return base
    if match.group("day") and month is None:
        base["state"] = "format_invalide"
        base["reason"] = "jour_sans_mois"
        return base
    if month is None:
        base.update(
            state=state,
            iso=f"{year:04d}",
            precision="annee",
            qualifier="annee_incertaine" if uncertain else "annee",
        )
        return base
    day_text = match.group("day")
    time_text = match.group("time")
    try:
        if day_text is None:
            base.update(
                state=state,
                iso=f"{year:04d}-{month:02d}",
                precision="mois",
                qualifier="mois_incertain" if uncertain else "mois",
            )
            return base
        day = date(year, month, int(day_text))
    except ValueError:
        base["state"] = "format_invalide"
        base["reason"] = "date_impossible"
        return base
    if time_text is None:
        base.update(
            state=state,
            iso=day.isoformat(),
            precision="jour",
            qualifier="jour_incertain" if uncertain else "jour",
        )
        return base
    digits = time_text.zfill(4)
    hour, minute = int(digits[:2]), int(digits[2:])
    seconds_text = match.group("seconds")
    seconds = int(seconds_text) if seconds_text else None
    if hour > 23 or minute > 59 or (seconds is not None and seconds > 59):
        base["state"] = "format_invalide"
        base["reason"] = "heure_impossible"
        return base
    suffix = f":{seconds:02d}" if seconds is not None else ""
    base.update(
        state=state,
        iso=f"{day.isoformat()}T{hour:02d}:{minute:02d}{suffix}",
        precision="seconde" if seconds is not None else "heure",
        qualifier=(
            "seconde_incertaine" if seconds is not None and uncertain
            else "seconde" if seconds is not None
            else "heure_incertaine" if uncertain
            else "heure"
        ),
    )
    return base


def cospar_validation(piece: str, launch_date_raw: str | None = None) -> dict:
    """Valide la *forme* d'une piece et sa coherence d'annee avec LDate.

    ``statut`` vaut ``candidate_format_valide_non_confirmee`` pour une piece
    au format COSPAR. Ce n'est pas une validation d'identite : aucune source
    independante n'est consultee. Une piece ancienne n'est pas convertie.
    """
    raw = (piece or "").strip()
    result = {
        "raw": raw,
        "format_valide": False,
        "annee_coherente": None,
        "statut": "non_cospar",
        "raison": "piece_hors_format_cospar",
    }
    match = _COSPAR_RE.match(raw)
    if not match:
        return result
    year = int(match.group("year"))
    seq = int(match.group("seq"))
    if not 1957 <= year <= 2100 or seq < 1:
        result["statut"] = "format_invalide"
        result["raison"] = "annee_ou_sequence_hors_plage"
        return result
    result["format_valide"] = True
    launch = parse_gcat_date(launch_date_raw)
    launch_year = None
    if launch.get("iso"):
        launch_year = int(str(launch["iso"])[:4])
    if launch_year is not None:
        result["annee_coherente"] = launch_year == year
    if result["annee_coherente"] is False:
        result["statut"] = "candidate_annee_incoherente"
        result["raison"] = "annee_de_piece_differente_de_ldate"
        return result
    result["statut"] = "candidate_format_valide_non_confirmee"
    result["raison"] = (
        "format_cospar_et_annee_coherente_avec_ldate"
        if result["annee_coherente"] is True
        else "format_cospar_sans_preuve_independante"
    )
    return result


def launch_prefix(piece: str) -> str | None:
    """Retourne ``AAAA-NNN`` pour une piece COSPAR, sinon ``None``."""
    match = _LAUNCH_PREFIX_RE.match((piece or "").strip())
    return f"{match.group('year')}-{match.group('seq')}" if match else None


def summarize_fields(rows: Iterable[PsatcatRow]) -> dict[str, dict[str, int]]:
    """Compte les etats de chaque colonne sans confondre ``-`` et vide."""
    summary: dict[str, dict[str, int]] = {}
    for row in rows:
        for field_name in EXPECTED_HEADER:
            counts = summary.setdefault(field_name, {})
            state = field_state(row.get(field_name))
            counts[state] = counts.get(state, 0) + 1
    return summary
