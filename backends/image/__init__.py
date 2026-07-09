"""backends/image/ — pluggable image-generation backends.

Public surface:
    ImageBackend      — abstract base class all backends implement
    ImageGenResult    — dataclass returned by backend.generate()
    OpenAIImageBackend — gpt-image-2 via /images/edits
    ImagenBackend     — Google Imagen stub (DEFERRED)
    FluxBackend       — Black Forest Labs Flux stub (DEFERRED)
    BackendError      — base exception for backend failures
    get_image_backend — instantiate a backend by name
"""
from __future__ import annotations

from .base import BackendError, ImageBackend, ImageGenResult
from .flux import FluxBackend
from .imagen import ImagenBackend
from .openai_gpt_image_2 import OpenAIImageBackend
from .registry import get_image_backend

__all__ = [
    "ImageBackend",
    "ImageGenResult",
    "BackendError",
    "OpenAIImageBackend",
    "ImagenBackend",
    "FluxBackend",
    "get_image_backend",
]
