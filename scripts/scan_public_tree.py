#!/usr/bin/env python3
"""Controle de confidentialite du perimetre public Atlas.

Le scanner examine une source explicite, et non plus seulement le worktree :

* ``worktree`` : les fichiers suivis presents sur le disque ;
* ``index``    : les blobs **indexes** (``git ls-files -s``), donc exactement ce
  qui serait commite, meme si le worktree a ete modifie apres le ``git add`` ;
* ``tree``     : les blobs de l'arbre d'un commit (``git ls-tree -r <rev>``) ;
* ``history``  : les metadonnees des commits destines a la publication
  (identites, messages) ;
* ``objects``  : tous les blobs accessibles depuis les references publiees.

Chaque mode est un controle distinct : un worktree propre ne prouve pas que
l'index est propre, et un index propre ne prouve pas que l'historique l'est.

Un fichier suivi ne disparait jamais silencieusement du bilan. Si Git n'est pas
disponible en mode ``worktree``, le mode de secours examine tous les fichiers
ordinaires du dossier, mais le signale clairement et ne pretend pas controler
l'index.

Usage :
    python scripts/scan_public_tree.py [--root CHEMIN] [--source MODE] [--rev REV]
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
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
#: ``.env.example`` est explicitement autorise ; tout autre ``.env`` ou
#: ``.env.<suffixe>`` est refuse, quel que soit son contenu.
FORBIDDEN_NAMES = frozenset({".env", ".env.local", ".env.production", "secrets.toml"})
ALLOWED_ENV_NAME = ".env.example"

MAX_TEXT_BYTES = 2 * 1024 * 1024

#: Valeurs de remplacement explicitement definies. Une exception ne s'applique
#: qu'a la **valeur** capturee, jamais a la ligne entiere : un vrai secret
#: accompagne du mot ``example`` reste refuse.
PLACEHOLDER_VALUES = frozenset(
    {
        "your-key",
        "your_key",
        "your-token",
        "your_token",
        "your-secret",
        "your_secret",
        "votre-cle",
        "votre_cle",
        "change-me",
        "change_me",
        "changeme",
        "changez-moi",
        "replace-me",
        "replace_me",
        "placeholder",
        "example",
        "exemple",
        "redacted",
        "none",
        "null",
        "todo",
        "xxx",
        "...",
    }
)

_PLACEHOLDER_SHAPES = (
    re.compile(r"^<[^<>]{1,80}>$"),
    re.compile(r"^\{\{[^{}]{1,80}\}\}$"),
    re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$"),
    re.compile(r"^%\([A-Za-z_][A-Za-z0-9_]*\)s$"),
    re.compile(r"^x{3,}$", re.IGNORECASE),
    re.compile(r"^\.{3,}$"),
    re.compile(r"^(?:your|votre)[_-][A-Za-z0-9_-]{1,40}$", re.IGNORECASE),
    re.compile(r"^(?:example|exemple)[_-][A-Za-z0-9_-]{1,40}$", re.IGNORECASE),
)

#: Un secret de test ne doit jamais ressembler a un secret exploitable. Les
#: tests construisent ces motifs par concatenation de fragments.
#: Le troisieme element indique si le motif capture une valeur a laquelle les
#: exceptions de placeholder s'appliquent.
SECRET_PATTERNS = (
    ("cle OpenAI", re.compile(r"(?P<value>sk-[A-Za-z0-9_-]{20,})"), True),
    ("jeton GitHub", re.compile(r"(?P<value>gh[pousr]_[A-Za-z0-9]{20,})"), True),
    ("jeton Slack", re.compile(r"(?P<value>xox[baprs]-[A-Za-z0-9-]{10,})"), True),
    ("cle AWS", re.compile(r"(?P<value>AKIA[0-9A-Z]{16})"), True),
    ("cle Google", re.compile(r"(?P<value>AIza[0-9A-Za-z_-]{35})"), True),
    (
        "bloc de cle privee",
        re.compile(r"(?P<value>-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----)"),
        False,
    ),
    (
        "URL de webhook Discord",
        re.compile(
            r"(?P<value>https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/"
            r"\d{6,}/[A-Za-z0-9_-]{20,})"
        ),
        False,
    ),
    (
        "affectation de secret",
        # Une valeur litterale est entre guillemets ; un appel comme
        # ``password=passphrase.encode(...)`` est du code, pas un secret.
        re.compile(
            r"(?i)(?:api[_-]?key|secret|mot[_-]?de[_-]?passe|password|passwd|token|webhook)"
            r"\s*[:=]\s*['\"](?P<value>[A-Za-z0-9_./+=:@{}\[\]<>-]{16,})['\"]"
        ),
        True,
    ),
    (
        "affectation de secret non quote",
        re.compile(
            r"(?i)^\s*(?:api[_-]?key|secret|mot[_-]?de[_-]?passe|password|passwd|token|webhook)"
            r"\s*=\s*(?P<value>[A-Za-z0-9_./+=:<>-]{24,})\s*$"
        ),
        True,
    ),
    (
        "en-tete Authorization",
        re.compile(
            r"(?i)authorization\s*[:=]\s*['\"]?(?:bearer|token|basic)\s+"
            r"(?P<value>[A-Za-z0-9_./+=-]{20,})"
        ),
        True,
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
    (
        "chemin d'infrastructure prive",
        re.compile(r"(?i)\b[A-Z]:\\(?:Atlas|Atlas_Dev|VeraCrypt)\b"),
    ),
    ("chemin d'infrastructure prive", re.compile(r"(?i)/(?:srv|opt|mnt)/atlas\b")),
)


class GitError(RuntimeError):
    """Erreur d'invocation Git : le controle demande ne peut pas etre prouve."""


@dataclass(frozen=True)
class Entry:
    """Un contenu a controler, quelle que soit sa source."""

    path: str
    content: bytes | None
    symlink: bool = False
    note: str = ""


def _git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        input=stdin,
        capture_output=True,
    )
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} : {message}")
    return result.stdout


def _decode_paths(raw: bytes) -> list[str]:
    return [name for name in raw.decode("utf-8", "surrogateescape").split("\0") if name]


def tracked_files(root: Path) -> tuple[list[Path], bool]:
    """Retourne les fichiers suivis et le mode utilise (Git ou secours)."""
    try:
        result = _git(root, "ls-files", "-z")
    except (OSError, GitError):
        files = sorted(
            path for path in root.rglob("*") if path.is_file() or path.is_symlink()
        )
        return files, False

    return [root / name for name in sorted(_decode_paths(result))], True


def untracked_files(root: Path) -> list[str]:
    """Fichiers non suivis et non ignores, uniquement pour le bilan."""
    try:
        return _decode_paths(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    except (OSError, GitError):
        return []


def worktree_entries(root: Path) -> list[Entry]:
    files, _ = tracked_files(root)
    entries: list[Entry] = []
    for path in files:
        rel = _relative(path, root)
        if path.is_symlink():
            entries.append(Entry(rel, None, symlink=True))
            continue
        try:
            entries.append(Entry(rel, path.read_bytes()))
        except OSError:
            entries.append(Entry(rel, None, note="illisible"))
    return entries


def index_entries(root: Path) -> list[Entry]:
    """Blobs indexes : exactement le contenu qui serait commite."""
    entries: list[Entry] = []
    for record in _decode_paths(_git(root, "ls-files", "-s", "-z")):
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) < 3 or not path:
            continue
        mode, sha, stage = fields[0], fields[1], fields[2]
        if stage != "0":
            entries.append(Entry(path, None, note="entree non fusionnee dans l'index"))
            continue
        if mode == "120000":
            entries.append(Entry(path, None, symlink=True))
        elif mode == "160000":
            entries.append(Entry(path, None, note="sous-module interdit"))
        else:
            entries.append(Entry(path, _git(root, "cat-file", "blob", sha)))
    return entries


def tree_entries(root: Path, rev: str) -> list[Entry]:
    entries: list[Entry] = []
    for record in _decode_paths(_git(root, "ls-tree", "-r", "-z", rev)):
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if len(fields) < 3 or not path:
            continue
        mode, kind, sha = fields[0], fields[1], fields[2]
        if mode == "120000":
            entries.append(Entry(path, None, symlink=True))
        elif kind == "commit" or mode == "160000":
            entries.append(Entry(path, None, note="sous-module interdit"))
        elif kind == "blob":
            entries.append(Entry(path, _git(root, "cat-file", "blob", sha)))
    return entries


def _blob_paths(root: Path) -> list[tuple[str, str]]:
    """Retourne (sha, chemin) pour tous les blobs accessibles depuis les refs."""
    listing = _git(root, "rev-list", "--objects", "--all")
    rows = [line for line in listing.decode("utf-8", "surrogateescape").splitlines() if line]
    if not rows:
        return []
    shas = [row.split(" ", 1)[0] for row in rows]
    batch = _git(root, "cat-file", "--batch-check=%(objecttype) %(objectname)", stdin=("\n".join(shas) + "\n").encode())
    kinds = batch.decode("utf-8", "surrogateescape").splitlines()
    blobs: list[tuple[str, str]] = []
    for row, kind in zip(rows, kinds):
        sha, _, path = row.partition(" ")
        if kind.startswith("blob"):
            blobs.append((sha, path or "(objet sans chemin)"))
    return blobs


def object_entries(root: Path) -> list[Entry]:
    """Tous les blobs accessibles depuis les references publiees."""
    return [Entry(path, _git(root, "cat-file", "blob", sha)) for sha, path in _blob_paths(root)]


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _is_placeholder(value: str) -> bool:
    """Vrai si la valeur **elle-meme** est un remplacement explicitement defini."""
    candidate = value.strip().strip("'\"")
    if not candidate:
        return False
    if candidate.lower() in PLACEHOLDER_VALUES:
        return True
    return any(shape.match(candidate) for shape in _PLACEHOLDER_SHAPES)


def _is_forbidden_name(name: str) -> bool:
    if name == ALLOWED_ENV_NAME:
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    return name in FORBIDDEN_NAMES


def _scan_text(text: str, rel: str) -> list[str]:
    errors: list[str] = []
    for label, pattern, value_aware in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            value = match.group("value") if "value" in pattern.groupindex else match.group(0)
            if value_aware and _is_placeholder(value):
                continue
            line = text.count("\n", 0, match.start()) + 1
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


def scan_entries(entries: list[Entry]) -> tuple[int, list[str]]:
    """Controle une liste de contenus. Retourne (analyses, erreurs)."""
    checked = 0
    errors: list[str] = []

    for entry in entries:
        rel = entry.path
        parts = PurePosixPath(rel).parts

        if entry.symlink:
            errors.append(f"{rel}: lien symbolique refuse")
            continue
        if entry.note:
            errors.append(f"{rel}: {entry.note}")
            continue
        if entry.content is None:
            errors.append(f"{rel}: fichier suivi absent ou non regulier")
            continue
        if parts and parts[0] in FORBIDDEN_ROOT_DIRS:
            errors.append(f"{rel}: repertoire interdit a la racine ({parts[0]}/)")
            continue
        if any(part in FORBIDDEN_NESTED_DIRS for part in parts):
            errors.append(f"{rel}: repertoire technique interdit")
            continue

        name = PurePosixPath(rel).name
        suffix = PurePosixPath(rel).suffix.lower()
        if suffix in FORBIDDEN_SUFFIXES or _is_forbidden_name(name):
            errors.append(f"{rel}: type de fichier interdit ({suffix or name})")
            continue

        content = entry.content
        if len(content) > MAX_TEXT_BYTES:
            errors.append(f"{rel}: fichier trop volumineux pour un depot public ({len(content)} octets)")
            continue

        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"{rel}: binaire ou non UTF-8, refuse")
            continue
        if text.startswith("\ufeff"):
            text = text[1:]

        checked += 1
        errors.extend(_scan_text(text, rel))

    return checked, errors


def history_errors(root: Path) -> tuple[int, list[str], list[str]]:
    """Controle les metadonnees des commits destines a la publication."""
    raw = _git(
        root,
        "log",
        "--all",
        "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e",
    ).decode("utf-8", "surrogateescape")
    notes: list[str] = []
    errors: list[str] = []
    count = 0
    for chunk in raw.split("\x1e"):
        chunk = chunk.strip("\n")
        if not chunk:
            continue
        fields = chunk.split("\x1f")
        if len(fields) < 6:
            continue
        sha, author_name, author_email, committer_name, committer_email, message = fields[:6]
        count += 1
        short = sha[:12]
        for role, name, email in (
            ("auteur", author_name, author_email),
            ("committer", committer_name, committer_email),
        ):
            notes.append(f"{short} {role} : {name} <{email}>")
            for label, pattern in PERSONAL_PATTERNS:
                if pattern.search(f"{name} <{email}>"):
                    errors.append(f"{short}: identite Git ({role}) : {label} ({email})")
        for label, pattern, value_aware in SECRET_PATTERNS:
            match = pattern.search(message)
            if match:
                value = match.group("value") if "value" in pattern.groupindex else match.group(0)
                if value_aware and _is_placeholder(value):
                    continue
                errors.append(f"{short}: message de commit : secret potentiel ({label})")
        for label, pattern in INTERNAL_HOST_PATTERNS:
            if pattern.search(message):
                errors.append(f"{short}: message de commit : reference interne ({label})")
        for label, pattern in PERSONAL_PATTERNS:
            if pattern.search(message):
                errors.append(f"{short}: message de commit : {label}")
    return count, notes, errors


SOURCE_LABELS = {
    "worktree": "worktree (fichiers suivis)",
    "index": "index Git (contenu indexe)",
    "tree": "arbre d'un commit",
    "history": "historique (identites et messages)",
    "objects": "objets accessibles depuis les references",
}


def scan(root: Path, source: str = "worktree", rev: str = "HEAD") -> int:
    """Analyse la source demandee. Retourne 0 si le perimetre est propre."""
    root = root.resolve()
    print(f"Source : {SOURCE_LABELS.get(source, source)}")

    if source == "history":
        count, notes, errors = history_errors(root)
        print(f"Commits examines : {count}")
        for note in notes:
            print(f"  identite : {note}")
        print(f"Anomalies : {len(errors)}")
        if errors:
            for error in errors:
                print(f"  - {error}")
            return 1
        print("Aucune identite personnelle ni secret dans les messages de commit.")
        return 0

    if source == "index":
        entries = index_entries(root)
        untracked = 0
    elif source == "tree":
        entries = tree_entries(root, rev)
        untracked = 0
    elif source == "objects":
        entries = object_entries(root)
        untracked = 0
    elif source == "worktree":
        entries = worktree_entries(root)
        untracked = len(untracked_files(root))
    else:
        raise ValueError(f"source inconnue : {source}")

    checked, errors = scan_entries(entries)

    print(f"Fichiers suivis : {len(entries)}")
    print(f"Fichiers analyses : {checked}")
    print(f"Fichiers non suivis (ignores) : {untracked}")
    print(f"Fichiers refuses : {len(errors)}")
    if source == "worktree" and not entries and not untracked:
        print("Attention : aucun fichier suivi ; verifier le depot examine.")
    if errors:
        print("Anomalies :")
        for error in errors:
            print(f"  - {error}")
        return 1

    print("Aucun secret, chemin prive, binaire ou repertoire interdit detecte.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Controle de confidentialite du perimetre public Atlas")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument(
        "--source",
        choices=sorted(SOURCE_LABELS),
        default="worktree",
        help="source controlee (worktree par defaut)",
    )
    parser.add_argument("--rev", default="HEAD", help="commit examine en mode tree")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print(f"Dossier introuvable : {args.root}", file=sys.stderr)
        return 2
    try:
        return scan(args.root, source=args.source, rev=args.rev)
    except GitError as exc:
        print(f"Controle impossible : {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
