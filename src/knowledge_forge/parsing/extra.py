"""Extension registry for additional formats (populated in Phase 1)."""

from __future__ import annotations

from typing import Callable

_HANDLERS: dict[str, Callable] = {}


def register(ext: str, fn: Callable) -> None:
    _HANDLERS[ext.lower()] = fn


def handler_for(ext: str) -> Callable | None:
    return _HANDLERS.get(ext.lower())
