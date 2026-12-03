"""Tests isoles du scanner de confidentialite.

Les fixtures sont creees dans un depot Git temporaire. Aucun secret reel,
aucune base privee et aucun fichier du candidat ne sont utilises. Les valeurs
sensibles sont construites par concatenation pour que ce fichier de test ne
contienne lui-meme aucune chaine exploitable.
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


def _commit(tmp_path: Path, message: str = "fixture") -> str:
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=tmp_path, check=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout.strip()


def _scan(tmp_path: Path, capsys, source: str = "worktree", rev: str = "HEAD") -> tuple[int, str]:
    code = scan_public_tree.scan(tmp_path, source=source, rev=rev)
    return code, capsys.readouterr().out


def _faux_jeton() -> str:
    """Jeton GitHub synthetique, jamais exploitable."""
    return "ghp_" + "A" * 24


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
    original = Path.read_bytes

    def read_bytes(path, *args, **kwargs):
        if path.name == "illisible.txt":
            raise OSError("acces refuse pour le test")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    code, output = _scan(repo, capsys)
    assert code == 1
    assert "illisible" in output


def test_secret_fictif_est_detecte_sans_secret_reel(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/secret-fictif.txt", f"token={_faux_jeton()}\n")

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


# --- OPEN-A07 : les exceptions portent sur la valeur, jamais sur la ligne ----


def test_secret_accompagne_du_mot_example_reste_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(
        repo,
        "docs/example.txt",
        f"# example de configuration\nTOKEN={_faux_jeton()}\n",
    )

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "secret potentiel" in output


def test_secret_accompagne_de_xxx_reste_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(
        repo,
        "docs/xxx.txt",
        f"api_key = '{_faux_jeton()}'  # xxx placeholder\n",
    )

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "secret potentiel" in output


def test_secret_accompagne_d_un_chevron_reste_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(
        repo,
        "docs/chevron.txt",
        f"password = '<{_faux_jeton()}>'\n",
    )

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "secret potentiel" in output


def test_placeholder_explicite_reste_autorise(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/placeholders.txt", "password = '<your-token-here>'\n")
    _stage(repo, "config/example.txt", "LL2_API_TOKEN=your-token-placeholder\n")
    _stage(repo, "config/template.txt", "API_KEY={{ api_key }}\n")

    code, output = _scan(repo, capsys)
    assert code == 0, output
    assert "Fichiers refuses : 0" in output


def test_env_example_autorise_et_env_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, ".env.example", "LL2_API_TOKEN=\nATLAS_DISCORD_DRY_RUN=1\n")
    _stage(repo, ".env", "LL2_API_TOKEN=\n")

    code, output = _scan(repo, capsys)
    assert code == 1
    assert ".env: type de fichier interdit" in output
    assert ".env.example: type de fichier interdit" not in output


def test_cle_privee_synthetique_est_refusee(tmp_path, capsys):
    repo = _repo(tmp_path)
    entete = "-----BEGIN " + "RSA PRIVATE KEY" + "-----"
    _stage(repo, "docs/cle.txt", f"{entete}\ncontenu fictif\n")

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "bloc de cle privee" in output


def test_url_de_webhook_synthetique_est_refusee(tmp_path, capsys):
    repo = _repo(tmp_path)
    url = "https://discord.com/api/webhooks/" + "1234567890" + "/" + "A" * 24
    _stage(repo, "docs/webhook.txt", f"webhook : {url}\n")

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "webhook Discord" in output


def test_chemin_d_infrastructure_prive_est_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    chemin = "C:" + "\\" + "Atlas_Dev" + "\\" + "OPEN_01" + "\\" + "prive"
    _stage(repo, "docs/chemin.txt", f"base : {chemin}\n")

    code, output = _scan(repo, capsys)
    assert code == 1
    assert "infrastructure prive" in output


# --- OPEN-A08 : index, arbre et historique sont des controles distincts -----


def test_index_interdit_avec_worktree_admissible_est_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    path = repo / "docs" / "config.txt"
    path.parent.mkdir()
    path.write_text(f"token={_faux_jeton()}\n", encoding="utf-8")
    subprocess.run(["git", "add", "docs/config.txt"], cwd=repo, check=True)
    path.write_text("token=\n", encoding="utf-8")

    index_code, index_output = _scan(repo, capsys, source="index")
    assert index_code == 1
    assert "secret potentiel" in index_output

    worktree_code, _ = _scan(repo, capsys, source="worktree")
    assert worktree_code == 0


def test_worktree_interdit_avec_index_admissible_est_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    path = repo / "docs" / "config.txt"
    path.parent.mkdir()
    path.write_text("token=\n", encoding="utf-8")
    subprocess.run(["git", "add", "docs/config.txt"], cwd=repo, check=True)
    path.write_text(f"token={_faux_jeton()}\n", encoding="utf-8")

    index_code, _ = _scan(repo, capsys, source="index")
    assert index_code == 0

    worktree_code, worktree_output = _scan(repo, capsys, source="worktree")
    assert worktree_code == 1
    assert "secret potentiel" in worktree_output


def test_arbre_de_commit_interdit_est_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/secret.txt", f"token={_faux_jeton()}\n")
    rev_contamine = _commit(repo, "fixture contaminee")

    subprocess.run(["git", "rm", "-q", "docs/secret.txt"], cwd=repo, check=True)
    _stage(repo, "docs/secret.txt", "token=\n")
    rev_propre = _commit(repo, "fixture propre")

    clean_code, _ = _scan(repo, capsys, source="tree", rev=rev_propre)
    assert clean_code == 0

    dirty_code, dirty_output = _scan(repo, capsys, source="tree", rev=rev_contamine)
    assert dirty_code == 1
    assert "secret potentiel" in dirty_output


def test_historique_avec_adresse_personnelle_est_refuse(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/note.txt", "documentation\n")
    # Adresse personnelle fictive, construite pour ne pas figurer en clair ici.
    adresse = "someone@" + "gmail" + ".com"
    subprocess.run(
        ["git", "-c", f"user.email={adresse}", "-c", "user.name=Someone", "commit", "-q", "-m", "fixture"],
        cwd=repo,
        check=True,
    )

    code, output = _scan(repo, capsys, source="history")
    assert code == 1
    assert "adresse e-mail personnelle" in output


def test_historique_avec_adresse_noreply_est_accepte(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/note.txt", "documentation\n")
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=334323315+HugoFanDastro@users.noreply.github.com",
            "-c",
            "user.name=HugoFanDastro",
            "commit",
            "-q",
            "-m",
            "chore: fixture",
        ],
        cwd=repo,
        check=True,
    )

    code, output = _scan(repo, capsys, source="history")
    assert code == 0, output
    assert "Commits examines : 1" in output


def test_objets_accessibles_refusent_un_secret_ancien(tmp_path, capsys):
    repo = _repo(tmp_path)
    _stage(repo, "docs/secret.txt", f"token={_faux_jeton()}\n")
    _commit(repo, "fixture contaminee")
    subprocess.run(["git", "rm", "-q", "docs/secret.txt"], cwd=repo, check=True)
    _stage(repo, "docs/note.txt", "documentation\n")
    _commit(repo, "fixture propre")

    code, output = _scan(repo, capsys, source="objects")
    assert code == 1
    assert "secret potentiel" in output
