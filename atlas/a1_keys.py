"""Clés Ed25519 de la cérémonie A1, isolées du moteur d'intégration.

Ce module ne dépend que de la bibliothèque standard et de ``cryptography``.
Il ne charge ni ``atlas.integration_executor``, ni ``atlas.plan_apply``, ni les
modules de sauvegarde ou d'inspection SQLite. Il peut donc être audité et
exécuté pour la génération, le chargement et la signature sans initialiser le
moteur opérationnel Atlas.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )
except ImportError as exc:  # pragma: no cover - dépend de l'environnement
    raise SystemExit(
        "cryptography absent : installer requirements.txt dans l'interpréteur utilisé"
    ) from exc

ROOT = Path(__file__).resolve().parents[1]
_ONEDRIVE_ENV = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class RefusCle(RuntimeError):
    """Refus explicite des opérations de clé, sans effet de bord."""


def _sha_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def canonical_json(value: Any) -> str:
    """Forme canonique identique à celle du moteur Atlas."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _absolute_lexical(path: Path) -> Path:
    """Chemin absolu sans résolution de lien, pour inspecter les composants d'origine."""
    try:
        return Path(os.path.abspath(os.fspath(path.expanduser())))
    except (OSError, ValueError) as exc:
        raise RefusCle("emplacement de clé indéterminé : chemin non normalisable") from exc


def _windows_attribute_tag(path: Path) -> tuple[int, int]:
    """Lit attributs et balise de reparse sans suivre le lien (Windows).

    ``os.lstat`` ne restitue pas toujours la balise des points de reparse. L'API
    FILE_ATTRIBUTE_TAG_INFO complète ce contrôle. Les placeholders cloud dont la
    balise n'est pas exposée par l'API restent couverts par le contrôle lexical
    OneDrive, effectué sur le chemin d'origine et sur le chemin résolu.
    """
    if os.name != "nt":
        return 0, 0
    import ctypes
    from ctypes import wintypes

    class FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
        _fields_ = [
            ("FileAttributes", wintypes.DWORD),
            ("ReparseTag", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    get_info = kernel32.GetFileInformationByHandleEx
    get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    handle = create_file(
        str(path),
        0x0080,  # FILE_READ_ATTRIBUTES
        0x00000001 | 0x00000002 | 0x00000004,  # share read/write/delete
        None,
        3,  # OPEN_EXISTING
        0x02000000 | 0x00200000,  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
        None,
    )
    if handle == wintypes.HANDLE(-1).value:
        raise OSError(ctypes.get_last_error(), "CreateFileW a échoué")
    try:
        info = FILE_ATTRIBUTE_TAG_INFO()
        if not get_info(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError(ctypes.get_last_error(), "GetFileInformationByHandleEx a échoué")
        return int(info.FileAttributes), int(info.ReparseTag)
    finally:
        close_handle(handle)


def _check_reparse_components(path: Path, label: str) -> None:
    """Inspecte le chemin lexical et ses parents, avant toute résolution.

    Un composant absent est accepté : il pourra être créé. Un composant existant
    dont l'état ne peut pas être lu, ou qui est un point de reparse, est refusé.
    """
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RefusCle(
                f"sécurité de l'emplacement {label} indéterminée : {type(exc).__name__}"
            ) from exc
        try:
            windows_attributes, windows_tag = _windows_attribute_tag(candidate)
        except OSError as exc:
            raise RefusCle(
                f"sécurité de l'emplacement {label} indéterminée : "
                f"reparse non vérifiable ({type(exc).__name__})"
            ) from exc
        if (
            getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
            or windows_attributes & _FILE_ATTRIBUTE_REPARSE_POINT
            or windows_tag
        ):
            raise RefusCle(
                f"la clé privée ne doit pas être sous un point de reparse ({label})"
            )


def _check_onedrive(path: Path, roots: list[Path]) -> None:
    if any("onedrive" in part.lower() for part in path.parts):
        raise RefusCle(
            "la clé privée ne doit pas être dans un dossier synchronisé OneDrive"
        )
    for root in roots:
        try:
            if path.is_relative_to(root):
                raise RefusCle(
                    "la clé privée ne doit pas être dans un dossier synchronisé OneDrive"
                )
        except ValueError:
            continue


def _onedrive_roots() -> list[Path]:
    roots: list[Path] = []
    for name in _ONEDRIVE_ENV:
        value = os.environ.get(name)
        if not value:
            continue
        try:
            root = Path(value).expanduser().resolve()
        except (OSError, ValueError) as exc:
            raise RefusCle(
                f"racine OneDrive {name} indéterminée : {type(exc).__name__}"
            ) from exc
        if not root.exists():
            raise RefusCle(f"racine OneDrive {name} introuvable : {root}")
        if root not in roots:
            roots.append(root)
    return roots


def _private_location(path: Path) -> Path:
    original = _absolute_lexical(path)
    try:
        resolved = original.resolve()
    except (OSError, RuntimeError) as exc:
        raise RefusCle(
            f"emplacement de clé indéterminé après résolution : {type(exc).__name__}"
        ) from exc
    if original.is_relative_to(ROOT) or resolved.is_relative_to(ROOT):
        raise RefusCle("la clé privée ne doit jamais être dans le dépôt Atlas")
    roots = _onedrive_roots()
    # Le chemin d'origine est contrôlé avant résolution : un lien ou une jonction
    # ne peut pas masquer un composant OneDrive ou un point de reparse.
    _check_onedrive(original, roots)
    _check_reparse_components(original, "chemin d'origine")
    _check_onedrive(resolved, roots)
    _check_reparse_components(resolved, "chemin résolu")
    return resolved


def write_new(path: Path, payload: bytes, mode: int = 0o600) -> None:
    """Écrit un nouveau fichier sans écrasement ; le mode POSIX reste indicatif sous Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _public_pem(private_key: Ed25519PrivateKey) -> bytes:
    return private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def fingerprint(public_pem: bytes) -> str:
    return _sha_bytes(public_pem)


def generer_cle(
    private_path: Path,
    public_path: Path,
    passphrase: str,
    *,
    force_public: bool = False,
) -> dict:
    """Génère la paire ; refuse tout écrasement et tout emplacement risqué."""
    if len(passphrase) < 12:
        raise RefusCle("mot de passe trop court (12 caractères minimum)")
    private_path = _private_location(private_path)
    public_path = Path(public_path).expanduser().resolve()
    if private_path.exists():
        raise RefusCle(
            f"{private_path} existe déjà : aucun écrasement. Choisir un autre chemin ou déplacer l'ancien fichier."
        )
    if public_path.exists() and not force_public:
        raise RefusCle(
            f"{public_path} existe déjà : aucune installation implicite"
        )
    private_key = Ed25519PrivateKey.generate()
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(
            passphrase.encode("utf-8")
        ),
    )
    public_bytes = _public_pem(private_key)
    write_new(private_path, private_bytes)
    if public_path.exists():
        temporary = public_path.with_name(public_path.name + f".{uuid.uuid4().hex}.tmp")
        write_new(temporary, public_bytes, mode=0o644)
        os.replace(temporary, public_path)
    else:
        write_new(public_path, public_bytes, mode=0o644)
    return {
        "private_path": str(private_path),
        "public_path": str(public_path),
        "public_sha256": fingerprint(public_bytes),
        "private_format": "PKCS8 chiffré (BestAvailableEncryption)",
        "rappel": "conserver la clé privée hors dépôt et hors OneDrive ; ne jamais la transmettre",
    }


def charger_cle_privee(private_path: Path, passphrase: str) -> Ed25519PrivateKey:
    private_path = _private_location(private_path)
    try:
        key = serialization.load_pem_private_key(
            private_path.read_bytes(), password=passphrase.encode("utf-8")
        )
    except Exception as exc:
        raise RefusCle(
            f"clé privée illisible ou mot de passe incorrect : {type(exc).__name__}"
        ) from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise RefusCle("la clé privée n'est pas Ed25519")
    return key


def public_pem(private_key: Ed25519PrivateKey) -> bytes:
    return _public_pem(private_key)


def sign_authorization(auth: dict, private_key: Ed25519PrivateKey) -> dict:
    """Signe la forme canonique de l'autorisation, sans le champ signature."""
    payload = canonical_json(
        {key: value for key, value in auth.items() if key != "signature"}
    ).encode("utf-8")
    signature = private_key.sign(payload)
    return {
        "scheme": "ed25519",
        "value": base64.b64encode(signature).decode("ascii"),
        "public_key_sha256": fingerprint(_public_pem(private_key)),
    }


def empreinte_publique(public_path: Path) -> dict:
    payload = Path(public_path).read_bytes()
    key = serialization.load_pem_public_key(payload)
    if not isinstance(key, Ed25519PublicKey):
        raise RefusCle("la clé publique n'est pas Ed25519")
    return {"path": str(Path(public_path).resolve()), "sha256": fingerprint(payload)}
