"""Tests isoles du scanner de confidentialite.

Les fixtures sont creees dans un depot Git temporaire. Aucun secret reel,
aucune base privee et aucun fichier du candidat ne sont utilises.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import scan_public_tree  # noqa: E402


def _repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test Scanner"], cwd=tmp_path, check=True)
    return tmp_path


def _stage(tmp_path: Path, relative: str, content: str | bytes) -> Path:
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-f", relative], cwd=tmp_path, check=True)
    return path


def _scan(tmp_path: Path, capsys) -> tuple[int, str]:
    code = scan_public_tree.scan(tmp_path)
    return code, capsys.readouterr().out


def test_base_sqlite_fictive_dans_data_est_refusee(tmp_path, capsys):
    repo = _repo(tmp_path)
    database = repo / "data" / "fictive.db"
    database.parent.mkdir()
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE exemple (id INTEGER)")
    subprocess.run(["git", "add", "-f", "data/fictive.db"], cwd=repo, check=True)

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "data/fictive.db" in output
    assert "repertoire interdit" in output


def test_archive_fictive_dans_backups_est_refusee(tmp_path, capsys):
    repo = _repo(tmp_path)
    archive = repo / "backups" / "fictive.zip"
    archive.parent.mkdir()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("README.txt", "archive synthetique")
    subprocess.run(["git", "add", "-f", "backups/fictive.zip"], cwd=repo, check=True)

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "backups/fictive.zip" in output
    assert "repertoire interdit" in output


def test_fichier_binaire_non_autorise_est_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/binaire.bin", b"\x00\x01\x02\xff")

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "binaire" in output
    assert "docs/binaire.bin" in output


def test_fichier_illisible_est_refuse(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    _stage(repo, "docs/illisible.txt", "contenu lisible sur disque")
    original = Path.read_text

    def read_text(path, *args, **kwargs):
        if path.name == "illisible.txt":
            raise OSError("acces refuse pour le test")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    code, output = _scan(repo, capsys)
    assert code == 1
    assert "illisible" in output


def test_secret_fictif_est_detecte_sans_secret_reel(tmp_path, capsys):
    repo = _repo(tmp_path)
    # Le jeton est construit par concatenation : ce fichier de test ne contient
    # pas lui-meme une chaine de secret exploitable.
    faux_jeton = "ghp_" + "A" * 24
    _stage(repo, "docs/secret-fictif.txt", f"token={faux_jeton}\n")

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "secret potentiel" in output
    assert "docs/secret-fictif.txt" in output


def test_fichier_legitime_autorise(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/README.txt", "Documentation publique sans secret.\n")

    code, output = _scan(repo, capsys)
    assert code == 0
    assert "Fichiers suivis : 1" in output
    assert "Fichiers analyses : 1" in output


def test_fichier_non_suivi_dans_data_est_ignore(tmp_path, capsys):
    repo = _repo(tmp_path)
    (repo / "data").mkdir()
    with sqlite3.connect(repo / "data" / "non-suivie.db") as connection:
        connection.execute("CREATE TABLE exemple (id INTEGER)")

    code, output = _scan(repo, capsys)
    assert code == 0
    assert "Fichiers suivis : 0" in output
    assert "Fichiers analyses : 0" in output
    assert "Fichiers non suivis (ignores) : 1" in output


def test_exports_imbrique_dans_atlas_reste_autorise(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "atlas/exports/__init__.py", "")
    _stage(repo, "atlas/exports/csv_export.py", "def exporter():\n    return True\n")

    code, output = _scan(repo, capsys)
    assert code == 0
    assert "Fichiers suivis : 2" in output
    assert "Fichiers analyses : 2" in output


def test_lien_symbolique_simule_est_refuse(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    _stage(repo, "docs/lien.txt", "cible fictive")
    original = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: True if path.name == "lien.txt" else original(path),
    )

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "lien symbolique" in output
