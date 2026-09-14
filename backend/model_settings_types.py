from __future__ import annotations

from typing import Protocol

from .model_adapter import ModelProvider


class ModelProfileLike(Protocol):
    id: str
    provider: ModelProvider
    model: str
    base_url: str | None
