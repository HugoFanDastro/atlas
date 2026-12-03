"""Contrôles de la fixture synthétique, sans base ni donnée historique."""

from pathlib import Path
import runpy


def test_fixture_synthetique_est_explicitement_fictive():
    chemin = Path(__file__).parent / "fixtures" / "seed_synthetique.py"
    data = runpy.run_path(str(chemin))
    mission = data["MISSION_SYNTHETIQUE"]
    assert data["SYNTHETIC"] is True
    assert mission["synthetic"] is True
    assert mission["slug"].startswith("demo-synthetique-")
    assert "example.invalid" in mission["source_url"]
    assert "Spoutnik" not in mission["name"]
    assert "Apollo" not in mission["name"]
