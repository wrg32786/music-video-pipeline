"""backends/image/imagen.py — Google Imagen backend stub.

DEFERRED: implement when Imagen 3 API access is confirmed and character-lock
multi-image input is verified.

Supports: image generation via Google AI Imagen 3 on Vertex AI.
"""
from __future__ import annotations

from pathlib import Path

from .base import ImageBackend, ImageGenResult


class ImagenBackend(ImageBackend):
    """Google Imagen 3 image-generation backend.

    Args:
        api_key:    Google / Vertex AI API key.
        project_id: GCP project ID for Vertex AI billing.
        location:   Vertex AI region (default "us-central1").
    """

    name: str = "imagen"

    def __init__(
        self,
        api_key: str = "",
        project_id: str = "",
        location: str = "us-central1",
    ) -> None:
        self.api_key = api_key
        self.project_id = project_id
        self.location = location

    def generate(
        self,
        prompt: str,
        references: list[Path],
        size: str = "1536x1024",
        quality: str = "high",
    ) -> ImageGenResult:
        """Generate an image via Google Imagen 3.

        Raises:
            NotImplementedError: until Imagen 3 multi-image character-lock is verified.
        """
        raise NotImplementedError(
            "ImagenBackend not yet implemented. "
            "Requires Vertex AI Imagen 3 access and multi-image input verification. "
            "Use image_backend='openai' (default) until this backend is ready."
        )
