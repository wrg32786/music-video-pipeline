"""backends/image/flux.py — Black Forest Labs Flux image backend stub.

DEFERRED: implement when Flux Pro API multi-image character conditioning is confirmed.

Supports: image generation via BFL Flux Pro / Flux Dev.
"""
from __future__ import annotations

from pathlib import Path

from .base import ImageBackend, ImageGenResult


class FluxBackend(ImageBackend):
    """Black Forest Labs Flux image-generation backend.

    Args:
        api_key:  BFL API key.
        model:    Flux model variant (default "flux-pro-1.1").
    """

    name: str = "flux"

    def __init__(
        self,
        api_key: str = "",
        model: str = "flux-pro-1.1",
    ) -> None:
        self.api_key = api_key
        self.model = model

    def generate(
        self,
        prompt: str,
        references: list[Path],
        size: str = "1536x1024",
        quality: str = "high",
    ) -> ImageGenResult:
        """Generate an image via Flux Pro.

        Raises:
            NotImplementedError: until Flux multi-image character conditioning is verified.
        """
        raise NotImplementedError(
            "FluxBackend not yet implemented. "
            "Requires BFL API access and character-lock multi-image conditioning verification. "
            "Use image_backend='openai' (default) until this backend is ready."
        )
