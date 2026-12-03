#!/usr/bin/env python3
"""Controle de confidentialite de l'arbre public Atlas.

Le scanner distingue trois populations :

* les fichiers **suivis** par Git, qui sont tous examines ou refuses ;
* les fichiers **non suivis**, qui ne font pas partie du candidat et ne sont
  donc pas presentes comme analyses ;
* les fichiers **refuses** (repertoire interdit, binaire, illisible, lien
  symbolique, secret probable), chacun avec un motif explicite.

Un fichier suivi ne disparait jamais silencieusement du bilan. Si Git n'est pas
disponible, le mode de secours examine tous les fichiers ordinaires du dossier,
mais le signale clairement.

Usage :
    python scripts/scan_public_tree.py [--root CHEMIN]
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

#: Repertoires interdits a la racine du depot public. Ils peuvent exister
#: legitimement plus bas (par exemple ``atlas/exports``), mais jamais comme
#: dossier de donnees ou de sauvegarde a la racine.
FORBIDDEN_ROOT_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "data",
        "backups",
        "exports",
        "logs",
        "reports",
        "tmp_validation",
    }
)

#: Repertoires techniques qui ne doivent jamais etre versionnes, quel que soit
#: leur niveau.
FORBIDDEN_NESTED_DIRS = frozenset({".git", ".venv", "__pycache__", ".pytest_cache"})

FORBIDDEN_SUFFIXES = frozenset(
    {
        ".db",
        ".sqlite",
        ".sqlite3",
        ".zip",
        ".7z",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".crt",
        ".csr",
        ".jks",
        ".keystore",
        ".kdbx",
    }
)

#: Fichiers de configuration locale qui peuvent contenir des identifiants.
FORBIDDEN_NAMES = frozenset({".env", ".env.local", ".env.production", "secrets.toml"})

MAX_TEXT_BYTES = 2 * 1024 * 1024

#: Un secret de test ne doit jamais ressembler a un secret exploitable. Les
#: tests construisent ces motifs par concatenation de fragments.
SECRET_PATTERNS = (
    ("cle OpenAI", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("jeton GitHub", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("cle AWS", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("cle Google", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("bloc de cle privee", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "affectation de secret",
        # Une valeur litterale est entre guillemets ; un appel comme
        # ``password=passphrase.encode(...)`` est du code, pas un secret.
        re.compile(
            r"(?i)(?:api[_-]?key|secret|mot[_-]?de[_-]?passe|password|token)\s*[:=]\s*"
            r"['\"][A-Za-z0-9_./+=-]{16,}['\"]"
        ),
    ),
    (
        "affectation de secret non quote",
        re.compile(
            r"(?i)^\s*(?:api[_-]?key|secret|mot[_-]?de[_-]?passe|password|token)\s*=\s*"
            r"[A-Za-z0-9_./+=-]{24,}\s*$"
        ),
    ),
)

PERSONAL_PATTERNS = (
    ("adresse e-mail personnelle", re.compile(r"[\w.+-]+@(?:gmail|outlook|hotmail|yahoo)\.[a-z]{2,}")),
    ("adresse postale", re.compile(r"\b\d{1,4}\s+(?:rue|avenue|boulevard|chemin|impasse)\s+[A-Za-zÀ-ÿ]")),
)

INTERNAL_HOST_PATTERNS = (
    ("hote interne", re.compile(r"(?i)https?://(?:localhost|127\.0\.0\.1|[^/\s]+\.(?:internal|local|lan))")),
    ("chemin Windows prive", re.compile(r"(?i)[A-Z]:\\Users\\[^\\\s]+")),
    ("chemin POSIX prive", re.compile(r"/home/[A-Za-z0-9._-]+/")),
)

#: Exceptions documentaires : les exemples de configuration doivent rester
#: lisibles sans etre traites comme des secrets.
ALLOWED_PLACEHOLDER_LINES = (
    "votre-cle",
    "your-key",
    "example",
    "exemple",
    "changez-moi",
    "replace-me",
    "xxx",
    "<",
    "…",
)


def tracked_files(root: Path) -> tuple[list[Path], bool]:
    """Retourne les fichiers suivis et le mode utilise (Git ou secours)."""
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError):
        files = sorted(
            path for path in root.rglob("*") if path.is_file() or path.is_symlink()
        )
        return files, False

    names = [name for name in result.stdout.decode("utf-8", "surrogateescape").split("\0") if name]
    return [root / name for name in sorted(names)], True


def untracked_files(root: Path) -> list[str]:
    """Fichiers non suivis et non ignores, uniquement pour le bilan."""
    try:
        result = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=root,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    return [
        name
        for name in result.stdout.decode("utf-8", "surrogateescape").split("\0")
        if name
    ]


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _line_is_placeholder(line: str) -> bool:
    lowered = line.lower()
    return any(marker in lowered for marker in ALLOWED_PLACEHOLDER_LINES)


def _scan_text(text: str, rel: str) -> list[str]:
    errors: list[str] = []
    for label, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            if _line_is_placeholder(text.splitlines()[line - 1] if text.splitlines() else ""):
                continue
            errors.append(f"{rel}:{line}: secret potentiel ({label})")
            break
    for label, pattern in PERSONAL_PATTERNS:
        match = pattern.search(text)
        if match:
            line = text.count("\n", 0, match.start()) + 1
            errors.append(f"{rel}:{line}: donnee personnelle potentielle ({label})")
    for label, pattern in INTERNAL_HOST_PATTERNS:
        match = pattern.search(text)
        if match:
            line = text.count("\n", 0, match.start()) + 1
            errors.append(f"{rel}:{line}: reference interne ({label})")
    return errors


def scan(root: Path) -> int:
    """Analyse tous les fichiers suivis. Retourne 0 si le candidat est propre."""
    root = root.resolve()
    files, git_mode = tracked_files(root)
    checked = 0
    errors: list[str] = []

    for path in files:
        rel = _relative(path, root)
        parts = PurePosixPath(rel).parts

        if path.is_symlink():
            errors.append(f"{rel}: lien symbolique refuse")
            continue
        if not path.is_file():
            errors.append(f"{rel}: fichier suivi absent ou non regulier")
            continue
        if parts and parts[0] in FORBIDDEN_ROOT_DIRS:
            errors.append(f"{rel}: repertoire interdit a la racine ({parts[0]}/)")
            continue
        if any(part in FORBIDDEN_NESTED_DIRS for part in parts):
            errors.append(f"{rel}: repertoire technique interdit")
            continue

        suffix = path.suffix.lower()
        if suffix in FORBIDDEN_SUFFIXES or path.name in FORBIDDEN_NAMES:
            errors.append(f"{rel}: type de fichier interdit ({suffix or path.name})")
            continue

        try:
            size = path.stat().st_size
        except OSError as exc:
            errors.append(f"{rel}: illisible ({exc})")
            continue
        if size > MAX_TEXT_BYTES:
            errors.append(f"{rel}: fichier trop volumineux pour un depot public ({size} octets)")
            continue

        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"{rel}: binaire ou non UTF-8, refuse")
            continue
        except OSError as exc:
            errors.append(f"{rel}: illisible ({exc})")
            continue

        checked += 1
        errors.extend(_scan_text(text, rel))

    print(f"Mode : {'Git (fichiers suivis)' if git_mode else 'secours (tous les fichiers du dossier)'}")
    print(f"Fichiers suivis : {len(files)}")
    print(f"Fichiers analyses : {checked}")
    print(f"Fichiers non suivis (ignores) : {len(untracked_files(root)) if git_mode else 0}")
    print(f"Fichiers refuses : {len(errors)}")
    if not git_mode:
        print("Attention : Git indisponible ; le mode secours ne prouve pas l'index Git.")

    if errors:
        print("Anomalies :")
        for error in errors:
            print(f"  - {error}")
        return 1

    print("Aucun secret, chemin prive, binaire ou repertoire interdit detecte.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Controle de confidentialite de l'arbre public")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print(f"Dossier introuvable : {args.root}", file=sys.stderr)
        return 2
    return scan(args.root)


if __name__ == "__main__":
    raise SystemExit(main())
