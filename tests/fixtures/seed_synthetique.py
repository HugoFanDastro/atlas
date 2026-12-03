"""Fixture entièrement synthétique pour les tests de structure Atlas.

Aucune valeur de cette fixture ne provient de l'histoire spatiale réelle.
Elle ne doit jamais être injectée dans data/atlas.db ni dans le seed de
démonstration.
"""

SYNTHETIC = True

MISSION_SYNTHETIQUE = {
    "slug": "demo-synthetique-001",
    "name": "Mission de démonstration synthétique",
    "status": "terminee",
    "confidence": "D",
    "description": "Objet de test sans correspondance scientifique réelle.",
    "source_url": "https://example.invalid/atlas-fixture",
    "synthetic": True,
}
