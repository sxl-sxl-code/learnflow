"""Embedding presets are data; providers do not contain model-name branches."""
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EmbeddingProfile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider: Literal['hashing', 'sentence-transformers', 'openai-compatible']
    model: str
    dimensions: int = Field(ge=1, le=2000)
    query_prefix: str = ''


def load_embedding_profile(name: str) -> EmbeddingProfile:
    profiles = json.loads(Path(__file__).with_name('embedding_profiles.json').read_text(encoding='utf-8'))
    if name not in profiles:
        raise ValueError(f'Unknown EMBEDDING_PROFILE {name!r}; available: {", ".join(profiles)}')
    return EmbeddingProfile.model_validate(profiles[name])
