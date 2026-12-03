"""Notifications Discord : webhook, embeds, simulation locale.

Le webhook n'est lu que depuis l'environnement. Il n'apparait jamais dans un
journal, un export ou un message. En mode simulation (defaut), la charge utile
est ecrite dans ``data/discord_outbox`` pour verification hors reseau.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import requests

from atlas.config import OUTBOX_DIR, get_settings

MAX_FIELD = 1024


def _clip(value: str | None, limit: int = MAX_FIELD) -> str:
    text = (value or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def event_channel(event_type: str) -> str:
    if event_type in {"lancement", "decollage-lunaire"}:
        return "lancements"
    if event_type in {
        "survol", "survol-asteroide", "observation", "arrivee", "atterrissage",
        "amarrage", "sortie-extravehiculaire", "perihelie", "assistance-gravitationnelle",
    }:
        return "evenements-scientifiques"
    if event_type in {"fin-de-mission", "prolongation", "reveil", "hibernation"}:
        return "missions"
    return "missions"


@dataclass
class SendResult:
    ok: bool
    channel: str
    status: int | None = None
    detail: str | None = None
    simulated: bool = False


class DiscordNotifier:
    def __init__(
        self,
        webhooks: dict[str, str] | None = None,
        dry_run: bool | None = None,
        outbox: Path | None = None,
        transport=None,
    ):
        settings = get_settings()
        self.webhooks = webhooks if webhooks is not None else settings.discord_webhooks
        self.default_webhook = settings.discord_default_webhook
        self.dry_run = settings.discord_dry_run if dry_run is None else dry_run
        self.outbox = outbox or OUTBOX_DIR
        self.transport = transport or requests.post

    def _write_outbox(self, channel: str, payload: dict, dedupe_key: str | None = None) -> str:
        self.outbox.mkdir(parents=True, exist_ok=True)
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        if dedupe_key:
            # Nom deterministe : une reprise de cycle reutilise le meme fichier
            # au lieu d'ecrire une alerte en double.
            safe = re.sub(r"[^A-Za-z0-9_.-]", "_", dedupe_key)[:120]
            path = self.outbox / f"ALERTE-{safe}.json"
            try:
                with path.open("x", encoding="utf-8") as stream:
                    stream.write(body)
            except FileExistsError:
                pass
            return str(path)
        stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%S%f")
        for attempt in range(1000):
            suffix = "" if attempt == 0 else f"_{attempt:03d}"
            path = self.outbox / f"{stamp}_{channel}{suffix}.json"
            try:
                # Ouverture exclusive : deux alertes ne peuvent pas s'ecraser.
                with path.open("x", encoding="utf-8") as stream:
                    stream.write(body)
                return str(path)
            except FileExistsError:
                continue
        raise RuntimeError(f"outbox saturee pour {channel} a {stamp}")

    def send(self, channel: str, payload: dict, dedupe_key: str | None = None) -> SendResult:
        """Envoie une charge utile ; ne leve jamais d'exception vers l'appelant."""
        webhook = self.webhooks.get(channel) or self.default_webhook
        if self.dry_run or not webhook:
            path = self._write_outbox(channel, payload, dedupe_key)
            reason = "simulation" if self.dry_run else "aucun webhook configure (ni salon, ni defaut)"
            return SendResult(ok=True, channel=channel, detail=f"{reason}; ecrit dans {path}", simulated=True)
        try:
            response = self.transport(webhook, json=payload, timeout=15)
            ok = 200 <= response.status_code < 300
            return SendResult(
                ok=ok,
                channel=channel,
                status=response.status_code,
                detail="accepte par Discord" if ok else f"HTTP {response.status_code}",
            )
        except Exception as exc:  # pragma: no cover - depend du reseau
            return SendResult(ok=False, channel=channel, detail=f"{type(exc).__name__}: {exc}")

    # -- Messages types ---------------------------------------------------
    def notify_event_alert(self, event, mission, offset_label: str, source, detected_at: datetime) -> SendResult:
        channel = event_channel(event.event_type)
        when = event.actual_datetime_utc or event.planned_date_current
        embed = {
            "title": f"[{offset_label}] {event.name}",
            "description": _clip(event.description, 500),
            "color": 0x2F6FEB,
            "fields": [
                {"name": "Mission", "value": _clip(f"{mission.name} ({mission.slug})"), "inline": True},
                {"name": "Identifiant interne", "value": str(mission.id), "inline": True},
                {"name": "Evenement", "value": _clip(f"{event.event_type} — {event.name}"), "inline": False},
                {"name": "Date", "value": _clip(str(when)), "inline": True},
                {"name": "Qualification", "value": _clip(event.date_qualifier), "inline": True},
                {"name": "Confirmation", "value": _clip(event.confirmation_status), "inline": True},
                {"name": "Source", "value": _clip(f"{source.title} ({source.level}) — {source.url}"), "inline": False},
                {"name": "Detection", "value": detected_at.strftime("%Y-%m-%d %H:%M UTC"), "inline": True},
            ],
            "footer": {"text": "Atlas Spatial Mondial — alerte de calendrier"},
        }
        return self.send(channel, {"embeds": [embed]})

    def notify_change(self, entity_label: str, field: str, old, new, reason: str, source_url: str | None = None, confidence: str = "C", dedupe_key: str | None = None) -> SendResult:
        embed = {
            "title": f"Changement : {entity_label}",
            "color": 0xE0A526,
            "fields": [
                {"name": "Champ", "value": _clip(field), "inline": True},
                {"name": "Ancienne valeur", "value": _clip(str(old)), "inline": True},
                {"name": "Nouvelle valeur", "value": _clip(str(new)), "inline": True},
                {"name": "Motif", "value": _clip(reason, 500), "inline": False},
                {"name": "Niveau de confiance", "value": confidence, "inline": True},
                {"name": "Source", "value": _clip(source_url or "non renseignee"), "inline": False},
            ],
            "footer": {"text": "Atlas Spatial Mondial — validation humaine requise"},
        }
        return self.send("modifications-calendrier", {"embeds": [embed]}, dedupe_key)

    def notify_health(self, status: str, collector: str, detail: str, items: int = 0, changes: int = 0) -> SendResult:
        color = {"succes": 0x2EA043, "partiel": 0xE0A526, "echec": 0xD1242F}.get(status, 0x8B949E)
        embed = {
            "title": f"Surveillance — {collector} : {status}",
            "color": color,
            "fields": [
                {"name": "Statut", "value": status, "inline": True},
                {"name": "Elements vus", "value": str(items), "inline": True},
                {"name": "Changements", "value": str(changes), "inline": True},
                {"name": "Detail", "value": _clip(detail, 900), "inline": False},
                {"name": "Horodatage", "value": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"), "inline": True},
            ],
            "footer": {"text": "Atlas Spatial Mondial — rapport de sante"},
        }
        return self.send("alertes-systeme", {"embeds": [embed]})

    def notify_report(self, title: str, body: str, url: str | None = None, dedupe_key: str | None = None) -> SendResult:
        embed = {
            "title": _clip(title, 250),
            "description": _clip(body, 3500),
            "color": 0x8957E5,
            "url": url or None,
            "footer": {"text": "Atlas Spatial Mondial — rapport"},
        }
        return self.send("rapports", {"embeds": [embed]}, dedupe_key)
