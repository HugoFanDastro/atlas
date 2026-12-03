"""Cycle de surveillance local, sans reseau et sans ecriture dans Atlas.

Le cycle compare deux versions de ``psatcat`` avec le comparateur PROD10. Il
ne transforme jamais une disparition documentaire en annulation de mission :

* une troncature ou une disparition massive bloque ou signale, sans conclure ;
* une ligne retiree devient une ``disparition_documentaire`` a examiner ;
* une identite COSPAR candidate n'est jamais validee par le cycle ;
* les alertes Discord sont ecrites dans un outbox de simulation.

Finalisation (PROD12)
---------------------
Un cycle n'est declare termine qu'apres persistence **verifiee** de tous ses
resultats, dans cet ordre :

1. propositions ecrites et synchronisees dans le journal JSONL ;
2. alertes ecrites (noms deterministes, donc rejouables sans doublon) ;
3. rapport complet ecrit atomiquement ;
4. relecture du rapport, du journal et des alertes, avec comparaison des
   identifiants ;
5. seulement alors, l'etat passe a ``complete=True``.

Une interruption a n'importe laquelle de ces etapes laisse ``complete=False``
et une phase nommee ; une reprise repart de cette phase. Un journal ou un etat
corrompu n'est jamais ignore : le cycle est bloque et le motif est conserve.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from atlas.alerts.discord import DiscordNotifier
from atlas.audit.catalogue_compare import compare_catalogues
from atlas.audit.psatcat import PsatcatFormatError
from atlas.journal import (
    DonneeCorrompue,
    EtatCorrompu,
    JournalCorrompu,
    file_sha256,
    load_json_object,
    read_jsonl,
    write_json_atomic,
)
from atlas.text import normalize_name, sha256_text

#: En dessous de ce ratio, le nouveau catalogue est considere incomplet.
TRUNCATION_RATIO = 0.50
#: Nombre minimal de retraits pour parler de disparition massive.
MASS_REMOVAL_MIN = 10
MASS_REMOVAL_RATIO = 0.20
#: Nombre maximal d'alertes de changement (le rapport compte en plus).
MAX_CHANGE_ALERTS = 3
#: Format des resultats de cycle.
CYCLE_FORMAT = "atlas/prod12/cycle/1"
#: Phases durables d'un cycle, dans l'ordre.
PHASES = ("propositions", "alertes", "rapport", "verifie")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _cycle_id(old_sha: str, new_sha: str) -> str:
    return "CYCLE-" + hashlib.sha256(f"{old_sha}|{new_sha}".encode()).hexdigest()[:16]


def _db_entities(db_path: Path) -> dict:
    import sqlite3

    con = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        objects = [dict(row) for row in con.execute(
            "select id, slug, name, cospar_id from space_objects"
        )]
        missions = [dict(row) for row in con.execute(
            "select id, slug, name from missions"
        )]
        launches = [dict(row) for row in con.execute(
            "select id, slug, name, designator from launches"
        )]
    finally:
        con.close()
    for row in objects + missions + launches:
        row["_norm"] = normalize_name(row.get("name") or "")
    return {"objects": objects, "missions": missions, "launches": launches}


def _match_added(item: dict, index: dict) -> dict:
    """Rapprochement strict ; une ressemblance n'est pas une identite."""
    name = normalize_name(item.get("name") or "")
    piece = (item.get("piece") or "").strip()
    objects = [
        {"id": row["id"], "slug": row["slug"], "cospar_id": row["cospar_id"]}
        for row in index["objects"]
        if (name and row["_norm"] == name) or (piece and row.get("cospar_id") == piece)
    ]
    missions = [
        {"id": row["id"], "slug": row["slug"]}
        for row in index["missions"]
        if name and row["_norm"] == name
    ]
    launches = [
        {"id": row["id"], "slug": row["slug"], "designator": row["designator"]}
        for row in index["launches"]
        if piece and row.get("designator") == piece[:8]
    ]
    if objects:
        status = "objet_probable"
    elif missions:
        status = "mission_probable"
    elif launches:
        status = "lancement_probable"
    else:
        status = "aucun"
    return {
        "statut": status,
        "objets": objects,
        "missions": missions,
        "lancements": launches,
        "regle": "aucune promotion COSPAR ; le rapprochement reste une proposition",
    }


def _proposal_id(cycle_id: str, kind: str, jcat: str, detail: str) -> str:
    return hashlib.sha256(f"{cycle_id}|{kind}|{jcat}|{detail}".encode()).hexdigest()[:24]


def _build_proposals(report: dict, cycle_id: str, index: dict) -> list[dict]:
    proposals: list[dict] = []
    for item in report["ajoutes"]:
        match = _match_added(item, index)
        proposals.append(
            {
                "proposal_id": _proposal_id(cycle_id, "nouvelle_entite", item["jcat"], item["name"]),
                "type": "nouvelle_entite",
                "jcat": item["jcat"],
                "piece": item["piece"],
                "nom": item["name"],
                "date": item["ldate"],
                "rapprochement": match,
                "action": "revue_humaine",
                "aucune_integration": True,
            }
        )
    for item in report["modifies"]:
        fields = item["fields"]
        proposals.append(
            {
                "proposal_id": _proposal_id(
                    cycle_id, "modification", item["jcat"], json.dumps(fields, sort_keys=True)
                ),
                "type": "modification",
                "jcat": item["jcat"],
                "piece": item["piece"],
                "nom": item["name"],
                "champs": fields,
                "rapprochement": _match_added(
                    {"jcat": item["jcat"], "piece": item["piece"], "name": item["name"]},
                    index,
                ),
                "action": "revue_humaine",
                "aucune_integration": True,
            }
        )
    for item in report["retires"]:
        proposals.append(
            {
                "proposal_id": _proposal_id(cycle_id, "disparition_documentaire", item["jcat"], item["name"]),
                "type": "disparition_documentaire",
                "jcat": item["jcat"],
                "piece": item["piece"],
                "nom": item["name"],
                "date": item["ldate"],
                "rapprochement": _match_added(item, index),
                "action": "aucune_annulation_automatique",
                "motif": "une disparition documentaire n'est pas une annulation de mission",
                "aucune_integration": True,
            }
        )
    return proposals


class CycleLedger:
    """Journal append-only de cycle, idempotent par ``proposal_id``.

    Un journal corrompu leve ``JournalCorrompu`` : il n'est jamais tronque ni
    ignore en silence.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._rows = read_jsonl(self.path, required_key="proposal_id")
        self._ids: set[str] = {row["proposal_id"] for row in self._rows}

    @property
    def ids(self) -> set[str]:
        return set(self._ids)

    def rows(self) -> list[dict]:
        return list(self._rows)

    def append(self, proposal: dict) -> bool:
        proposal_id = proposal.get("proposal_id")
        if not proposal_id:
            raise ValueError("proposition de cycle sans proposal_id")
        if proposal_id in self._ids:
            return False
        from atlas.journal import append_jsonl

        append_jsonl(self.path, proposal)
        self._ids.add(proposal_id)
        self._rows.append(proposal)
        return True

    def duplicates(self) -> list[str]:
        counts = Counter(row["proposal_id"] for row in self._rows)
        return sorted(identifier for identifier, count in counts.items() if count > 1)


def _load_state(path: Path) -> dict:
    """Etat de cycle strict : un contenu corrompu leve, il n'est pas remis a zero."""
    return load_json_object(path, default={})


def _save_state(path: Path, payload: dict) -> None:
    write_json_atomic(path, payload)


def alert_manifest_path(out_dir: Path, cycle_id: str) -> Path:
    return Path(out_dir) / f"ALERTES-{cycle_id}.json"


def _load_alerts(path: Path, cycle_id: str) -> list[dict]:
    payload = load_json_object(path, default=None)
    if not payload:
        return []
    if payload.get("cycle_id") != cycle_id:
        raise EtatCorrompu(path, "manifeste d'alertes d'un autre cycle")
    alerts = payload.get("alertes")
    if not isinstance(alerts, list):
        raise EtatCorrompu(path, "liste d'alertes absente")
    for alert in alerts:
        if not isinstance(alert, dict) or not alert.get("detail"):
            raise EtatCorrompu(path, "alerte sans chemin de fichier")
    return alerts


def _alert_paths(alerts: list[dict]) -> list[str]:
    return [str(alert["detail"]) for alert in alerts]


def _alert_file(detail: str) -> Path | None:
    marker = "ecrit dans "
    if marker not in detail:
        return None
    return Path(detail.split(marker, 1)[-1].strip())


def _verify_completion(
    *,
    cycle_id: str,
    report_path: Path,
    ledger_path: Path,
    alert_file: Path,
    expected_proposals: int | None,
    expected_alerts: int | None,
    report_sha256: str | None = None,
) -> dict:
    """Relit ce qui a ete persiste : rien n'est declare sur parole."""
    checks: dict[str, bool] = {}
    details: dict[str, object] = {}
    report_path = Path(report_path)
    checks["rapport_present"] = report_path.exists()
    report: dict = {}
    if checks["rapport_present"]:
        try:
            report = load_json_object(report_path)
            checks["rapport_lisible"] = True
        except DonneeCorrompue as exc:
            checks["rapport_lisible"] = False
            details["erreur_rapport"] = exc.record
    else:
        checks["rapport_lisible"] = False
    checks["cycle_id"] = report.get("cycle_id") == cycle_id
    proposals = report.get("propositions") if isinstance(report.get("propositions"), list) else []
    details["propositions_rapport"] = len(proposals)
    checks["propositions_completes"] = (
        expected_proposals is None or len(proposals) == expected_proposals
    )
    try:
        ledger = CycleLedger(ledger_path)
        ledger_ids = ledger.ids
        checks["journal_lisible"] = True
        checks["journal_sans_doublon"] = not ledger.duplicates()
    except JournalCorrompu as exc:
        ledger_ids = set()
        checks["journal_lisible"] = False
        checks["journal_sans_doublon"] = False
        details["erreur_journal"] = exc.record
    report_ids = {proposal.get("proposal_id") for proposal in proposals}
    # Un cycle sans changement est un resultat acceptable : l'ensemble vide
    # est un sous-ensemble valide du journal.
    checks["journal_complet"] = report_ids <= ledger_ids
    try:
        alerts = _load_alerts(alert_file, cycle_id)
        checks["alertes_lisibles"] = True
    except DonneeCorrompue as exc:
        alerts = []
        checks["alertes_lisibles"] = False
        details["erreur_alertes"] = exc.record
    details["alertes_manifeste"] = len(alerts)
    checks["alertes_completes"] = (
        expected_alerts is None or len(alerts) == expected_alerts
    )
    checks["alertes_presentes"] = bool(alerts) and all(
        (path := _alert_file(alert["detail"])) is not None and path.exists()
        for alert in alerts
    )
    if report_sha256:
        checks["rapport_sha256"] = report_path.exists() and file_sha256(report_path) == report_sha256
    else:
        checks["rapport_sha256"] = True
    return {
        "ok": all(checks.values()),
        "controles": checks,
        "detail": details,
    }


def _blocked_result(cycle_id: str, status: str, old_sha: str, new_sha: str, error: dict) -> dict:
    return {
        "format": CYCLE_FORMAT,
        "cycle_id": cycle_id,
        "statut": status,
        "ancien_sha256": old_sha,
        "nouveau_sha256": new_sha,
        "erreur": error,
        "propositions": [],
        "aucune_ecriture_bdd": True,
        "aucune_emission_http": True,
    }


def _finalize_blocked(
    *,
    result: dict,
    report_path: Path,
    state_path: Path,
    fail_stage: str | None,
) -> dict:
    """Ecrit le rapport d'un cycle bloque, le relit, puis seulement l'etat."""
    write_json_atomic(report_path, result)
    if fail_stage == "apres_rapport":
        raise RuntimeError("interruption simulee apres la production du rapport")
    checks = {
        "rapport_present": report_path.exists(),
        "rapport_lisible": False,
        "cycle_id": False,
    }
    try:
        reread = load_json_object(report_path)
        checks["rapport_lisible"] = True
        checks["cycle_id"] = reread.get("cycle_id") == result.get("cycle_id")
    except DonneeCorrompue:
        checks["rapport_lisible"] = False
    if not all(checks.values()):
        return {
            **result,
            "statut": "finalisation_incomplete",
            "verification": {"ok": False, "controles": checks},
        }
    if fail_stage == "sauvegarde_etat":
        raise RuntimeError("interruption simulee de la sauvegarde d'etat")
    _save_state(
        state_path,
        {
            "cycle_id": result.get("cycle_id"),
            "complete": True,
            "phase": "bloque",
            "statut": result.get("statut"),
            "processed": 0,
            "next_index": 0,
            "old_sha256": result.get("ancien_sha256"),
            "new_sha256": result.get("nouveau_sha256"),
            "report_path": str(report_path),
            "report_sha256": file_sha256(report_path),
            "verification": {"ok": True, "controles": checks},
        },
    )
    return {**result, "verification": {"ok": True, "controles": checks}}


def run_cycle(
    old_text: str,
    new_text: str,
    *,
    db_path: Path,
    out_dir: Path,
    state_path: Path,
    ledger_path: Path,
    fail_after: int | None = None,
    fail_stage: str | None = None,
) -> dict:
    """Execute un cycle local ; aucun socket, aucune ecriture SQL.

    ``fail_stage`` sert uniquement aux tests d'interruption :
    ``apres_propositions``, ``pendant_alertes``, ``apres_alertes``,
    ``pendant_rapport``, ``apres_rapport`` et ``sauvegarde_etat``.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = Path(state_path)
    old_sha = sha256_text(old_text)
    new_sha = sha256_text(new_text)
    cycle_id = _cycle_id(old_sha, new_sha)
    report_path = out_dir / f"{cycle_id}.json"
    alerts_path = alert_manifest_path(out_dir, cycle_id)
    try:
        state = _load_state(state_path)
    except EtatCorrompu as exc:
        return _blocked_result(cycle_id, "bloque_etat", old_sha, new_sha, exc.record)

    if state.get("cycle_id") == cycle_id and state.get("complete"):
        # Le resultat est la ou il a ete persiste, pas necessairement dans le
        # repertoire de l'appel courant : c'est l'etat qui fait foi.
        persisted_report = Path(state.get("report_path") or report_path)
        persisted_alerts = Path(state.get("alert_manifest") or alerts_path)
        if state.get("phase") == "bloque":
            checks = {
                "rapport_present": persisted_report.exists(),
                "rapport_lisible": False,
                "cycle_id": False,
                "rapport_sha256": False,
            }
            try:
                blocked = load_json_object(persisted_report)
                checks["rapport_lisible"] = True
                checks["cycle_id"] = blocked.get("cycle_id") == cycle_id
            except DonneeCorrompue:
                pass
            if persisted_report.exists() and state.get("report_sha256"):
                checks["rapport_sha256"] = (
                    file_sha256(persisted_report) == state["report_sha256"]
                )
            if all(checks.values()):
                return {
                    "format": CYCLE_FORMAT,
                    "cycle_id": cycle_id,
                    "statut": "deja_traite",
                    "statut_cycle": state.get("statut"),
                    "ancien_sha256": old_sha,
                    "nouveau_sha256": new_sha,
                    "verification": {"ok": True, "controles": checks},
                    "aucune_ecriture_bdd": True,
                    "aucune_emission_http": True,
                }
            return {
                "format": CYCLE_FORMAT,
                "cycle_id": cycle_id,
                "statut": "incoherent",
                "ancien_sha256": old_sha,
                "nouveau_sha256": new_sha,
                "erreur": "etat bloque declare complet mais rapport absent ou different",
                "verification": {"ok": False, "controles": checks},
                "propositions": [],
                "aucune_ecriture_bdd": True,
                "aucune_emission_http": True,
            }
        verification = _verify_completion(
            cycle_id=cycle_id,
            report_path=persisted_report,
            ledger_path=Path(ledger_path),
            alert_file=persisted_alerts,
            expected_proposals=state.get("propositions_attendu"),
            expected_alerts=state.get("alertes_attendues"),
            report_sha256=state.get("report_sha256"),
        )
        if verification["ok"]:
            return {
                "format": CYCLE_FORMAT,
                "cycle_id": cycle_id,
                "statut": "deja_traite",
                "ancien_sha256": old_sha,
                "nouveau_sha256": new_sha,
                "verification": verification,
                "aucune_ecriture_bdd": True,
                "aucune_emission_http": True,
            }
        return {
            "format": CYCLE_FORMAT,
            "cycle_id": cycle_id,
            "statut": "incoherent",
            "ancien_sha256": old_sha,
            "nouveau_sha256": new_sha,
            "erreur": "etat declare complet mais resultats absents, incomplets ou differents",
            "verification": verification,
            "propositions": [],
            "aucune_ecriture_bdd": True,
            "aucune_emission_http": True,
        }

    try:
        report = compare_catalogues(old_text, new_text)
    except PsatcatFormatError as exc:
        return _finalize_blocked(
            result=_blocked_result(
                cycle_id, "bloque_schema", old_sha, new_sha,
                {"motif": str(exc), "garde_fou": "changement de schema : aucune conclusion"},
            ),
            report_path=report_path,
            state_path=state_path,
            fail_stage=fail_stage,
        )

    old_count = int(report["ancien_lignes"])
    new_count = int(report["nouveau_lignes"])
    removed_count = len(report["retires"])
    truncated = old_count >= 10 and new_count < old_count * TRUNCATION_RATIO
    mass_removal = removed_count >= max(MASS_REMOVAL_MIN, int(old_count * MASS_REMOVAL_RATIO))
    if truncated:
        return _finalize_blocked(
            result=_blocked_result(
                cycle_id, "bloque_troncature", old_sha, new_sha,
                {
                    "motif": f"catalogue tronque : {new_count}/{old_count} lignes",
                    "garde_fou": "aucune conclusion",
                },
            ),
            report_path=report_path,
            state_path=state_path,
            fail_stage=fail_stage,
        )

    try:
        index = _db_entities(db_path)
    except Exception as exc:  # base illisible : aucune conclusion
        return _finalize_blocked(
            result=_blocked_result(
                cycle_id, "bloque_base", old_sha, new_sha,
                {"motif": f"{type(exc).__name__}: {exc}"},
            ),
            report_path=report_path,
            state_path=state_path,
            fail_stage=fail_stage,
        )

    proposals = _build_proposals(report, cycle_id, index)
    try:
        ledger = CycleLedger(Path(ledger_path))
    except JournalCorrompu as exc:
        return _blocked_result(cycle_id, "bloque_journal", old_sha, new_sha, exc.record)

    same_cycle = state.get("cycle_id") == cycle_id
    if same_cycle and state.get("phase") == "propositions":
        start = min(int(state.get("next_index", 0)), len(proposals))
    elif same_cycle:
        start = len(proposals)
    else:
        start = 0
    processed_total = int(state.get("processed", 0)) if same_cycle else 0
    next_index = start
    for position in range(start, len(proposals)):
        ledger.append(proposals[position])
        next_index = position + 1
        processed_total += 1
        _save_state(
            state_path,
            {
                "cycle_id": cycle_id,
                "complete": False,
                "phase": "propositions",
                "next_index": next_index,
                "processed": processed_total,
                "propositions_attendu": len(proposals),
                "old_sha256": old_sha,
                "new_sha256": new_sha,
            },
        )
        if fail_after is not None and processed_total >= fail_after:
            raise RuntimeError("interruption simulee du cycle")

    _save_state(
        state_path,
        {
            "cycle_id": cycle_id,
            "complete": False,
            "phase": "alertes",
            "next_index": len(proposals),
            "processed": processed_total,
            "propositions_attendu": len(proposals),
            "old_sha256": old_sha,
            "new_sha256": new_sha,
        },
    )
    if fail_stage == "apres_propositions":
        raise RuntimeError("interruption simulee apres les propositions")

    try:
        alerts = _load_alerts(alerts_path, cycle_id)
    except DonneeCorrompue as exc:
        return _blocked_result(cycle_id, "bloque_alertes", old_sha, new_sha, exc.record)
    if not alerts:
        def _no_network(*_args, **_kwargs):
            raise AssertionError("un cycle local ne doit jamais appeler le reseau")

        notifier = DiscordNotifier(
            webhooks={},
            dry_run=True,
            outbox=out_dir / "outbox",
            transport=_no_network,
        )
        alerts = []
        summary = notifier.notify_report(
            "Cycle de catalogue Atlas — simulation",
            f"{len(proposals)} propositions ; {removed_count} disparitions documentaires ; "
            "aucune integration, aucune annulation automatique.",
            dedupe_key=f"{cycle_id}-00",
        )
        alerts.append({"ordre": 0, "canal": "rapports", "detail": summary.detail or ""})
        if fail_stage == "pendant_alertes":
            raise RuntimeError("interruption simulee pendant la generation des alertes")
        for order, proposal in enumerate(proposals[:MAX_CHANGE_ALERTS], start=1):
            alert = notifier.notify_change(
                f"JCAT {proposal['jcat']}",
                proposal["type"],
                "absent" if proposal["type"] == "nouvelle_entite" else "present",
                proposal.get("nom") or proposal.get("champs"),
                "proposition de cycle, revue humaine requise",
                confidence="C",
                dedupe_key=f"{cycle_id}-{order:02d}",
            )
            alerts.append(
                {"ordre": order, "canal": alert.channel, "detail": alert.detail or ""}
            )
        write_json_atomic(
            alerts_path,
            {"format": "atlas/prod12/cycle_alertes/1", "cycle_id": cycle_id, "alertes": alerts},
        )
    if fail_stage == "apres_alertes":
        raise RuntimeError("interruption simulee apres les alertes")

    _save_state(
        state_path,
        {
            "cycle_id": cycle_id,
            "complete": False,
            "phase": "rapport",
            "next_index": len(proposals),
            "processed": processed_total,
            "propositions_attendu": len(proposals),
            "alertes_attendues": len(alerts),
            "old_sha256": old_sha,
            "new_sha256": new_sha,
        },
    )
    if fail_stage == "pendant_rapport":
        raise RuntimeError("interruption simulee avant la production du rapport")

    alert_paths = _alert_paths(alerts)
    result = {
        "format": CYCLE_FORMAT,
        "cycle_id": cycle_id,
        "statut": "complet",
        "ancien_sha256": old_sha,
        "nouveau_sha256": new_sha,
        "ancien_lignes": old_count,
        "nouveau_lignes": new_count,
        "comptes": report["comptes"],
        "champs_modifies": report["champs_modifies"],
        "garde_fous": {
            "schema": "ok",
            "troncature": "ok",
            "disparition_massive": "signalee" if mass_removal else "non",
        },
        "disparition_massive_anormale": mass_removal,
        "propositions": proposals,
        "alertes_simulees": alert_paths,
        "aucune_ecriture_bdd": True,
        "aucune_emission_http": True,
        "aucune_annulation_automatique": True,
        "phase_finalisation": "rapport_persiste",
    }
    write_json_atomic(report_path, result)
    if fail_stage == "apres_rapport":
        raise RuntimeError("interruption simulee apres la production du rapport")

    verification = _verify_completion(
        cycle_id=cycle_id,
        report_path=report_path,
        ledger_path=Path(ledger_path),
        alert_file=alerts_path,
        expected_proposals=len(proposals),
        expected_alerts=len(alerts),
    )
    if not verification["ok"]:
        return {
            **result,
            "statut": "finalisation_incomplete",
            "phase_finalisation": "verification_echouee",
            "verification": verification,
        }

    if fail_stage == "sauvegarde_etat":
        raise RuntimeError("interruption simulee de la sauvegarde d'etat")
    complete_state = {
        "cycle_id": cycle_id,
        "complete": True,
        "phase": "verifie",
        "next_index": len(proposals),
        "processed": processed_total,
        "propositions_attendu": len(proposals),
        "alertes_attendues": len(alerts),
        "old_sha256": old_sha,
        "new_sha256": new_sha,
        "report_path": str(report_path),
        "report_sha256": file_sha256(report_path),
        "alert_manifest": str(alerts_path),
        "outbox": str(out_dir / "outbox"),
        "verification": verification,
        "completed_at": _now(),
    }
    _save_state(state_path, complete_state)
    return {
        **result,
        "phase_finalisation": "verifie",
        "verification": verification,
    }


def budget_cycle_reel() -> dict:
    """Budget previsionnel d'un futur cycle reel, non execute."""
    return {
        "format": "atlas/prod12/budget_cycle/1",
        "execute": False,
        "emissions_http": 0,
        "budget_propose": {
            "psatcat": {"emissions": 1, "methode": "GET conditionnel", "timeout_s": 60},
            "catalogue_secondaire": {"emissions": 2, "methode": "GET", "timeout_s": 60},
            "total_max": 3,
        },
        "conditions": [
            "autorisation explicite du proprietaire",
            "empreinte de la version precedente connue",
            "plafond de 3 emissions et arret sur schema ou troncature",
            "aucune ecriture BDD pendant le cycle",
        ],
    }
