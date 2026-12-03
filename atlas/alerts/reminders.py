"""Calcul et emission des rappels (J-90, J-30, J-14, J-7, J-2, J-1, H-1).

Regles :
* un rappel deja envoye n'est jamais renvoye (cle de deduplication) ;
* un changement de date annule les rappels devenus obsoletes et en cree de
  nouveaux, sans supprimer l'historique ;
* un evenement non confirme peut produire des rappels, marques comme tels ;
* aucun rappel n'est cree dans le passe (pas de fausse alerte retroactive).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.alerts.discord import DiscordNotifier
from atlas.config import REMINDER_OFFSETS
from atlas.models import Alert, Event, Mission
from atlas.text import fingerprint


def utcnow() -> datetime:
    return datetime.utcnow().replace(microsecond=0)


def _effective(event: Event) -> datetime | None:
    if event.actual_datetime_utc:
        return event.actual_datetime_utc
    if event.planned_date_current:
        return datetime.combine(event.planned_date_current, datetime.min.time())
    return None


def compute_reminders(
    session: Session,
    now: datetime | None = None,
    offsets: tuple[tuple[str, int], ...] = REMINDER_OFFSETS,
    horizon_days: int = 800,
) -> dict:
    """Cree les rappels futurs et annule ceux devenus obsoletes."""
    now = now or utcnow()
    limit = now + timedelta(days=horizon_days)
    created = cancelled = 0

    events = list(session.scalars(select(Event)))
    for event in events:
        when = _effective(event)
        if not when or when < now or when > limit:
            continue
        if event.confirmation_status in {"annule", "annulee"}:
            continue
        wanted: dict[str, datetime] = {}
        for label, hours in offsets:
            scheduled = when - timedelta(hours=hours)
            if scheduled >= now:
                wanted[label] = scheduled

        existing = list(
            session.scalars(
                select(Alert).where(Alert.event_id == event.id, Alert.status == "planifiee")
            )
        )
        existing_by_label = {a.offset_label: a for a in existing}
        for label, alert in existing_by_label.items():
            expected = wanted.get(label)
            if expected is None or alert.scheduled_for_utc != expected:
                alert.status = "annulee"
                alert.cancelled_at = now
                cancelled += 1

        for label, scheduled in wanted.items():
            key = f"event:{event.id}:{label}:{when.isoformat()}"
            duplicate = session.scalar(select(Alert).where(Alert.dedupe_key == key))
            if duplicate:
                continue
            if label in existing_by_label and existing_by_label[label].status == "planifiee":
                continue
            session.add(
                Alert(
                    event_id=event.id,
                    offset_label=label,
                    scheduled_for_utc=scheduled,
                    channel="lancements" if event.event_type == "lancement" else "missions",
                    dedupe_key=key,
                    status="planifiee",
                    created_at=now,
                )
            )
            created += 1
    session.flush()
    return {"created": created, "cancelled": cancelled}


def due_alerts(session: Session, now: datetime | None = None) -> list[Alert]:
    now = now or utcnow()
    return list(
        session.scalars(
            select(Alert)
            .where(Alert.status == "planifiee", Alert.scheduled_for_utc <= now)
            .order_by(Alert.scheduled_for_utc)
        )
    )


def dispatch_due(
    session: Session,
    notifier: DiscordNotifier | None = None,
    now: datetime | None = None,
    max_alerts: int = 50,
) -> list[dict]:
    """Envoie les rappels dus. Marque chaque envoi (succes ou echec)."""
    notifier = notifier or DiscordNotifier()
    now = now or utcnow()
    results = []
    for alert in due_alerts(session, now)[:max_alerts]:
        event = session.get(Event, alert.event_id)
        mission = session.get(Mission, event.mission_id) if event and event.mission_id else None
        if not event or not mission:
            alert.status = "echec"
            alert.error = "evenement ou mission introuvable"
            results.append({"alert": alert.id, "ok": False, "detail": alert.error})
            continue
        source = event.primary_source
        if source is None:
            alert.status = "bloquee"
            alert.error = "source primaire manquante : envoi refuse"
            results.append({"alert": alert.id, "ok": False, "detail": alert.error})
            continue
        result = notifier.notify_event_alert(event, mission, alert.offset_label, source, now)
        alert.sent_at = now
        alert.status = "envoyee" if result.ok else "echec"
        alert.error = None if result.ok else result.detail
        results.append({"alert": alert.id, "ok": result.ok, "detail": result.detail})
    session.flush()
    return results


def reminder_dedupe_key(event_id: int, label: str, when: datetime) -> str:
    return f"event:{event_id}:{label}:{when.isoformat()}"
