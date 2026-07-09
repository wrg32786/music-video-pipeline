"""backends/image/base.py — ImageBackend ABC + ImageGenResult dataclass.

All image-generation backends implement ImageBackend.generate().
Callers receive an ImageGenResult regardless of which backend is in use.

Status taxonomy (mirrors seed_images stage):
    "ok"       — image generated successfully
    "rejected" — vendor moderation blocked the prompt (no charge)
    "error"    — generation failed for any other reason

Cost tracking:
    cost_usd is vendor-reported where available, else backend-estimated.
    0.0 on rejection or error.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ImageGenResult:
    """Result from ImageBackend.generate().

    Exactly one of image_bytes or error will be populated:
        status="ok"       → image_bytes is set, error is None
        status="rejected" → image_bytes is None, error holds the rejection reason
        status="error"    → image_bytes is None, error holds the failure message

    metadata holds backend-specific extras (api_response_id, model, size, etc.).
    """

    status: str                             # "ok" | "rejected" | "error"
    image_bytes: bytes | None               # PNG/JPEG bytes on success, None on failure
    cost_usd: float                         # 0.0 on rejection/error
    metadata: dict = field(default_factory=dict)
    error: str | None = None               # human-readable error/rejection reason


class BackendError(Exception):
    """Raised when a backend encounters an unrecoverable failure during generate()."""


class ImageBackend(ABC):
    """Abstract base for image-generation backends.

    Subclasses MUST define:
        name (str)       — short identifier, e.g. "openai", "imagen", "flux"
        generate()       — the actual API call

    generate() contract:
        - Never raises on moderation rejections — return status="rejected" instead.
        - Raises BackendError on infrastructure/auth/parse failures.
        - Returns ImageGenResult(status="error") for per-scene soft failures.
        - image_bytes must be non-empty PNG or JPEG bytes when status="ok".
    """

    name: str  # e.g. "openai", "imagen", "flux"

    @abstractmethod
    def generate(
        self,
        prompt: str,
        references: list[Path],
        size: str,
        quality: str,
    ) -> ImageGenResult:
        """Generate an image from a text prompt and optional reference images.

        Args:
            prompt:     Full generation prompt composed by the stage.
            references: Ordered list of reference image paths — index 0 is always
                        the character turnaround (primary seed). Additional paths
                        are augmenting source refs for character lock.
            size:       Resolution string, e.g. "1536x1024" (backend may remap).
            quality:    Quality tier string, e.g. "high" (backend may remap).

        Returns:
            ImageGenResult with status, image_bytes, cost_usd, and metadata.

        Raises:
            BackendError: on authentication failure, missing dependency, or other
                          unrecoverable infrastructure errors.
        """
        ...
