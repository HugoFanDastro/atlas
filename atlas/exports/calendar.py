"""Vues calendrier du classeur Excel.

Cinq feuilles alimentees depuis SQLite :

* ``Calendrier`` : mois navigable par deux listes (annee + mois), grille 6 x 7,
  agenda filtrable, liens vers la fiche mission ;
* ``Vue annuelle`` : 12 compteurs + graphique + carte de chaleur ;
* ``Gantt`` : duree des missions, phases documentees, missions sans date ;
* ``Agenda`` : liste chronologique complete, filtrable par colonne ;
* ``Filtres`` : mode d'emploi, couleurs, confiance ;
* ``Donnees`` (masquee) : cles, listes et indicateur de filtrage.

Le filtrage n'est pas cosmetique : la colonne ``filtre_ok`` de ``Donnees``
vaut 1 ou 0 selon les six filtres, et les formules matricielles
``SMALL(IF(...))`` ne renvoient que les evenements dont le drapeau vaut 1.
Les lignes non pertinentes disparaissent de l'agenda et de la grille.

Aucune macro. Les formules sont evaluees par un moteur headless dans
``scripts/evaluate_workbook.py`` ; les resultats sont compares a SQL.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from openpyxl.chart import BarChart, Reference
from openpyxl.formatting.rule import ColorScaleRule, DataBarRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.models import Event, Mission, MissionPhase, Organisation
from atlas.repository import mission_rows
from atlas.dates import format_date

AGENCY_COLORS = {
    "NASA": "4472C4",
    "NASA-JPL": "2F5597",
    "NASA-MSC": "5B9BD5",
    "NASA-MSFC": "8FAADC",
    "NASA-ARC": "A9C4E8",
    "ESA": "12A594",
    "USSR": "C00000",
    "RSA": "D9534F",
    "CNSA": "ED7D31",
    "ISRO": "FFC000",
    "JAXA": "7030A0",
    "CNES": "1F4E79",
    "DLR": "7F7F7F",
    "ASI": "00B0F0",
    "CSA": "548235",
    "UKSA": "70AD47",
    "KARI": "BF8F00",
}
FALLBACK_AGENCY_COLORS = ["6C8EBF", "B85450", "82B366", "D6B656", "9673A6", "666666"]

EVENT_COLORS = {
    "lancement": "2E75B6",
    "survol": "7030A0",
    "survol-asteroide": "8064A2",
    "atterrissage": "548235",
    "alunissage": "548235",
    "arrivee": "12A594",
    "fin-de-mission": "7F7F7F",
    "observation": "FFC000",
    "assistance-gravitationnelle": "00B0F0",
    "sortie-extravehiculaire": "ED7D31",
    "amarrage": "9BBB59",
    "perihelie": "F79646",
    "hibernation": "A6A6A6",
    "reveil": "BFBFBF",
    "franchissement-heliopause": "5B9BD5",
    "record": "C00000",
}

CONFIDENCE = {
    "confirme": ("●", "548235", "Confirmée"),
    "historique-verifiee": ("●", "548235", "Historique vérifiée"),
    "annoncee-officiellement": ("◐", "ED7D31", "Annoncée officiellement"),
    "previsionnelle": ("◐", "FFC000", "Prévisionnelle"),
    "fenetre-de-lancement": ("◐", "FFC000", "Fenêtre de lancement"),
    "indicative": ("○", "BF8F00", "Indicative"),
    "inconnue": ("○", "7F7F7F", "Inconnue"),
    "contradictoire": ("▲", "C00000", "Contradictoire"),
    "confirmee": ("●", "548235", "Confirmée"),
}

PHASE_STYLES = {
    "conception": ("D9E2F3", "Conception"),
    "developpement": ("9DC3E6", "Développement"),
    "preparation": ("FFD966", "Préparation"),
    "lancement": ("C00000", "Lancement"),
}

THIN = Side(style="thin", color="D9E2F3")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
TITLE = Font(bold=True, size=15, color="13294B")
SUBTITLE = Font(bold=True, size=11, color="1F4E79")
NOTE = Font(italic=True, size=9, color="5A6B85")
SMALL = Font(size=9)
HEADER_FILL = PatternFill("solid", fgColor="13294B")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)
GRID_DAY_FILL = PatternFill("solid", fgColor="F7FAFF")
WEEKEND_FILL = PatternFill("solid", fgColor="EDF2F9")
BLANK = PatternFill("solid", fgColor="FFFFFF")

MONTH_NAMES = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]
MONTH_SHORT = ["janv.", "févr.", "mars", "avr.", "mai", "juin",
               "juil.", "août", "sept.", "oct.", "nov.", "déc."]
WEEKDAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


def agency_color(agency: str | None, index: int = 0) -> str:
    if agency and agency in AGENCY_COLORS:
        return AGENCY_COLORS[agency]
    return FALLBACK_AGENCY_COLORS[index % len(FALLBACK_AGENCY_COLORS)]


@dataclass
class CalendarEvent:
    when: date
    when_datetime: datetime
    date_affichee: str
    timezone: str
    is_exact_day: bool
    mission: str
    mission_slug: str
    agency: str
    event_type: str
    name: str
    qualifier: str
    precision: str
    confirmation: str
    destination: str
    source: str
    level: str


def event_feed(session: Session) -> list[CalendarEvent]:
    missions = {m.id: m for m in session.scalars(select(Mission))}
    agencies: dict[int, Organisation] = {}
    rows: list[CalendarEvent] = []
    for event in session.scalars(select(Event)):
        when_datetime = event.actual_datetime_utc
        if when_datetime is None and event.planned_date_current is not None:
            when_datetime = datetime.combine(event.planned_date_current, datetime.min.time())
        if when_datetime is None:
            continue
        when = when_datetime.date()
        mission = missions.get(event.mission_id) if event.mission_id else None
        agency = ""
        if mission and mission.lead_organisation_id:
            org = agencies.get(mission.lead_organisation_id)
            if org is None:
                org = session.get(Organisation, mission.lead_organisation_id)
                if org:
                    agencies[org.id] = org
            agency = (org.acronym or org.name) if org else ""
        destination = mission.destination.name if mission and mission.destination else ""
        rows.append(
            CalendarEvent(
                when=when,
                when_datetime=when_datetime,
                date_affichee=format_date(when_datetime, event.date_precision) or "",
                timezone=event.timezone or "non établi",
                is_exact_day=event.date_precision in {"jour", "heure"},
                mission=mission.name if mission else "(sans mission)",
                mission_slug=mission.slug if mission else "",
                agency=agency or "Non renseignée",
                event_type=event.event_type or "autre",
                name=event.name,
                qualifier=event.date_qualifier,
                precision=event.date_precision,
                confirmation=event.confirmation_status,
                destination=destination or "Non renseignée",
                source=event.primary_source.title if event.primary_source else "",
                level=event.primary_source.level if event.primary_source else "",
            )
        )
    rows.sort(key=lambda r: (r.when_datetime, r.mission, r.name))
    return rows


def horizon_year(
    session: Session,
    events: list[CalendarEvent],
    today: date | None = None,
) -> int:
    """Horizon auto-extensible, sans annee de fin codee en dur.

    On garde une marge de dix ans apres l'annee courante pour que le Gantt
    reste lisible, et on prend toujours la donnee la plus lointaine si elle
    depasse cette marge.
    """
    current = today or date.today()
    years = [current.year + 10, 1957]
    for event in events:
        years.append(event.when.year)
    for mission in session.scalars(select(Mission)):
        for value in (
            mission.launch_actual_at,
            mission.launch_planned_at,
            mission.end_actual_at,
            mission.end_planned_at,
            mission.announced_at,
        ):
            if value:
                years.append(value.year)
    for phase in session.scalars(select(MissionPhase)):
        for value in (phase.start_date, phase.end_date):
            if value:
                years.append(value.year)
    return max(years)


def month_range(
    events: list[CalendarEvent],
    start: date = date(1957, 10, 1),
    end_year: int | None = None,
) -> list[str]:
    end_year = end_year or (date.today().year + 10)
    last = date(end_year, 12, 1)
    if events:
        last = max(last, date(events[-1].when.year, events[-1].when.month, 1))
    keys = []
    year, month = start.year, start.month
    while (year, month) <= (last.year, last.month):
        keys.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return keys


def _month_key(value: date) -> str:
    return f"{value.year:04d}-{value.month:02d}"


def _style_header(ws: Worksheet, row: int, headers: list[str], start_col: int = 1) -> None:
    for offset, header in enumerate(headers):
        cell = ws.cell(row=row, column=start_col + offset, value=header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    ws.row_dimensions[row].height = 26


def build_donnees(
    wb,
    events: list[CalendarEvent],
    mission_row_map: dict[str, int],
    months: list[str],
    horizon: int,
) -> Worksheet:
    ws = wb.create_sheet("Donnees")
    ws["A1"] = "Cles de mois"
    ws["A1"].font = NOTE
    for i, key in enumerate(months, start=2):
        ws.cell(row=i, column=1, value=key)

    headers = [
        "cle_evenement", "date", "mission", "evenement", "agence", "type",
        "qualification", "confirmation", "destination", "ligne_mission",
        "cle_mois", "cle_jour", "libelle_jour", "filtre_ok",
    ]
    for col, header in enumerate(headers, start=2):
        ws.cell(row=1, column=col, value=header).font = NOTE
    ws.cell(row=1, column=26, value="precision").font = NOTE
    ws.cell(row=1, column=27, value="date_affichee").font = NOTE
    ws.cell(row=1, column=28, value="date_exacte").font = NOTE
    ws.cell(row=1, column=29, value="fuseau").font = NOTE

    month_counter: dict[str, int] = {}
    day_counter: dict[str, int] = {}
    for index, event in enumerate(events, start=2):
        mkey = _month_key(event.when)
        month_counter[mkey] = month_counter.get(mkey, 0) + 1
        dkey = event.when.isoformat()
        day_counter[dkey] = day_counter.get(dkey, 0) + 1
        label = f"{event.mission[:26]} · {event.name[:32]}"
        values = [
            f"{mkey}#{month_counter[mkey]}",
            event.when.isoformat(),
            event.mission,
            event.name,
            event.agency,
            event.event_type,
            event.qualifier,
            event.confirmation,
            event.destination,
            mission_row_map.get(event.mission_slug, ""),
            mkey,
            f"{dkey}#{day_counter[dkey]}",
            label,
        ]
        for offset, value in enumerate(values, start=2):
            ws.cell(row=index, column=offset, value=value)
        ws.cell(row=index, column=26, value=event.precision)
        ws.cell(row=index, column=27, value=event.date_affichee)
        ws.cell(row=index, column=28, value=1 if event.is_exact_day else 0)
        ws.cell(row=index, column=29, value=event.timezone)
        # Filtrage reel : 1 si l'evenement satisfait les six criteres.
        ws.cell(row=index, column=15, value=(
            f'=IF(AND('
            f'OR(Calendrier!$D$2="Toutes",$F{index}=Calendrier!$D$2),'
            f'OR(Calendrier!$F$2="Tous",$G{index}=Calendrier!$F$2),'
            f'OR(Calendrier!$H$2="Toutes",$I{index}=Calendrier!$H$2),'
            f'OR(Calendrier!$B$3="Toutes",$D{index}=Calendrier!$B$3),'
            f'OR(Calendrier!$D$3="Toutes",$J{index}=Calendrier!$D$3),'
            f'OR(Calendrier!$F$3="Toutes",$H{index}=Calendrier!$F$3)),1,0)'
        ))

    lists = {
        "P": ("Agences", sorted({e.agency for e in events}) or ["Non renseignée"]),
        "Q": ("Types", sorted({e.event_type for e in events})),
        "R": ("Destinations", sorted({e.destination for e in events})),
        "S": ("Confirmations", ["confirme", "non-confirme", "annule"]),
        "T": ("Annees", [str(y) for y in range(1957, horizon + 1)]),
        "U": ("Missions", sorted({e.mission for e in events})),
        "V": ("Qualifications", sorted({e.qualifier for e in events})),
        "W": ("Mois numeros", [str(m) for m in range(1, 13)]),
        "X": ("Mois francais", MONTH_NAMES),
        "Y": ("Jours", WEEKDAYS),
    }
    for col, (title, values) in lists.items():
        ws[f"{col}1"] = title
        ws[f"{col}1"].font = NOTE
        for i, value in enumerate(values, start=2):
            ws[f"{col}{i}"] = value
    ws.sheet_state = "hidden"
    return ws


def build_calendar(
    wb,
    events: list[CalendarEvent],
    months: list[str],
    last_row: int,
    default_month: str,
    horizon: int,
) -> Worksheet:
    ws = wb.create_sheet("Calendrier")
    ws.sheet_view.showGridLines = False
    ws["A1"] = "Calendrier spatial — vue mensuelle"
    ws["A1"].font = TITLE
    ws.merge_cells("A1:J1")

    ws["A2"] = "Mois affiché"
    ws["B2"] = f'=TEXT($K$2,"0000")&"-"&TEXT($M$2,"00")'
    ws["B2"].font = Font(bold=True, size=13, color="1F4E79")
    ws["C2"] = "Agence"
    ws["D2"] = "Toutes"
    ws["E2"] = "Type d'événement"
    ws["F2"] = "Tous"
    ws["G2"] = "Confirmation"
    ws["H2"] = "Toutes"
    ws["J2"] = "Année"
    # Formule volontaire : le classeur s'ouvre sur l'annee et le mois courants
    # meme s'il est ouvert plusieurs annees apres sa generation.
    ws["K2"] = "=YEAR(TODAY())"
    ws["L2"] = "Mois"
    ws["M2"] = "=MONTH(TODAY())"
    ws["J2"].font = NOTE
    ws["K2"].font = Font(bold=True, color="1F4E79")
    ws["L2"].font = NOTE
    ws["M2"].font = Font(bold=True, color="1F4E79")

    ws["A3"] = "Mission"
    ws["B3"] = "Toutes"
    ws["C3"] = "Destination"
    ws["D3"] = "Toutes"
    ws["E3"] = "Qualification"
    ws["F3"] = "Toutes"
    ws["G3"] = "Événements correspondants"
    ws["G3"].font = NOTE
    ws["H3"] = (
        f'=COUNTIFS(Donnees!$L$2:$L${last_row},$B$2,Donnees!$O$2:$O${last_row},1)'
    )
    ws["H3"].font = Font(bold=True, color="1F4E79")
    ws["J3"] = "Choisir l'année puis le mois ; les six filtres recalculent la grille et l'agenda."
    ws["J3"].font = NOTE
    ws.merge_cells("J3:M3")

    ws["A4"] = (
        "Les événements non pertinents sont retirés de la grille et de l'agenda (pas seulement grisés). "
        "● confirmé · ◐ estimé/prévisionnel · ○ indicatif."
    )
    ws["A4"].font = NOTE
    ws.merge_cells("A4:J4")

    ws["AB1"] = "=$K$2"
    ws["AB2"] = "=$M$2"
    ws["AB3"] = "=DATE($AB$1,$AB$2,1)"
    ws["AB4"] = "=WEEKDAY($AB$3,2)"
    ws["AB5"] = '=INDEX(Donnees!$X$2:$X$13,$AB$2)&" "&$AB$1'
    ws.column_dimensions["AB"].hidden = True
    ws["I2"] = "=AB5"
    ws["I2"].font = Font(bold=True, size=12, color="5A6B85")

    for col, name in enumerate(WEEKDAYS, start=1):
        cell = ws.cell(row=5, column=col, value=name)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center")
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(col)].width = 21

    # Grille : un seul evenement affiche par jour, avec "+" si plusieurs.
    day_range = f"Donnees!$C$2:$C${last_row}"
    flag_range = f"Donnees!$O$2:$O${last_row}"
    label_range = f"Donnees!$N$2:$N${last_row}"
    exact_day_range = f"Donnees!$AB$2:$AB${last_row}"
    for week in range(6):
        ws.row_dimensions[6 + week].height = 58
        for day in range(7):
            index = week * 7 + day
            cell = ws.cell(row=6 + week, column=day + 1)
            date_expr = f"DATE($AB$1,$AB$2,1-$AB$4+1+{index})"
            text_expr = f'TEXT({date_expr},"yyyy-mm-dd")'
            formula = (
                f'=IF(MONTH({date_expr})<>$AB$2,"",'
                f'DAY({date_expr})&CHAR(10)&IFERROR(INDEX({label_range},'
                f'SMALL(IF(({day_range}={text_expr})*({flag_range}=1)*({exact_day_range}=1),'
                f'ROW({label_range})-ROW(Donnees!$N$2)+1),1)),"")'
                f'&IF(COUNTIFS({day_range},{text_expr},{flag_range},1,{exact_day_range},1)>1,"  +",""))'
            )
            cell.value = ArrayFormula(cell.coordinate, formula)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = BORDER
            cell.fill = WEEKEND_FILL if day >= 5 else GRID_DAY_FILL
            cell.font = SMALL

    ws.conditional_formatting.add(
        "A6:G11", FormulaRule(formula=["LEN(A6)=0"], fill=BLANK, stopIfTrue=False)
    )

    ws["A13"] = "Agenda du mois (filtré)"
    ws["A13"].font = SUBTITLE
    _style_header(ws, 14, ["Date", "Mission", "Événement", "Agence", "Type", "Qualification",
                           "Confirmation", "Destination", "Ligne", "Lien"])
    ws.column_dimensions["B"].width = 30
    ws.column_dimensions["C"].width = 44
    for col in ("D", "E", "F", "G", "H"):
        ws.column_dimensions[col].width = 19
    ws.column_dimensions["I"].width = 8
    ws.column_dimensions["J"].width = 10

    month_range_ref = f"Donnees!$L$2:$L${last_row}"
    for row in range(15, 45):
        n = row - 14
        for col in "ABCDEFGHI":
            cell = ws[f"{col}{row}"]
            source_col = {
                "A": "C", "B": "D", "C": "E", "D": "F", "E": "G",
                "F": "H", "G": "I", "H": "J", "I": "K",
            }[col]
            formula = (
                f'=IFERROR(INDEX(Donnees!${source_col}$2:${source_col}${last_row},'
                f'SMALL(IF(({month_range_ref}=$B$2)*({flag_range}=1),'
                f'ROW({month_range_ref})-ROW(Donnees!$L$2)+1),{n})),"")'
            )
            cell.value = ArrayFormula(cell.coordinate, formula)
            cell.font = SMALL
            cell.border = BORDER
        ws[f"J{row}"] = f'=IFERROR(HYPERLINK("#Missions!A"&$I{row},"Ouvrir"),"")'
        ws[f"J{row}"].font = Font(size=9, color="1F4E79", underline="single")
        ws[f"J{row}"].border = BORDER

    # Masque le libelle des lignes sans evenement sans rendre la formule
    # conditionnelle (le moteur de calcul ne sait pas evaluer HYPERLINK).
    ws.conditional_formatting.add(
        "J15:J44",
        FormulaRule(formula=['$I15=""'], font=Font(color="FFFFFF"), stopIfTrue=False),
    )

    dv_year = DataValidation(
        type="list", formula1=f"=Donnees!$T$2:$T${horizon - 1957 + 2}", allow_blank=False
    )
    dv_year.promptTitle = "Année"
    dv_year.prompt = "Choisissez l'année (1957 → horizon du catalogue)."
    ws.add_data_validation(dv_year)
    dv_year.add(ws["K2"])

    dv_month = DataValidation(type="list", formula1="=Donnees!$W$2:$W$13", allow_blank=False)
    dv_month.promptTitle = "Mois"
    dv_month.prompt = "Choisissez le mois (1 à 12)."
    ws.add_data_validation(dv_month)
    dv_month.add(ws["M2"])

    for cell, column, label, last_list in [
        ("D2", "P", "agence", len({e.agency for e in events}) + 1),
        ("F2", "Q", "type d'événement", len({e.event_type for e in events}) + 1),
        ("H2", "S", "confirmation", 4),
        ("B3", "U", "mission", len({e.mission for e in events}) + 1),
        ("D3", "R", "destination", len({e.destination for e in events}) + 1),
        ("F3", "V", "qualification", len({e.qualifier for e in events}) + 1),
    ]:
        dv = DataValidation(
            type="list", formula1=f"=Donnees!${column}$2:${column}${max(last_list, 2)}", allow_blank=True
        )
        dv.prompt = f"Filtre par {label}."
        ws.add_data_validation(dv)
        dv.add(ws[cell])

    # Compteur filtre (COUNTIFS sur le drapeau)
    ws["H3"] = (
        f'=COUNTIFS({month_range_ref},$B$2,{flag_range},1,{exact_day_range},1)'
    )

    for idx, agency in enumerate(sorted({e.agency for e in events})):
        color = agency_color(agency, idx)
        ws.conditional_formatting.add(
            "D15:D44",
            FormulaRule(formula=[f'$D15="{agency}"'], fill=PatternFill("solid", fgColor=color),
                        font=Font(color="FFFFFF", bold=True), stopIfTrue=False),
        )
    for event_type in sorted({e.event_type for e in events}):
        color = EVENT_COLORS.get(event_type, "D9D9D9")
        ws.conditional_formatting.add(
            "E15:E44",
            FormulaRule(formula=[f'$E15="{event_type}"'], fill=PatternFill("solid", fgColor=color),
                        font=Font(color="FFFFFF"), stopIfTrue=False),
        )
    for qualifier, (_symbol, color, _label) in CONFIDENCE.items():
        ws.conditional_formatting.add(
            "F15:G44",
            FormulaRule(formula=[f'$F15="{qualifier}"'], fill=PatternFill("solid", fgColor=color),
                        font=Font(color="FFFFFF"), stopIfTrue=False),
        )
    # Les contrôles de filtre (K2:M3) ne doivent pas apparaitre dans le PDF.
    ws.print_area = "A1:J45"
    return ws


def build_year_view(
    wb,
    events: list[CalendarEvent],
    last_row: int,
    default_year: int,
    first_year: int = 1957,
    last_year: int = 2032,
) -> Worksheet:
    ws = wb.create_sheet("Vue annuelle")
    ws.sheet_view.showGridLines = False
    ws["A1"] = "Vue annuelle de l'activité spatiale"
    ws["A1"].font = TITLE
    ws["A2"] = "Année affichée"
    ws["B2"] = "=YEAR(TODAY())"
    ws["B2"].font = Font(bold=True, size=13, color="1F4E79")

    _style_header(ws, 5, ["Mois", "Événements", "Confirmés", "Non confirmés"])
    for i, name in enumerate(MONTH_NAMES, start=6):
        month_number = i - 5
        ws.cell(row=i, column=1, value=name)
        ws.cell(row=i, column=2, value=(
            f'=COUNTIFS(Donnees!$L$2:$L${last_row},$B$2&"-{month_number:02d}")'
        ))
        ws.cell(row=i, column=3, value=(
            f'=COUNTIFS(Donnees!$L$2:$L${last_row},$B$2&"-{month_number:02d}",'
            f'Donnees!$I$2:$I${last_row},"confirme")'
        ))
        ws.cell(row=i, column=4, value=f"=B{i}-C{i}")
        for col in range(1, 5):
            ws.cell(row=i, column=col).border = BORDER

    chart = BarChart()
    chart.type = "col"
    chart.style = 10
    chart.title = "Événements par mois"
    chart.y_axis.title = "Événements"
    data = Reference(ws, min_col=2, max_col=4, min_row=5, max_row=17)
    cats = Reference(ws, min_col=1, min_row=6, max_row=17)
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    chart.height = 8
    chart.width = 20
    ws.add_chart(chart, "F5")

    ws["A20"] = f"Carte de chaleur {first_year}-{last_year} (années × mois)"
    ws["A20"].font = SUBTITLE
    _style_header(ws, 21, ["Année"] + MONTH_SHORT + ["Total"])

    counts: dict[tuple[int, int], int] = {}
    for event in events:
        key = (event.when.year, event.when.month)
        counts[key] = counts.get(key, 0) + 1

    first_row = 22
    for row_index, year in enumerate(range(first_year, last_year + 1), start=first_row):
        ws.cell(row=row_index, column=1, value=year).font = Font(bold=True, size=9)
        total = 0
        for month in range(1, 13):
            value = counts.get((year, month), 0)
            total += value
            ws.cell(row=row_index, column=month + 1, value=value).alignment = Alignment(horizontal="center")
        ws.cell(row=row_index, column=14, value=total).font = Font(size=9, bold=True)

    last_row_heat = first_row + (last_year - first_year)
    ws.conditional_formatting.add(
        f"B{first_row}:M{last_row_heat}",
        ColorScaleRule(start_type="num", start_value=0, start_color="FFFFFF",
                       mid_type="num", mid_value=2, mid_color="BDD7EE",
                       end_type="num", end_value=8, end_color="2E75B6"),
    )
    ws.conditional_formatting.add(
        f"N{first_row}:N{last_row_heat}",
        DataBarRule(start_type="num", start_value=0, end_type="max", color="4F81BD"),
    )
    ws.column_dimensions["A"].width = 8
    for col in range(2, 15):
        ws.column_dimensions[get_column_letter(col)].width = 6
    ws.freeze_panes = f"B{first_row}"

    dv_year = DataValidation(
        type="list",
        formula1=f"=Donnees!$T$2:$T${(last_year - first_year) + 2}",
        allow_blank=False,
    )
    dv_year.prompt = f"Choisissez l'année ({first_year} à {last_year})."
    ws.add_data_validation(dv_year)
    dv_year.add(ws["B2"])
    return ws


def _build_gantt_legacy(wb, session: Session, first_year: int = 1957, last_year: int = 2032) -> Worksheet:
    ws = wb.create_sheet("Gantt")
    ws.sheet_view.showGridLines = False
    ws["A1"] = f"Frise chronologique des missions (1957-{last_year})"
    ws["A1"].font = TITLE
    ws["A2"] = (
        "Phases documentées : conception, développement, préparation, lancement, opérations. "
        "Une phase sans date reste vide : aucune position n'est inventée. "
        "Les missions sans date de lancement sont listées sous la frise, jamais placées sur une année."
    )
    ws["A2"].font = NOTE
    ws.merge_cells("A2:N2")

    _style_header(
        ws, 4,
        ["ID", "Mission", "Agence", "Début", "Fin", "Année début", "Année fin", "Statut",
         "Conception", "Développement", "Préparation", "Lancement", "Opérations", "Prévu"],
    )
    for offset, year in enumerate(range(first_year, last_year + 1)):
        cell = ws.cell(row=4, column=15 + offset, value=year)
        cell.fill = HEADER_FILL
        cell.font = Font(color="FFFFFF", size=8)
        cell.alignment = Alignment(horizontal="center", text_rotation=90)
        cell.border = BORDER
    ws.row_dimensions[4].height = 42

    phases: dict[int, dict[str, tuple[int | None, int | None]]] = {}
    for phase in session.scalars(select(MissionPhase)):
        phases.setdefault(phase.mission_id, {})[phase.phase] = (
            phase.start_date.year if phase.start_date else None,
            phase.end_date.year if phase.end_date else None,
        )

    rows: list[dict] = []
    undated: list[dict] = []
    today_year = datetime.utcnow().year
    for mission in session.scalars(select(Mission).order_by(Mission.launch_actual_at)):
        start = mission.launch_actual_at or mission.launch_planned_at
        agency = ""
        if mission.lead_organisation_id:
            org = session.get(Organisation, mission.lead_organisation_id)
            agency = (org.acronym or org.name) if org else ""
        if start is None:
            undated.append(
                {
                    "id": mission.id,
                    "name": mission.name,
                    "agency": agency or "Non renseignée",
                    "status": mission.status,
                    "objective": (mission.objectives_primary or "")[:120],
                }
            )
            continue
        planned = mission.launch_actual_at is None
        end = mission.end_actual_at
        if end is None and not planned:
            end = date(today_year, 12, 31)
        if end is None:
            end = start
        phase_map = phases.get(mission.id, {})
        conception = phase_map.get("conception", (None, None))[0]
        development = phase_map.get("developpement", (None, None))[0]
        preparation = phase_map.get("preparation", (None, None))[0]
        launch_year = phase_map.get("lancement", (start.year, None))[0]
        operations = phase_map.get("operations", (start.year, None))[0]
        if conception is None and mission.announced_at:
            conception = mission.announced_at.year
        if development is None and (mission.development_start_at or mission.approved_at):
            development = (mission.development_start_at or mission.approved_at).year
        rows.append(
            {
                "id": mission.id,
                "name": mission.name,
                "agency": agency or "Non renseignée",
                "start": start,
                "end": end,
                "start_year": start.year,
                "end_year": max(start.year, end.year),
                "status": mission.status,
                "conception": conception,
                "development": development,
                "preparation": preparation,
                "launch": launch_year,
                "operations": operations,
                "planned": planned,
            }
        )

    for row_index, row in enumerate(rows, start=5):
        values = [
            row["id"], row["name"], row["agency"], row["start"].isoformat(), row["end"].isoformat(),
            row["start_year"], row["end_year"], row["status"], row["conception"], row["development"],
            row["preparation"], row["launch"], row["operations"], "prévu" if row["planned"] else "",
        ]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=column, value=value)
            cell.font = SMALL
            cell.border = BORDER

    if rows:
        last_row = 4 + len(rows)
        last_col = 16 + (last_year - first_year)
        year_range = f"O5:{get_column_letter(last_col)}{last_row}"

        # Phases fixes, prioritaires sur les barres d'operations.
        for phase_key, index in (("conception", 9), ("developpement", 10), ("preparation", 11)):
            color = PHASE_STYLES[phase_key][0]
            next_col = {"conception": 10, "developpement": 11, "preparation": 12}[phase_key]
            ws.conditional_formatting.add(
                year_range,
                FormulaRule(
                    formula=[
                        f'AND(${get_column_letter(index)}5<>"",O$4>=${get_column_letter(index)}5,'
                        f'O$4<IF(${get_column_letter(next_col)}5<>"",${get_column_letter(next_col)}5,$F5))'
                    ],
                    fill=PatternFill("solid", fgColor=color),
                    stopIfTrue=True,
                ),
            )
        ws.conditional_formatting.add(
            year_range,
            FormulaRule(
                formula=['AND($L5<>"",O$4>=$L5,O$4<=$G5)'],
                fill=PatternFill("solid", fgColor=PHASE_STYLES["lancement"][0]),
                stopIfTrue=True,
            ),
        )
        for idx, agency in enumerate(sorted({r["agency"] for r in rows})):
            color = agency_color(agency, idx)
            ws.conditional_formatting.add(
                year_range,
                FormulaRule(
                    formula=[f'AND($M5<>"",$C5="{agency}",O$4>=$M5,O$4<=$G5)'],
                    fill=PatternFill("solid", fgColor=color),
                    stopIfTrue=False,
                ),
            )
        ws.conditional_formatting.add(
            year_range,
            FormulaRule(
                formula=['AND($N5="prévu",O$4>=$F5,O$4<=$G5)'],
                fill=PatternFill("lightUp", fgColor="A6A6A6"),
                stopIfTrue=False,
            ),
        )
        ws.conditional_formatting.add(
            year_range,
            FormulaRule(
                formula=["AND(O$4=YEAR(TODAY()),$F5<=O$4,$G5>=O$4)"],
                font=Font(bold=True, color="C00000"),
                stopIfTrue=False,
            ),
        )

    ws.column_dimensions["B"].width = 38
    ws.column_dimensions["C"].width = 14
    for col in range(4, 15):
        ws.column_dimensions[get_column_letter(col)].width = 12
    for col in range(15, 16 + (last_year - first_year)):
        ws.column_dimensions[get_column_letter(col)].width = 3.2
    ws.freeze_panes = "D5"

    # Missions sans date : bloc separe, aucune colonne d'annee remplie.
    block = max(7, 4 + len(rows) + 3)
    ws.cell(row=block, column=1, value="Missions sans date de lancement (non placées sur la frise)").font = SUBTITLE
    ws.cell(
        row=block + 1, column=1,
        value="Ces missions restent consultables ; aucune année n'est inventée. Le calendrier ne les affiche pas.",
    ).font = NOTE
    _style_header(ws, block + 2, ["ID", "Mission", "Agence", "Statut", "Objectif initial"], start_col=1)
    for offset, mission_row in enumerate(undated, start=block + 3):
        values = [mission_row["id"], mission_row["name"], mission_row["agency"],
                  mission_row["status"], mission_row["objective"]]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=offset, column=column, value=value)
            cell.font = SMALL
            cell.border = BORDER
    return ws


def build_agenda(wb, events: list[CalendarEvent], mission_row_map: dict[str, int]) -> Worksheet:
    ws = wb.create_sheet("Agenda")
    ws.sheet_view.showGridLines = False
    ws["A1"] = "Agenda chronologique complet"
    ws["A1"].font = TITLE
    ws["A2"] = (
        "Toutes les étapes datées, du 4 octobre 1957 aux événements futurs. "
        "Filtrez avec les listes de chaque colonne ; les liens ouvrent la fiche dans la feuille Missions."
    )
    ws["A2"].font = NOTE
    headers = ["Date", "Précision", "Mission", "Agence", "Type", "Événement", "Qualification",
               "Confirmation", "Destination", "Source", "Niveau", "Fuseau", "Lien"]
    _style_header(ws, 4, headers)

    for i, event in enumerate(events, start=5):
        values = [
            event.date_affichee, event.precision, event.mission, event.agency, event.event_type,
            event.name, event.qualifier, event.confirmation, event.destination, event.source,
            event.level, event.timezone,
        ]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=i, column=column, value=value)
            cell.font = SMALL
            cell.border = BORDER
        row_target = mission_row_map.get(event.mission_slug)
        link = ws.cell(row=i, column=13, value="Ouvrir" if row_target else "")
        if row_target:
            link.hyperlink = f"#Missions!A{row_target}"
            link.font = Font(size=9, color="1F4E79", underline="single")
        link.border = BORDER

    last = 4 + len(events)
    ws.auto_filter.ref = f"A4:M{last}"
    ws.freeze_panes = "A5"
    widths = [12, 10, 30, 14, 20, 48, 24, 14, 22, 40, 8, 12, 9]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    return ws


def build_filters_legend(
    wb, events: list[CalendarEvent], undated_count: int, events_total: int | None = None
) -> Worksheet:
    ws = wb.create_sheet("Filtres")
    ws.sheet_view.showGridLines = False
    ws["A1"] = "Filtres, couleurs et conventions"
    ws["A1"].font = TITLE
    ws["A3"] = "Navigation et filtres du calendrier"
    ws["A3"].font = SUBTITLE
    notes = [
        "1. Choisissez l'année (K2) puis le mois (M2) : le mois affiché B2 est calculé.",
        "2. Les six filtres (agence, type, confirmation, mission, destination, qualification) recalculent un drapeau par événement.",
        "3. La grille et l'agenda ne montrent que les événements dont le drapeau vaut 1 : les autres sont retirés, pas grisés.",
        "4. Le compteur H3 donne le nombre réel d'événements correspondant au mois et aux filtres.",
        "5. La feuille Agenda reste une liste complète, filtrable par colonne (AutoFilter).",
        "6. Une date modifiée en base est répercutée au prochain export du classeur.",
        "7. L'horizon est calculé depuis la base : il s'étend automatiquement au-delà de 2032.",
        f"8. {undated_count} mission(s) sans date de lancement restent dans le catalogue et sont listées sous le Gantt, sans année inventée.",
        f"9. {events_total if events_total is not None else len(events)} événement(s) en base, "
        f"{len(events)} daté(s) : un événement au mois, à l'année ou sans date exacte "
        "reste dans la feuille Evenements et dans l'Agenda avec sa precision, mais n'est pas "
        "placé sur un jour de la grille.",
    ]
    for i, text in enumerate(notes, start=4):
        ws.cell(row=i, column=1, value=text).font = Font(size=10)

    row = 14
    ws.cell(row=row, column=1, value="Couleurs par agence").font = SUBTITLE
    _style_header(ws, row + 1, ["Agence", "Couleur", "Événements"])
    counts = {}
    for event in events:
        counts[event.agency] = counts.get(event.agency, 0) + 1
    for offset, (agency, count) in enumerate(sorted(counts.items()), start=row + 2):
        ws.cell(row=offset, column=1, value=agency)
        ws.cell(row=offset, column=2, value="").fill = PatternFill(
            "solid", fgColor=agency_color(agency, offset)
        )
        ws.cell(row=offset, column=3, value=count)

    row = row + 3 + len(counts)
    ws.cell(row=row, column=1, value="Phases du Gantt").font = SUBTITLE
    _style_header(ws, row + 1, ["Phase", "Couleur"])
    for offset, (phase, (color, label)) in enumerate(PHASE_STYLES.items(), start=row + 2):
        ws.cell(row=offset, column=1, value=label)
        ws.cell(row=offset, column=2, value="").fill = PatternFill("solid", fgColor=color)

    row = row + 3 + len(PHASE_STYLES) + 2
    ws.cell(row=row, column=1, value="Couleurs par catégorie d'événement").font = SUBTITLE
    _style_header(ws, row + 1, ["Type", "Couleur"])
    for offset, event_type in enumerate(sorted({e.event_type for e in events}), start=row + 2):
        ws.cell(row=offset, column=1, value=event_type)
        ws.cell(row=offset, column=2, value="").fill = PatternFill(
            "solid", fgColor=EVENT_COLORS.get(event_type, "D9D9D9")
        )

    row = row + 3 + len({e.event_type for e in events}) + 2
    ws.cell(row=row, column=1, value="Niveau de confiance des dates").font = SUBTITLE
    _style_header(ws, row + 1, ["Symbole", "Libellé", "Qualification en base"])
    for offset, (qualifier, (symbol, color, label)) in enumerate(CONFIDENCE.items(), start=row + 2):
        symbol_cell = ws.cell(row=offset, column=1, value=symbol)
        symbol_cell.font = Font(bold=True, color="FFFFFF")
        symbol_cell.fill = PatternFill("solid", fgColor=color)
        ws.cell(row=offset, column=2, value=label)
        ws.cell(row=offset, column=3, value=qualifier)

    ws.column_dimensions["A"].width = 52
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 30
    return ws


def build_gantt(
    wb,
    session: Session,
    first_year: int = 1957,
    last_year: int | None = None,
) -> Worksheet:
    """Frise dynamique, sans date de fin inventee pour une mission en cours.

    ``Fin réelle`` reste vide si elle n'est pas documentee. ``Borne graphique``
    est la seule valeur utilisee pour dessiner la barre ; pour une mission en
    cours elle vaut la date du jour, sans etre enregistree dans la base.
    """
    last_year = last_year or horizon_year(session, event_feed(session))
    today = date.today()
    ws = wb.create_sheet("Gantt")
    ws.sheet_view.showGridLines = False
    ws["A1"] = f"Frise chronologique des missions (1957-{last_year})"
    ws["A1"].font = TITLE
    ws["A2"] = (
        "Phases documentées : conception, développement, préparation, lancement, opérations. "
        "Une phase sans date reste vide : aucune position n'est inventée. "
        "La borne graphique d'une mission en cours s'arrête à aujourd'hui et n'est pas une date de fin. "
        "Les missions sans date de lancement sont listées sous la frise, jamais placées sur une année."
    )
    ws["A2"].font = NOTE
    ws.merge_cells("A2:P2")

    _style_header(
        ws,
        4,
        [
            "ID", "Mission", "Agence", "Début", "Fin réelle", "Borne graphique",
            "Année début", "Année fin", "Statut", "Conception", "Développement",
            "Préparation", "Lancement", "Opérations", "Prévu",
        ],
    )
    for offset, year in enumerate(range(first_year, last_year + 1)):
        cell = ws.cell(row=4, column=16 + offset, value=year)
        cell.fill = HEADER_FILL
        cell.font = Font(color="FFFFFF", size=8)
        cell.alignment = Alignment(horizontal="center", text_rotation=90)
        cell.border = BORDER
    ws.row_dimensions[4].height = 42

    phases: dict[int, dict[str, tuple[int | None, int | None]]] = {}
    for phase in session.scalars(select(MissionPhase)):
        phases.setdefault(phase.mission_id, {})[phase.phase] = (
            phase.start_date.year if phase.start_date else None,
            phase.end_date.year if phase.end_date else None,
        )

    ongoing = {"en-cours", "en-vol", "prolongee"}
    rows: list[dict] = []
    undated: list[dict] = []
    for mission in session.scalars(select(Mission).order_by(Mission.launch_actual_at)):
        start = mission.launch_actual_at or mission.launch_planned_at
        agency = ""
        if mission.lead_organisation_id:
            org = session.get(Organisation, mission.lead_organisation_id)
            agency = (org.acronym or org.name) if org else ""
        if start is None:
            undated.append(
                {
                    "id": mission.id,
                    "name": mission.name,
                    "agency": agency or "Non renseignée",
                    "status": mission.status,
                    "objective": (mission.objectives_primary or "")[:120],
                }
            )
            continue
        planned = mission.launch_actual_at is None
        real_end = mission.end_actual_at
        if planned:
            display_end = mission.end_planned_at or start
        elif real_end:
            display_end = real_end
        elif mission.status in ongoing:
            display_end = today
        else:
            display_end = start
        display_end = max(start, display_end)
        phase_map = phases.get(mission.id, {})
        conception = phase_map.get("conception", (None, None))[0]
        development = phase_map.get("developpement", (None, None))[0]
        preparation = phase_map.get("preparation", (None, None))[0]
        launch_year = phase_map.get("lancement", (start.year, None))[0]
        operations = phase_map.get("operations", (None, None))[0]
        if conception is None and mission.announced_at:
            conception = mission.announced_at.year
        if development is None and (mission.development_start_at or mission.approved_at):
            development = (mission.development_start_at or mission.approved_at).year
        rows.append(
            {
                "id": mission.id,
                "name": mission.name,
                "agency": agency or "Non renseignée",
                "start": start,
                "real_end": real_end,
                "display_end": display_end,
                "start_year": start.year,
                "end_year": max(start.year, display_end.year),
                "status": mission.status,
                "conception": conception,
                "development": development,
                "preparation": preparation,
                "launch": launch_year,
                "operations": operations,
                "planned": planned,
                "ongoing": mission.status in ongoing and not real_end and not planned,
            }
        )

    for row_index, row in enumerate(rows, start=5):
        values = [
            row["id"], row["name"], row["agency"], row["start"].isoformat(),
            row["real_end"].isoformat() if row["real_end"] else None,
            row["display_end"].isoformat(), row["start_year"], row["end_year"],
            row["status"], row["conception"], row["development"], row["preparation"],
            row["launch"], row["operations"],
            "prévu" if row["planned"] else ("en cours" if row["ongoing"] else ""),
        ]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=column, value=value)
            cell.font = SMALL
            cell.border = BORDER

    if rows:
        last_row = 4 + len(rows)
        last_col = 15 + (last_year - first_year)
        year_range = f"P5:{get_column_letter(last_col)}{last_row}"

        for phase_key, start_col in (("conception", "J"), ("developpement", "K"), ("preparation", "L")):
            color = PHASE_STYLES[phase_key][0]
            next_col = {"conception": "K", "developpement": "L", "preparation": "M"}[phase_key]
            ws.conditional_formatting.add(
                year_range,
                FormulaRule(
                    formula=[
                        f'AND(${start_col}5<>"",P$4>=${start_col}5,'
                        f'P$4<IF(${next_col}5<>"",${next_col}5,$H5))'
                    ],
                    fill=PatternFill("solid", fgColor=color),
                    stopIfTrue=True,
                ),
            )
        ws.conditional_formatting.add(
            year_range,
            FormulaRule(
                formula=['AND($M5<>"",P$4>=$M5,P$4<=$H5)'],
                fill=PatternFill("solid", fgColor=PHASE_STYLES["lancement"][0]),
                stopIfTrue=True,
            ),
        )
        ws.conditional_formatting.add(
            year_range,
            FormulaRule(
                formula=['AND($N5<>"",P$4>=$N5,P$4<=$H5)'],
                fill=PatternFill("solid", fgColor="D9E2F3"),
                stopIfTrue=False,
            ),
        )
        for idx, agency in enumerate(sorted({r["agency"] for r in rows})):
            color = agency_color(agency, idx)
            ws.conditional_formatting.add(
                year_range,
                FormulaRule(
                    formula=[f'AND($G5<=P$4,P$4<=$H5,$C5="{agency}")'],
                    fill=PatternFill("solid", fgColor=color),
                    stopIfTrue=False,
                ),
            )
        ws.conditional_formatting.add(
            year_range,
            FormulaRule(
                formula=['AND($O5="prévu",P$4>=$G5,P$4<=$H5)'],
                fill=PatternFill("lightUp", fgColor="A6A6A6"),
                stopIfTrue=False,
            ),
        )
        ws.conditional_formatting.add(
            year_range,
            FormulaRule(
                formula=["AND(P$4=YEAR(TODAY()),$G5<=P$4,$H5>=P$4)"],
                font=Font(bold=True, color="C00000"),
                stopIfTrue=False,
            ),
        )

    ws.column_dimensions["B"].width = 38
    ws.column_dimensions["C"].width = 14
    for col in ("D", "E", "F"):
        ws.column_dimensions[col].width = 13
    for col in range(7, 16):
        ws.column_dimensions[get_column_letter(col)].width = 12
    for col in range(16, 16 + (last_year - first_year)):
        ws.column_dimensions[get_column_letter(col)].width = 3.2
    ws.freeze_panes = "D5"
    # La frise reste lisible en impression : colonnes de contexte repetees.
    ws.print_title_cols = "A:F"
    ws.print_title_rows = "1:4"

    block = max(7, 4 + len(rows) + 3)
    ws.cell(row=block, column=1, value="Missions sans date de lancement (non placées sur la frise)").font = SUBTITLE
    ws.cell(
        row=block + 1,
        column=1,
        value="Ces missions restent consultables ; aucune année n'est inventée. Le calendrier ne les affiche pas.",
    ).font = NOTE
    _style_header(ws, block + 2, ["ID", "Mission", "Agence", "Statut", "Objectif initial"], start_col=1)
    for offset, mission_row in enumerate(undated, start=block + 3):
        values = [mission_row["id"], mission_row["name"], mission_row["agency"],
                  mission_row["status"], mission_row["objective"]]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=offset, column=column, value=value)
            cell.font = SMALL
            cell.border = BORDER
    return ws


def build_all(wb, session: Session) -> None:
    events = event_feed(session)
    rows = mission_rows(session)
    mission_row_map = {row["slug"]: index + 2 for index, row in enumerate(rows)}
    horizon = horizon_year(session, events)
    months = month_range(events, end_year=horizon)
    last_row = max(len(events) + 1, 2)
    default_month = _month_key(date.today())
    default_year = date.today().year
    undated_count = sum(1 for row in rows if not row["lancement"] and not row["lancement_prevu"])

    build_calendar(wb, events, months, last_row, default_month, horizon)
    build_year_view(wb, events, last_row, default_year, 1957, horizon)
    build_gantt(wb, session, 1957, horizon)
    build_agenda(wb, events, mission_row_map)
    total_events = len(list(session.scalars(select(Event))))
    build_filters_legend(wb, events, undated_count, total_events)
    build_donnees(wb, events, mission_row_map, months, horizon)
