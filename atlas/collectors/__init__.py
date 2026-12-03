"""Collecteurs disponibles et point d'entree CLI.

Les sous-modules sont importes **a la demande** (B05). Importer
``atlas.collectors.base`` — ce que fait la fixture de securite des tests —
n'exige donc plus ``feedparser``, qui n'est utile qu'au collecteur RSS. Une
dependance absente ne doit bloquer ni les tests d'un autre sous-systeme, ni
l'usage d'un collecteur qui ne l'emploie pas.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable

_MODULES = ("launch_library", "nssdca_chronology", "rss_news", "source_check")


def _proxy(module: str, function: str) -> Callable[..., Any]:
    """Fonction qui importe son module au premier appel seulement."""

    def call(*args, **kwargs):
        target = importlib.import_module(f"atlas.collectors.{module}")
        return getattr(target, function)(*args, **kwargs)

    call.__name__ = function
    call.__qualname__ = f"{module}.{function}"
    return call


COLLECTORS: dict[str, Callable[..., Any]] = {
    "launch_library": _proxy("launch_library", "collect"),
    "nssdca_chronology": _proxy("nssdca_chronology", "collect"),
    "rss_news": _proxy("rss_news", "collect"),
    "sources": _proxy("source_check", "check_all"),
}


def __getattr__(name: str) -> Any:
    """Resout ``atlas.collectors.launch_library`` & co. au premier acces."""
    if name in _MODULES:
        module = importlib.import_module(f"atlas.collectors.{name}")
        globals()[name] = module
        return module
    raise AttributeError(f"module 'atlas.collectors' n'a pas d'attribut {name!r}")


__all__ = ["COLLECTORS", "launch_library", "nssdca_chronology", "rss_news", "source_check"]
