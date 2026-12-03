"""Interface web de l'Atlas Spatial Mondial (Streamlit).

Vue de consultation uniquement : la base SQLite reste la source de verite.
Lancement : streamlit run web/app.py
"""

from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd
import streamlit as st
from sqlalchemy import select

from atlas import __version__
from atlas.config import OBJECT_ABSENCE_REASONS, SOURCE_LEVELS, get_settings
from atlas.dates import format_date
from atlas.db import create_session_factory, open_db
from atlas.models import Mission
from atlas.repository import (
    agency_rows,
    alert_rows,
    anomaly_rows,
    candidate_rows,
    change_rows,
    dashboard_metrics,
    event_rows,
    instrument_rows,
    mission_detail,
    mission_rows,
    object_rows,
    reference_rows,
    run_rows,
    source_rows,
    upcoming_events,
)
from atlas.audit.coverage import build_report

st.set_page_config(
    page_title="Atlas Spatial Mondial",
    page_icon="🛰️",
    layout="wide",
    initial_sidebar_state="expanded",
)

CSS = """
<style>
:root { --atlas-accent:#4FA3FF; --atlas-border:rgba(79,163,255,.18); }
.stApp {
  background:
    radial-gradient(1200px 600px at 15% -10%, rgba(45,96,168,.28), transparent 60%),
    radial-gradient(900px 500px at 95% 0%, rgba(120,60,180,.18), transparent 55%),
    linear-gradient(180deg,#070C17 0%,#05080F 100%);
}
section[data-testid="stSidebar"] { border-right:1px solid var(--atlas-border); background:#080E1B; }
h1, h2, h3 { letter-spacing:.01em; }
.atlas-kicker { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:.72rem;
  letter-spacing:.22em; text-transform:uppercase; color:#7FB2F0; margin-bottom:.2rem; }
.atlas-title { font-size:2.05rem; font-weight:700; margin:0 0 .2rem 0; }
.atlas-sub { color:#8FA3BF; font-size:.92rem; margin-bottom:1.1rem; }
.atlas-card { border:1px solid var(--atlas-border); border-radius:14px; padding:14px 16px;
  background:linear-gradient(180deg,rgba(19,32,52,.72),rgba(12,20,34,.72)); }
.atlas-badge { display:inline-block; padding:.14rem .55rem; border-radius:999px; font-size:.72rem;
  border:1px solid rgba(255,255,255,.14); margin-right:.35rem; color:#CBD9EC; background:rgba(255,255,255,.04); }
.atlas-badge.ok { border-color:rgba(63,185,80,.5); color:#8CE99A; }
.atlas-badge.warn { border-color:rgba(224,165,38,.5); color:#FFD479; }
.atlas-badge.bad { border-color:rgba(209,36,47,.55); color:#FF9B9B; }
div[data-testid="stMetric"] { border:1px solid var(--atlas-border); border-radius:12px;
  padding:12px 14px; background:rgba(14,24,40,.6); }
div[data-testid="stMetricLabel"] { color:#8FA3BF; }
div[data-testid="stMetricValue"] { color:#EAF2FF; }
.stTabs [data-baseweb="tab"] { font-size:.86rem; letter-spacing:.04em; text-transform:uppercase; }
small, .stCaption { color:#8FA3BF; }
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


@st.cache_resource
def get_engine():
    # Lecture seule : le web ne cree ni schema ni backfill et ne peut pas
    # ecrire accidentellement dans la base.
    return open_db(get_settings().db_path, read_only=True)


def db_session():
    factory = create_session_factory(get_engine())
    return factory()


def badge(text: str, style: str = "") -> str:
    return f'<span class="atlas-badge {style}">{text}</span>'


def accord(nombre: int, singulier: str, pluriel: str) -> str:
    """Accorde un libelle au singulier ou au pluriel selon le nombre."""
    return f"{nombre} {singulier if nombre <= 1 else pluriel}"


def status_style(status: str) -> str:
    text = (status or "").lower()
    if any(t in text for t in ("echec", "annul", "abandon", "detruit")):
        return "bad"
    if any(t in text for t in ("actif", "en-cours", "prolongee", "succes", "terminee")):
        return "ok"
    return "warn"


with st.sidebar:
    st.markdown('<div class="atlas-kicker">Référentiel spatial</div>', unsafe_allow_html=True)
    st.markdown("## Atlas Spatial Mondial")
    st.caption("Depuis Spoutnik 1 · 4 octobre 1957")
    page = st.radio(
        "Navigation",
        ["Dashboard", "Missions", "Agences", "Instruments", "Calendrier mondial",
         "Registre des objets", "Atlas historique", "Centre de surveillance", "Registre des sources"],
        label_visibility="collapsed",
    )
    st.divider()
    with db_session() as s:
        side_metrics = dashboard_metrics(s)
    st.caption(
        f"{accord(side_metrics['missions_total'], 'mission', 'missions')} · "
        f"{accord(side_metrics['objects_total'], 'objet', 'objets')}\n\n"
        f"{accord(side_metrics['events_total'], 'événement', 'événements')} · "
        f"{accord(side_metrics['sources_total'], 'source', 'sources')}"
    )
    st.caption(f"v{__version__} · base locale SQLite")
    with st.expander("Méthode et limites"):
        st.markdown(
            "- Chaque fait important est relié à une source nommée (niveau A à D).\n"
            "- Une annonce ne vaut pas approbation : les nouveautés passent par une file de validation.\n"
            "- Les identifiants incertains restent vides plutôt que devinés.\n"
            "- Le catalogue n'est pas déclaré exhaustif : l'audit de couverture est public dans `docs/COVERAGE.md`."
        )


def header(kicker: str, title: str, subtitle: str) -> None:
    st.markdown(f'<div class="atlas-kicker">{kicker}</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="atlas-title">{title}</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="atlas-sub">{subtitle}</div>', unsafe_allow_html=True)


def dataframe(rows: list[dict], columns: dict[str, str] | None = None, height: int = 420) -> None:
    if not rows:
        st.info("Aucune donnée pour ces critères.")
        return
    frame = pd.DataFrame(rows)
    if columns:
        available = [c for c in columns if c in frame.columns]
        frame = frame[available].rename(columns={c: columns[c] for c in available})
    st.dataframe(frame, hide_index=True, width="stretch", height=height)


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------
if page == "Dashboard":
    header("Centre de contrôle", "Tableau de bord", "Volumes, santé des sources et changements récents du référentiel.")
    with db_session() as s:
        metrics = dashboard_metrics(s)
        upcoming = upcoming_events(s, days=365, limit=12)
        changes = change_rows(s)[:8]
        anomalies = anomaly_rows(s)[:8]
        sources = source_rows(s, only_checked=True)
        report = build_report(s)

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Missions", metrics["missions_total"])
    c2.metric("Actives", metrics["missions_actives"])
    c3.metric("Futures / annoncées", metrics["missions_futures"])
    c4.metric("Terminées", metrics["missions_terminees"])
    c5.metric("Échecs / annulées", metrics["missions_echecs"] + metrics["missions_annulees"])

    c6, c7, c8, c9, c10 = st.columns(5)
    c6.metric("Objets spatiaux", metrics["objects_total"])
    c7.metric("Événements", metrics["events_total"])
    c8.metric("Sources", metrics["sources_total"])
    c9.metric("Anomalies ouvertes", metrics["open_anomalies"])
    c10.metric("Candidats à valider", metrics["pending_candidates"])
    st.caption(
        f"{accord(metrics['orbital_launches'], 'tir orbital', 'tirs orbitaux')} toutes périodes, dont "
        f"{metrics['orbital_launches_1957_1964']} pour 1957-1964 · "
        f"{accord(metrics['ground_tests'], 'essai au sol', 'essais au sol')} (non comptés comme tirs) · "
        f"{accord(metrics['launches_total'], 'enregistrement de tentative', 'enregistrements de tentatives')}. "
        f"{accord(metrics['events_total'], 'événement', 'événements')} toutes périodes, dont "
        f"{metrics['events_1957_1964']} pour 1957-1964."
    )
    if metrics["missions_sans_date"]:
        st.caption(
            f"{metrics['missions_sans_date']} mission(s) sans date de lancement restent consultables au catalogue ; "
            "elles sont volontairement absentes du calendrier et du Gantt daté."
        )

    left, right = st.columns([1.15, 1])
    with left:
        st.subheader("Couverture par décennie")
        frame = pd.DataFrame(
            [{"Décennie": k, "Missions": v} for k, v in report["par_decennie"].items()]
        ).set_index("Décennie")
        st.bar_chart(frame, height=300, color="#4FA3FF")
        st.caption(report["methode"])
    with right:
        st.subheader("Prochains événements (12 mois)")
        if upcoming:
            dataframe(upcoming, {"date": "Date", "evenement": "Événement", "mission": "Mission",
                                 "qualification": "Qualification"}, height=300)
        else:
            st.info(
                "Aucun événement futur daté au catalogue. Le recensement des calendriers "
                "de lancement (Phase 6) alimentera cette vue ; l'absence actuelle est une lacune documentée, "
                "pas une absence d'activité spatiale."
            )
        st.caption("Une date prévisionnelle est affichée comme telle ; elle n'est jamais présentée comme confirmée.")

    st.subheader("Santé des sources contrôlées")
    if sources:
        df = pd.DataFrame(sources)[["titre", "niveau", "http", "derniere_verification", "etat"]]
        st.dataframe(df, hide_index=True, width="stretch", height=240)
    else:
        st.info("Aucune source contrôlée pour l'instant. Lancez `python scripts/collect.py --collector sources`.")

    c11, c12 = st.columns(2)
    with c11:
        st.subheader("Changements récents")
        dataframe(changes, {"entite": "Entité", "champ": "Champ", "ancienne_valeur": "Ancienne",
                            "nouvelle_valeur": "Nouvelle", "detecte_le": "Détecté le",
                            "revue": "Revue"}, height=260)
    with c12:
        st.subheader("Anomalies à traiter")
        dataframe(anomalies, {"type": "Type", "priorite": "Priorité", "titre": "Anomalie",
                              "statut": "Statut"}, height=260)

# --------------------------------------------------------------------------
# Missions
# --------------------------------------------------------------------------
elif page == "Missions":
    header("Catalogue A", "Missions et programmes", "Recherche et filtres combinables, puis fiche détaillée avec chronologie et sources.")
    with db_session() as s:
        ref = reference_rows(s)
        all_rows = mission_rows(s)
        statuses = sorted({r["statut"] for r in all_rows if r["statut"]})
        agencies = sorted({(r["agence_sigle"] or r["agence"]) for r in all_rows if r["agence"]})
        categories = sorted({r["categorie"] for r in all_rows if r["categorie"]})
        destinations = [d["nom"] for d in ref["destinations"]]

        f1, f2, f3, f4 = st.columns([1.4, 1, 1, 1])
        search = f1.text_input("Recherche (nom, acronyme, alias)", "")
        status_filter = f2.multiselect("Statut", statuses)
        agency_filter = f3.multiselect("Agence (sigle ou nom)", agencies)
        category_filter = f4.multiselect("Catégorie", categories)
        f5, f6 = st.columns([1, 1])
        destination_filter = f5.multiselect("Destination", destinations)
        years = [r["lancement"][:4] for r in all_rows if r.get("lancement")]
        year_range = None
        if years:
            year_min = min(int(y) for y in years)
            year_max = max(2030, max(int(y) for y in years))
            # Streamlit refuse un curseur dont les deux bornes sont egales : avec
            # un catalogue reduit a une seule annee, on elargit d'un an de chaque
            # cote plutot que de laisser la page echouer.
            if year_min == year_max:
                year_min -= 1
                year_max += 1
            year_range = f6.slider(
                "Période de lancement", year_min, year_max, (year_min, year_max),
            )

        rows = all_rows
        if search:
            needle = search.lower()
            rows = [
                r for r in rows
                if needle in (r["nom"] or "").lower()
                or needle in (r.get("nom_officiel") or "").lower()
                or needle in (r.get("acronyme") or "").lower()
            ]
        if status_filter:
            rows = [r for r in rows if r["statut"] in status_filter]
        if agency_filter:
            rows = [r for r in rows if (r["agence_sigle"] or r["agence"]) in agency_filter]
        if category_filter:
            rows = [r for r in rows if r["categorie"] in category_filter]
        if destination_filter:
            rows = [r for r in rows if r["destination"] in destination_filter]
        if year_range:
            start, end = year_range

            def in_range(r):
                # Une mission sans date reste au catalogue : le filtre de période ne
                # doit jamais la faire disparaître (elle n'a simplement pas d'année).
                if not r.get("lancement"):
                    return True
                return start <= int(r["lancement"][:4]) <= end

            rows = [r for r in rows if in_range(r)]

        st.caption(f"{len(rows)} mission(s) correspondent aux critères.")
        dataframe(rows, {
            "nom": "Mission", "agence_sigle": "Agence", "pays": "Pays", "categorie": "Catégorie",
            "destination": "Destination", "statut": "Statut", "lancement": "Lancement",
            "programme": "Programme", "confiance": "Conf.",
        }, height=340)

        st.divider()
        st.subheader("Fiche mission")
        slugs = {f"{r['nom']} — {r['slug']}": r["slug"] for r in rows}
        if not slugs:
            st.info("Sélectionnez des critères plus larges pour afficher une fiche.")
        else:
            choice = st.selectbox("Mission à ouvrir", list(slugs))
            detail = mission_detail(s, slugs[choice])
            if detail:
                mission: Mission = detail["mission"]
                st.markdown(f"### {mission.name}")
                badges = badge(mission.status, status_style(mission.status))
                if mission.outcome:
                    badges += badge(f"issue : {mission.outcome}", status_style(mission.outcome))
                badges += badge(f"confiance {mission.confidence}")
                if mission.phase:
                    badges += badge(mission.phase)
                st.markdown(badges, unsafe_allow_html=True)
                if mission.official_name and mission.official_name != mission.name:
                    st.caption(f"Nom officiel : {mission.official_name}")
                st.write(mission.description or "Description non renseignée.")

                m1, m2, m3, m4 = st.columns(4)
                m1.metric(
                    "Lancement",
                    format_date(mission.launch_actual_at, mission.launch_actual_precision)
                    or "sans date",
                )
                m2.metric(
                    "Fin",
                    format_date(mission.end_actual_at, mission.end_actual_precision) or "—",
                )
                m3.metric("Agence principale", detail["agence"].acronym if detail["agence"] else "—")
                m4.metric("Destination", detail["destination"].name if detail["destination"] else "—")
                ground_tests = [
                    launch for launch in mission.launches
                    if launch.launch_type == "essai-au-sol"
                ]
                if ground_tests and not mission.launch_actual_at:
                    test_date = format_date(
                        ground_tests[0].launch_datetime_utc.date()
                        if ground_tests[0].launch_datetime_utc else None,
                        ground_tests[0].date_precision,
                    )
                    st.info(
                        f"Aucun lancement effectif : un essai au sol est enregistré le {test_date or 'date non établie'}. "
                        "Il n'est pas compté comme un tir orbital ; aucune date de lancement n'est inventée."
                    )
                elif not mission.launch_actual_at and not mission.launch_planned_at:
                    st.info(
                        "Mission sans date de lancement : elle reste au catalogue et dans cette fiche, "
                        "mais n'est pas placée sur le calendrier. Aucune date n'est inventée."
                    )

                onglet_objectifs, onglet_instruments, onglet_deroulement, onglet_doc = st.tabs(
                    ["Objectifs", "Instruments", "Déroulement & résultats", "Documentation"]
                )
                with onglet_objectifs:
                    if detail["objectifs"]:
                        st.dataframe(
                            pd.DataFrame(detail["objectifs"])[
                                ["etape", "type", "objectif", "source", "confiance"]
                            ].rename(columns={"etape": "Étape", "type": "Type", "objectif": "Objectif",
                                              "source": "Source", "confiance": "Conf."}),
                            hide_index=True, width="stretch",
                        )
                    else:
                        st.write(mission.objectives_primary or "Objectifs non renseignés.")
                    if mission.science_questions:
                        st.markdown("**Questions scientifiques**")
                        st.write(mission.science_questions)
                    if detail["partenaires"]:
                        st.markdown("**Partenaires et rôles**")
                        for partner in detail["partenaires"]:
                            st.markdown(f"- {partner['organisation']} — {partner['role']} ({partner['note'] or 'sans note'})")

                with onglet_instruments:
                    if detail["instruments"]:
                        st.dataframe(
                            pd.DataFrame(detail["instruments"])[
                                ["nom", "acronyme", "classe_label", "type", "parent", "statut", "plateforme", "developpeurs", "source"]
                            ].rename(columns={"nom": "Instrument", "acronyme": "Sigle", "type": "Type",
                                              "classe_label": "Classe", "parent": "Parent",
                                              "statut": "Statut", "plateforme": "Plateforme",
                                              "developpeurs": "Développeur(s)", "source": "Source"}),
                            hide_index=True, width="stretch",
                        )
                        st.caption("Un instrument n'est inventé ni par type de mission ni par analogie. Son statut est celui de la source datée.")
                    else:
                        st.info(
                            "Aucun instrument n'est documenté dans les sources disponibles pour cette mission. "
                            "Cette lacune n'est pas complétée par analogie."
                        )

                with onglet_deroulement:
                    if mission.launches:
                        st.markdown("**Tentatives et essais enregistrés**")
                        st.dataframe(
                            pd.DataFrame([
                                {
                                    "Type": ("Essai au sol" if launch.launch_type == "essai-au-sol" else "Tir orbital"),
                                    "Date UTC": format_date(
                                        launch.launch_datetime_utc.date() if launch.launch_datetime_utc else None,
                                        launch.date_precision,
                                    ),
                                    "Statut": launch.status,
                                    "Lanceur": launch.vehicle,
                                    "Note": launch.notes,
                                }
                                for launch in mission.launches
                            ]),
                            hide_index=True, width="stretch",
                        )
                        if any(launch.launch_type == "essai-au-sol" for launch in mission.launches):
                            st.caption(
                                "Un essai au sol n'est pas un lancement effectif : il est exclu des tirs orbitaux "
                                "et ne crée aucun objet spatial."
                            )
                    for label, value in [
                        ("Déroulement", mission.operations_summary),
                        ("Architecture", mission.architecture_summary),
                        ("Résultats attendus", mission.expected_results),
                        ("Résultats obtenus", mission.results),
                        ("Lacunes documentaires", mission.information_gaps),
                    ]:
                        st.markdown(f"**{label}**")
                        st.write(value or "Non documenté dans les sources disponibles.")

                with onglet_doc:
                    if detail["liens"]:
                        for link in detail["liens"]:
                            badge_officiel = " · officiel" if link["officiel"] else " · secondaire"
                            st.markdown(
                                f"- [{link['titre']}]({link['url']}) — {link['type']}{badge_officiel} · "
                                f"{link['editeur'] or 'éditeur non renseigné'} · vérifié : {link['verifie_le'] or 'non vérifié'}"
                            )
                    else:
                        st.info("Aucun lien documentaire enregistré pour cette mission.")
                    st.caption("Les liens officiels et secondaires ne sont jamais confondus ; la date de vérification est affichée.")

                st.markdown("**Objets spatiaux associés**")
                if detail["objets"]:
                    st.dataframe(pd.DataFrame(detail["objets"]), hide_index=True, width="stretch")
                elif mission.object_absence_reason:
                    label = OBJECT_ABSENCE_REASONS.get(
                        mission.object_absence_reason, mission.object_absence_reason
                    )
                    st.info(f"Aucun objet spatial associé — motif : {label}.")
                    if mission.object_absence_note:
                        st.caption(mission.object_absence_note)
                else:
                    st.caption(
                        "Aucun objet spatial associé. L'absence est documentée mais son motif "
                        "n'est pas établi ; elle n'est pas bloquante."
                    )

                with st.expander("Historique des statuts et dates prévisionnelles"):
                    if detail["statuts"]:
                        st.markdown("**Changements de statut**")
                        st.dataframe(pd.DataFrame(detail["statuts"]), hide_index=True, width="stretch")
                    else:
                        st.caption("Aucun changement de statut documenté.")
                    if detail["dates_previsionnelles"]:
                        st.markdown("**Dates de lancement prévisionnelles successives**")
                        history_columns = [
                            "date_affichee", "precision", "statut", "type", "qualification",
                            "publication_source", "source", "remplacee", "raison", "confiance",
                        ]
                        st.dataframe(
                            pd.DataFrame(detail["dates_previsionnelles"])[history_columns].rename(
                                columns={
                                    "date_affichee": "Date annoncée", "precision": "Précision",
                                    "statut": "Statut", "type": "Type", "qualification": "Qualification",
                                    "publication_source": "Publication", "source": "Source",
                                    "remplacee": "Remplacée le", "raison": "Raison", "confiance": "Conf.",
                                }
                            ),
                            hide_index=True, width="stretch",
                        )
                    else:
                        st.caption("Aucune date prévisionnelle enregistrée.")
                    if detail["phases"]:
                        st.markdown("**Phases documentées**")
                        st.dataframe(pd.DataFrame(detail["phases"]), hide_index=True, width="stretch")
                    else:
                        st.caption("Aucune phase datée documentée.")

                st.markdown("**Chronologie**")
                if detail["evenements"]:
                    timeline = pd.DataFrame(detail["evenements"])[
                        ["date_affichee", "precision", "fuseau", "nom", "type", "qualification", "confirmation", "source"]
                    ].rename(columns={"date_affichee": "Date", "precision": "Précision", "fuseau": "Fuseau",
                                      "nom": "Étape", "type": "Type", "qualification": "Qualification",
                                      "confirmation": "Confirmation", "source": "Source"})
                    st.dataframe(timeline, hide_index=True, width="stretch", height=280)
                else:
                    st.caption("Aucune étape documentée. Aucune étape n'est inventée pour compléter.")

                with st.expander(f"Sources ({len(detail['citations'])})"):
                    for citation in detail["citations"]:
                        st.markdown(
                            f"- **{citation['champ']}** → [{citation['source']}]({citation['url']}) "
                            f"(niveau {citation['niveau']}) {citation['note'] or ''}"
                        )

# --------------------------------------------------------------------------
# Agences
# --------------------------------------------------------------------------
elif page == "Agences":
    header("Catalogue C", "Agences, laboratoires et entreprises", "Rôles, sites officiels, missions et programmes liés.")
    with db_session() as s:
        rows = agency_rows(s)
        missions = mission_rows(s)
    if not rows:
        st.info("Aucune organisation au catalogue.")
    else:
        search = st.text_input("Rechercher une organisation", "")
        filtered = [r for r in rows if not search or search.lower() in (r["nom"] or "").lower() or search.lower() in (r["sigle"] or "").lower()]
        st.caption(f"{len(filtered)} organisation(s). Le catalogue inclut les agences, instituts, laboratoires et entreprises documentés.")
        st.dataframe(
            pd.DataFrame(filtered)[["sigle", "nom", "type", "pays", "missions", "programmes", "site"]].rename(
                columns={"sigle": "Sigle", "nom": "Organisation", "type": "Type", "pays": "Pays",
                         "missions": "Missions", "programmes": "Programmes", "site": "Site"}
            ), hide_index=True, width="stretch", height=300,
        )
        selected_label = st.selectbox("Fiche organisation", [f"{r['sigle'] or r['nom']} — {r['nom']}" for r in filtered])
        selected = next(r for r in filtered if f"{r['sigle'] or r['nom']} — {r['nom']}" == selected_label)
        st.subheader(selected["nom"])
        st.write(selected["description"] or "Description non documentée.")
        st.caption(f"Type : {selected['type']} · pays : {selected['pays'] or 'non renseigné'} · site : {selected['site'] or 'non renseigné'}")
        st.markdown("**Missions liées (agence principale)**")
        linked = [m for m in missions if (m.get("agence_sigle") == selected["sigle"] or m.get("agence") == selected["nom"])]
        if linked:
            st.dataframe(pd.DataFrame(linked)[["nom", "statut", "destination"]], hide_index=True, width="stretch")
        else:
            st.caption("Aucune mission avec cette organisation comme agence principale. Les partenariats sont visibles dans les fiches mission.")
        st.markdown("**Documentation officielle**")
        if selected["site"]:
            st.markdown(f"- [Site officiel]({selected['site']})")
        for link in selected["liens"]:
            st.markdown(f"- [{link['titre']}]({link['url']}) — {link['type']} · {link['editeur'] or ''}")

# --------------------------------------------------------------------------
# Instruments
# --------------------------------------------------------------------------
elif page == "Instruments":
    header("Catalogue D", "Instruments et équipements", "Inventaire relié aux missions, plateformes, développeurs et sources.")
    with db_session() as s:
        rows = instrument_rows(s)
    if not rows:
        st.info("Aucun instrument documenté.")
    else:
        c1, c2 = st.columns([2, 1])
        search = c1.text_input("Rechercher (nom, sigle, type, classe)", "")
        statuses = sorted({r["statut"] for r in rows if r["statut"]})
        chosen_status = c2.multiselect("Statut", statuses)
        classes = sorted({r["classe_label"] for r in rows if r["classe_label"]})
        chosen_classes = c2.multiselect("Classe de charge utile", classes)
        filtered = rows
        if search:
            needle = search.lower()
            filtered = [r for r in filtered if needle in (r["nom"] or "").lower() or needle in (r["acronyme"] or "").lower() or needle in (r["type"] or "").lower() or needle in (r["classe_label"] or "").lower()]
        if chosen_status:
            filtered = [r for r in filtered if r["statut"] in chosen_status]
        if chosen_classes:
            filtered = [r for r in filtered if r["classe_label"] in chosen_classes]
        st.caption(f"{len(filtered)} instrument(s). Un statut « confirmé » ne signifie pas nécessairement opérationnel : le statut est celui de la source datée.")
        st.dataframe(
            pd.DataFrame(filtered)[["nom", "acronyme", "classe_label", "type", "parent", "statut", "missions", "plateformes", "developpeurs"]].rename(
                columns={"nom": "Instrument", "acronyme": "Sigle", "type": "Type",
                         "classe_label": "Classe", "parent": "Parent", "statut": "Statut",
                         "missions": "Mission(s)", "plateformes": "Plateforme(s)", "developpeurs": "Développeur(s)"}
            ), hide_index=True, width="stretch", height=320,
        )
        choice = st.selectbox("Fiche instrument", [f"{r['nom']} — {r['acronyme'] or ''}" for r in filtered])
        selected = next(r for r in filtered if f"{r['nom']} — {r['acronyme'] or ''}" == choice)
        st.subheader(selected["nom"])
        st.write(f"**Principe** — {selected['principe'] or 'non documenté'}")
        st.write(f"**Paramètre mesuré** — {selected['mesure'] or 'non documenté'}")
        st.write(f"**Objectif scientifique** — {selected['objectif'] or 'non documenté'}")
        st.write(f"**Classe** — {selected['classe_label'] or 'non documentée'} · **Parent** — {selected['parent'] or 'aucun'}")
        st.caption(f"Statut : {selected['statut']} · mission(s) : {selected['missions'] or 'non documentée'} · plateforme(s) : {selected['plateformes'] or 'non documentée'}")
        if selected["source_url"]:
            st.markdown(f"**Source** : [{selected['source']}]({selected['source_url']})")

# --------------------------------------------------------------------------
# Calendrier
# --------------------------------------------------------------------------
elif page == "Calendrier mondial":
    header("Calendrier", "Chronologie mondiale", "Vues par année, distinction explicite entre dates confirmées et prévisionnelles.")
    with db_session() as s:
        rows = event_rows(s)
    if not rows:
        st.info("Aucun événement au catalogue.")
    else:
        current_year = str(date.today().year)
        years = sorted({r["date"][:4] for r in rows if r["date"]} | {current_year})
        c1, c2, c3 = st.columns([1, 1, 2])
        year = c1.selectbox(
            "Année", ["Toutes"] + years,
            index=(years.index(current_year) + 1) if current_year in years else 0,
        )
        qualifiers = c2.multiselect("Qualification", sorted({r["qualification"] for r in rows if r["qualification"]}))
        only_confirmed = c3.checkbox("Uniquement les dates confirmées", value=False)

        filtered = rows
        if year != "Toutes":
            filtered = [r for r in filtered if (r["date"] or "").startswith(year)]
        if qualifiers:
            filtered = [r for r in filtered if r["qualification"] in qualifiers]
        if only_confirmed:
            filtered = [r for r in filtered if r["confirmation"] == "confirme"]

        st.caption(
            f"{len(filtered)} événement(s). Vert = confirmé, orange = prévisionnel, rouge = annulé. "
            "La couleur ne remplace jamais la qualification affichée. Un événement sans date exacte "
            "(Voyager 1, héliopause) reste listé avec une date vide : il n'est pas placé sur un jour inventé."
        )

        def mark(row):
            confirmation = row["confirmation"]
            if confirmation == "confirme":
                return "🟢"
            if confirmation in {"annule", "annulee"}:
                return "🔴"
            return "🟠"

        display = [
            {
                "": mark(r),
                                                "Date": r["date_affichee"],
                                "Précision": r["precision"],
                                "Fuseau": r["fuseau"] or "non établi",
                                "Événement": r["evenement"],
                "Mission": r["mission"],
                "Type": r["type"],
                "Qualification": r["qualification"],
                "Confirmation": r["confirmation"],
                "Source": r["source"],
            }
            for r in filtered
        ]
        st.dataframe(pd.DataFrame(display), hide_index=True, width="stretch", height=460)
        st.caption(
            "Vues semaine/mois : le filtrage par année et par qualification est opérationnel ; "
            "la vue calendrier graphique multi-échelles reste à construire (phase 9)."
        )

# --------------------------------------------------------------------------
# Objets
# --------------------------------------------------------------------------
elif page == "Registre des objets":
    header("Catalogue B", "Registre des objets spatiaux", "Objets physiques distincts des missions, avec identifiants COSPAR / NORAD et lien vers la mission.")
    with db_session() as s:
        rows = object_rows(s)
    search = st.text_input("Recherche par nom, COSPAR ou NORAD", "")
    types = sorted({r["type"] for r in rows if r["type"]})
    selected_types = st.multiselect("Type d'objet", types)
    filtered = rows
    if search:
        needle = search.lower()
        filtered = [
            r for r in filtered
            if needle in (r["nom"] or "").lower()
            or needle in (r["cospar"] or "").lower()
            or needle in (r["norad"] or "").lower()
        ]
    if selected_types:
        filtered = [r for r in filtered if r["type"] in selected_types]
    st.caption(
        f"{len(filtered)} objet(s). Le registre ne prétend pas recenser tous les débris : "
        "seuls les objets publiquement identifiables et documentés y entrent."
    )
    dataframe(filtered, {
        "nom": "Objet", "type": "Type", "cospar": "COSPAR", "norad": "NORAD",
        "operateur": "Opérateur", "mission": "Mission", "orbite": "Orbite",
        "statut": "Statut", "lance_le": "Lancé le",
    }, height=420)

# --------------------------------------------------------------------------
# Atlas historique
# --------------------------------------------------------------------------
elif page == "Atlas historique":
    header("Audit", "Atlas historique", "Navigation par décennie, agence et catégorie, avec la méthode de comptage affichée.")
    with db_session() as s:
        report = build_report(s)
        rows = mission_rows(s)
    decades = list(report["par_decennie"].keys())
    decade = st.selectbox("Décennie", decades, index=0)

    def decade_of(value: str | None) -> str:
        if not value:
            return "date inconnue"
        year = int(value[:4])
        if year <= 1959:
            return "1957-1959"
        if year >= 2030:
            return "2030 et au-dela"
        start = (year // 10) * 10
        return f"{start}-{start + 9}"

    subset = [r for r in rows if decade_of(r.get("lancement")) == decade]
    c1, c2, c3 = st.columns(3)
    c1.metric("Missions recensées", len(subset))
    c2.metric("Agences distinctes", len({r["agence_sigle"] or r["agence"] for r in subset if r["agence"]}))
    c3.metric("Catégories", len({r["categorie"] for r in subset if r["categorie"]}))

    st.subheader(f"Missions — {decade}")
    dataframe(subset, {"nom": "Mission", "agence_sigle": "Agence", "pays": "Pays",
                       "categorie": "Catégorie", "statut": "Statut", "lancement": "Lancement",
                       "destination": "Destination"}, height=320)
    if not subset:
        st.warning(
            "Aucune mission recensée pour cette décennie. C'est une lacune de collecte documentée, "
            "pas une preuve d'absence de missions : le recensement chronologique (phase 4) reste à mener."
        )

    st.divider()
    st.subheader("Indicateurs de couverture")
    tabs = st.tabs(["Par décennie", "Par agence", "Par pays", "Par catégorie", "Par statut"])
    for tab, key in zip(tabs, ["par_decennie", "par_agence", "par_pays", "par_categorie", "par_statut"]):
        with tab:
            frame = pd.DataFrame([{"Valeur": k, "Missions": v} for k, v in report[key].items()])
            st.dataframe(frame, hide_index=True, width="stretch", height=300)
    st.caption(report["methode"])
    for gap in report["lacunes"]:
        st.warning(gap)

# --------------------------------------------------------------------------
# Surveillance
# --------------------------------------------------------------------------
elif page == "Centre de surveillance":
    header("Exploitation", "Centre de surveillance", "Collectes, sources indisponibles, candidats à valider, anomalies et rappels.")
    with db_session() as s:
        runs = run_rows(s)
        anomalies = anomaly_rows(s)
        candidates = candidate_rows(s)
        alerts = alert_rows(s)
        sources = source_rows(s)

    tabs = st.tabs(["Collectes", "Candidats", "Anomalies", "Rappels", "Sources"])
    with tabs[0]:
        dataframe(runs, {"collecteur": "Collecteur", "debut": "Début", "statut": "Statut",
                         "http": "HTTP", "elements": "Éléments", "changements": "Changements",
                         "erreur": "Erreur", "note": "Note"}, height=360)
        st.caption(
            "Un succès sans changement et un échec sont deux statuts différents. "
            "Une source indisponible ne vaut jamais preuve d'annulation."
        )
    with tabs[1]:
        st.caption(
            "File de validation : aucune annonce ne crée automatiquement une mission. "
            "L'acceptation est une décision humaine documentée. Cette vue est en lecture seule : "
            "les décisions passent par `python scripts/review_candidate.py` (justification "
            "obligatoire, journalisée dans `change_log`)."
        )
        dataframe(candidates, {"type": "Type", "nom": "Nom", "source": "Source",
                               "reference": "Référence", "detecte_le": "Détecté le",
                               "statut": "Statut", "revu_le": "Revu le",
                               "note": "Décision"}, height=360)
    with tabs[2]:
        dataframe(anomalies, {"type": "Type", "priorite": "Priorité", "titre": "Anomalie",
                              "detail": "Détail", "statut": "Statut",
                              "detectee_le": "Détectée le"}, height=400)
    with tabs[3]:
        dataframe(alerts, {"mission": "Mission", "evenement": "Événement", "reperes": "Repère",
                           "prevue_pour": "Prévue pour", "salon": "Salon", "statut": "Statut",
                           "envoyee_le": "Envoyée le", "erreur": "Erreur"}, height=360)
        st.caption(
            "Rappels J-90 à H-1. Le mode simulation est actif par défaut : "
            "les messages sont écrits dans data/discord_outbox sans être envoyés."
        )
    with tabs[4]:
        dataframe(sources, {"titre": "Source", "niveau": "Niveau", "http": "HTTP",
                            "derniere_verification": "Dernier contrôle", "etat": "État",
                            "limites": "Limites"}, height=420)

# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------
else:
    header("Documentation", "Registre des sources", "Niveau A (primaire) à D (provisoire), couverture, limites et état technique.")
    with db_session() as s:
        rows = source_rows(s)
    levels = sorted({r["niveau"] for r in rows})
    selected = st.multiselect("Niveau de source", levels, default=levels)
    filtered = [r for r in rows if r["niveau"] in selected]
    st.caption(
        f"{len(filtered)} source(s). " + " · ".join(f"{k} : {v}" for k, v in SOURCE_LEVELS.items())
    )
    dataframe(filtered, {
        "slug": "Identifiant", "titre": "Source", "organisme": "Organisme", "niveau": "Niveau",
        "type": "Type", "couverture": "Couverture", "derniere_verification": "Dernier contrôle",
        "http": "HTTP", "limites": "Limites", "url": "URL",
    }, height=460)
    with st.expander("Politique documentaire"):
        st.markdown(
            "1. Les sources primaires officielles priment ; les bases indépendantes servent au recoupement.\n"
            "2. Une page inaccessible est enregistrée comme telle, sans conclusion sur les missions.\n"
            "3. Une contradiction est conservée et signalée, jamais lissée.\n"
            "4. Aucune donnée n'est inventée pour combler une lacune."
        )

st.divider()
st.caption(
    f"Atlas Spatial Mondial {__version__} · base locale : {get_settings().db_path} · "
    f"dernière ouverture {datetime.now():%Y-%m-%d %H:%M}"
)
