"""Client HTTP à budget strict, avec réservation durable avant émission.

Chaque requête — y compris chaque redirection — consomme une émission. La
réservation est écrite et synchronisée **avant** l'appel réseau ; une
réservation sans résultat reste consommée après une coupure. Le journal est
chaîné et relu au démarrage : une interruption ne réinitialise ni les émissions
ni les octets déjà engagés.

Aucun retry automatique n'est effectué. Le transport est injectable pour les
tests ; aucun appel réseau n'a lieu à l'import ou par défaut. La lecture réelle
est plafonnée par `requests_transport`, qui ne télécharge jamais au-delà de la
limite qui lui est transmise.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit


class BudgetDepasse(RuntimeError):
    """Le plafond d'émissions serait dépassé."""


class RedirectionDepassee(BudgetDepasse):
    """Trop de redirections pour une même acquisition."""


class RedirectionRefusee(RedirectionDepassee):
    """La redirection sort de la liste des destinations autorisées."""


class VolumeDepasse(RuntimeError):
    """Le contenu dépasse le plafond d'octets."""


class BudgetCorrompu(RuntimeError):
    """Le journal de réservations est illisible ou rompu."""


class UrlRefusee(RuntimeError):
    """L'URL demandée n'est pas dans le périmètre autorisé."""


@dataclass
class BudgetResponse:
    status_code: int
    content: bytes
    headers: dict
    url: str
    redirects: int = 0
    emissions: int = 0
    bytes_read: int = 0
    truncated: bool = False


def _canonical(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _event_hash(event: dict) -> str:
    return hashlib.sha256(_canonical(event).encode("utf-8")).hexdigest()


@dataclass
class BudgetHttp:
    """Transport borné, avec journal durable et reprise sans remise à zéro."""

    transport: object | None = None
    max_emissions: int = 9
    max_redirects: int = 5
    timeout: float = 60.0
    max_bytes: int = 9_000_000
    max_total_bytes: int = 36_000_000
    ledger_path: Path | str | None = None
    allowed_hosts: set[str] | list[str] | tuple[str, ...] | None = None
    emissions: int = 0
    bytes_read: int = 0
    log: list[dict] = field(default_factory=list)
    _events: list[dict] = field(default_factory=list, init=False, repr=False)
    _reservations: dict[str, dict] = field(default_factory=dict, init=False, repr=False)
    _committed_bytes: int = field(default=0, init=False, repr=False)
    _last_hash: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.ledger_path is not None:
            self.ledger_path = Path(self.ledger_path)
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        if self.allowed_hosts is not None:
            self.allowed_hosts = {str(host).lower() for host in self.allowed_hosts}
        self._load_ledger()

    # ------------------------------------------------------------------
    # journal durable
    # ------------------------------------------------------------------
    def _load_ledger(self) -> None:
        if self.ledger_path is None or not self.ledger_path.exists():
            return
        previous = None
        reservations: dict[str, dict] = {}
        resolved: set[str] = set()
        committed = 0
        for number, line in enumerate(
            self.ledger_path.read_text(encoding="utf-8").splitlines(), 1
        ):
            if not line.strip():
                raise BudgetCorrompu(f"ligne blanche ligne {number}")
            try:
                event = json.loads(line)
            except ValueError as exc:
                raise BudgetCorrompu(f"journal illisible ligne {number}") from exc
            if not isinstance(event, dict):
                raise BudgetCorrompu(f"événement non objet ligne {number}")
            if event.get("prev") != previous:
                raise BudgetCorrompu(f"chaîne rompue ligne {number}")
            previous = _event_hash(event)
            if event.get("seq") != number:
                raise BudgetCorrompu(f"séquence invalide ligne {number}")
            kind = event.get("type")
            rid = event.get("reservation_id")
            if kind == "reservation":
                if not isinstance(rid, str) or not rid or rid in reservations:
                    raise BudgetCorrompu(f"réservation invalide ligne {number}")
                max_bytes = int(event.get("max_bytes", 0) or 0)
                if max_bytes < 0:
                    raise BudgetCorrompu(f"plafond négatif ligne {number}")
                reservations[rid] = {"max_bytes": max_bytes, "url": event.get("url")}
                committed += max_bytes
                self.emissions += 1
            elif kind == "result":
                if rid not in reservations:
                    raise BudgetCorrompu(f"résultat sans réservation ligne {number}")
                if rid in resolved:
                    raise BudgetCorrompu(f"résultat dupliqué ligne {number}")
                resolved.add(rid)
                reserved = reservations[rid]["max_bytes"]
                actual = int(event.get("bytes", 0) or 0)
                if actual < 0 or actual > reserved and not event.get("truncated"):
                    raise BudgetCorrompu(f"octets invalides ligne {number}")
                committed -= reserved
                committed += min(actual, reserved)
                self.bytes_read += min(actual, reserved)
            else:
                raise BudgetCorrompu(f"type inconnu ligne {number}")
            self._events.append(event)
        self._reservations = reservations
        self._committed_bytes = committed
        self._last_hash = previous

    def _append(self, event: dict) -> None:
        event = dict(event)
        event["seq"] = len(self._events) + 1
        event["prev"] = self._last_hash
        line = _canonical(event) + "\n"
        if self.ledger_path is not None:
            # Réécriture atomique de tout le journal : une ligne partielle ne
            # peut pas être interprétée comme une réservation valide.
            text = "".join(_canonical(item) + "\n" for item in self._events) + line
            temporary = self.ledger_path.with_name(self.ledger_path.name + ".tmp")
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.ledger_path)
        self._events.append(event)
        self._last_hash = _event_hash(event)

    def _reserve(self, url: str, max_bytes: int) -> str:
        if self.emissions >= self.max_emissions:
            raise BudgetDepasse(
                f"plafond de {self.max_emissions} émissions atteint avant {url}"
            )
        if self._committed_bytes + max_bytes > self.max_total_bytes:
            raise VolumeDepasse(
                f"volume engagé {self._committed_bytes + max_bytes} > plafond "
                f"{self.max_total_bytes} avant {url}"
            )
        rid = secrets.token_hex(8)
        self._append(
            {
                "type": "reservation",
                "reservation_id": rid,
                "url": url,
                "max_bytes": max_bytes,
            }
        )
        self._reservations[rid] = {"max_bytes": max_bytes, "url": url}
        self._committed_bytes += max_bytes
        self.emissions += 1
        return rid

    def _finish(
        self,
        rid: str,
        *,
        status: int,
        content: bytes,
        error: str | None = None,
        consume_reserved: bool = False,
    ) -> None:
        reserved = self._reservations[rid]["max_bytes"]
        actual = reserved if consume_reserved else min(len(content), reserved)
        self._append(
            {
                "type": "result",
                "reservation_id": rid,
                "status": status,
                "bytes": actual,
                "error": error,
            }
        )
        self._committed_bytes -= reserved
        self._committed_bytes += actual
        self.bytes_read += actual

    # ------------------------------------------------------------------
    # validation réseau
    # ------------------------------------------------------------------
    def _validate_url(self, url: str) -> None:
        parsed = urlsplit(url)
        if parsed.scheme != "https":
            raise UrlRefusee(f"schéma non autorisé : {url}")
        if self.allowed_hosts is not None and (parsed.hostname or "").lower() not in self.allowed_hosts:
            raise UrlRefusee(f"hôte non autorisé : {parsed.hostname or url}")

    def _call(self, url: str, headers: dict, timeout: float, max_bytes: int):
        if self.transport is None:
            raise RuntimeError("aucun transport injecté : émission refusée")
        return self.transport(
            url, headers=headers, timeout=timeout, max_bytes=max_bytes
        )

    # ------------------------------------------------------------------
    # requête
    # ------------------------------------------------------------------
    def get(
        self,
        url: str,
        headers: dict | None = None,
        *,
        max_bytes: int | None = None,
    ) -> BudgetResponse:
        self._validate_url(url)
        requested = max(1, int(max_bytes if max_bytes is not None else self.max_bytes))
        requested = min(requested, self.max_bytes)
        current = url
        redirects = 0
        request_headers = dict(headers or {})
        while True:
            remaining = self.max_total_bytes - self._committed_bytes
            if remaining <= 0:
                raise VolumeDepasse(
                    f"volume cumulé {self._committed_bytes} >= plafond {self.max_total_bytes}"
                )
            per_call = min(requested, remaining)
            rid = self._reserve(current, per_call)
            started = time.perf_counter()
            try:
                response = self._call(current, request_headers, self.timeout, per_call)
            except BaseException as exc:
                # La réservation reste consommée ; aucun retry n'est tenté.
                self._finish(
                    rid,
                    status=0,
                    content=b"",
                    error=f"{type(exc).__name__}: {exc}",
                    consume_reserved=True,
                )
                raise
            status = int(getattr(response, "status_code", 0) or 0)
            response_headers = {
                str(key).lower(): str(value)
                for key, value in dict(getattr(response, "headers", {}) or {}).items()
            }
            content = getattr(response, "content", b"") or b""
            if not isinstance(content, (bytes, bytearray)):
                content = b""
            content = bytes(content)
            truncated = bool(getattr(response, "truncated", False))
            if truncated or len(content) > per_call:
                self._finish(rid, status=status, content=content[:per_call], error="volume_lecture")
                raise VolumeDepasse(
                    f"{current} : lecture arrêtée au plafond {per_call} octets"
                )
            self._finish(rid, status=status, content=content)
            self.log.append(
                {
                    "url": current,
                    "status": status,
                    "redirect": bool(300 <= status < 400 and response_headers.get("location")),
                    "emission": self.emissions,
                    "octets": len(content),
                    "duree_s": round(time.perf_counter() - started, 6),
                }
            )
            location = response_headers.get("location")
            if 300 <= status < 400 and location:
                redirects += 1
                if redirects > self.max_redirects:
                    raise RedirectionDepassee(
                        f"plus de {self.max_redirects} redirections depuis {url}"
                    )
                target = urljoin(current, location)
                self._validate_url(target)
                current = target
                continue
            return BudgetResponse(
                status_code=status,
                content=content,
                headers=response_headers,
                url=current,
                redirects=redirects,
                emissions=self.emissions,
                bytes_read=len(content),
                truncated=False,
            )


def requests_transport(
    url: str,
    *,
    headers: dict,
    timeout: float,
    max_bytes: int = 9_000_000,
):
    """Transport réel : lit au plus ``max_bytes`` et signale la troncature.

    La coupure est faite pendant ``iter_content`` ; le corps complet n'est
    jamais matérialisé au-delà du plafond transmis par ``BudgetHttp``.
    """
    import requests

    response = requests.get(
        url,
        headers=headers,
        timeout=timeout,
        allow_redirects=False,
        stream=True,
    )
    chunks: list[bytes] = []
    total = 0
    truncated = False
    try:
        for chunk in response.iter_content(chunk_size=65_536):
            if not chunk:
                continue
            if total + len(chunk) > max_bytes:
                keep = max(0, max_bytes - total)
                if keep:
                    chunks.append(chunk[:keep])
                total += keep
                truncated = True
                break
            chunks.append(chunk)
            total += len(chunk)
    finally:
        response.close()
    return SimpleNamespace(
        status_code=response.status_code,
        headers=response.headers,
        content=b"".join(chunks),
        truncated=truncated,
    )
