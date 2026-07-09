"""Veo 3.1 backend — Google's image-to-video model.

SUPPORTS: NARRATIVE only (no audio-as-input driver in Veo).
LIMITS: 8s max clip, 720p/1080p output.

Source: adapted from an earlier standalone spike script
    (generate_clips_veo_v3.py).

TODO (v2.0): port the spike's httpx-based Veo client into VeoBackend.generate().
             Acceptance test: generate one NARRATIVE clip end-to-end.
"""
from __future__ import annotations

from pathlib import Path

from .base import BackendError, VideoBackend
from .types import Chunk, VideoMode


class VeoBackend(VideoBackend):
    """Wraps the Google Veo 3.1 image-to-video API.

    Args:
        api_key: Google API key with Veo access.
        model_version: Veo model string (default "veo-3.1").
    """

    name: str = "veo"
    supported_modes: frozenset[VideoMode] = frozenset({VideoMode.NARRATIVE})
    max_duration_s: float = 8.0

    def __init__(self, api_key: str, model_version: str = "veo-3.1") -> None:
        self.api_key = api_key
        self.model_version = model_version

    def generate(
        self,
        chunk: Chunk,
        character_seeds: list[Path],
        output_dir: Path,
        last_frame: Path | None = None,
    ) -> Path:
        """Generate a NARRATIVE clip via Veo image-to-video.

        Raises:
            NotImplementedError: until v2.0 port from generate_clips_veo_v3.py.
            UnsupportedModeError: if chunk.mode is not NARRATIVE.
            BackendError: on API or validation failure.
        """
        self.validate_chunk(chunk)
        raise NotImplementedError(
            "v2.0: port from the earlier standalone spike script"
            " (generate_clips_veo_v3.py)"
        )
