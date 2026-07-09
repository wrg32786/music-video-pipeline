"""Hedra Character-3 backend — purpose-built audio-driven character video.

SUPPORTS: PERFORMANCE only (Hedra is purpose-built for lip-sync from audio +
          character image).
LIMITS:
    - max_duration_s set to 60.0 as placeholder; verify against Hedra docs before v2.1
    - Character image conditioning required
    - Audio waveform input required for PERFORMANCE

Use as fallback if Gemini Omni Flash cannot handle sung vocals as audio driver.

API: https://api.hedra.com/web-app/public/v1 (verify endpoint in v2.1)

TODO (v2.1): implement if Omni sung-vocal spike fails.
             Fallback routing: PERFORMANCE -> OmniBackend first, HedraBackend second.
"""
from __future__ import annotations

from pathlib import Path

from .base import VideoBackend
from .types import Chunk, VideoMode


class HedraBackend(VideoBackend):
    """Wraps the Hedra Character-3 audio-driven character video API.

    Args:
        api_key: Hedra API key.
        api_base: Hedra API base URL (default matches public v1 docs).
    """

    name: str = "hedra"
    supported_modes: frozenset[VideoMode] = frozenset({VideoMode.PERFORMANCE})
    # Placeholder: verify actual Hedra clip-length cap before implementing.
    max_duration_s: float = 60.0

    def __init__(
        self,
        api_key: str,
        api_base: str = "https://api.hedra.com/web-app/public/v1",
    ) -> None:
        self.api_key = api_key
        self.api_base = api_base

    def generate(
        self,
        chunk: Chunk,
        character_seeds: list[Path],
        output_dir: Path,
        last_frame: Path | None = None,
    ) -> Path:
        """Generate a PERFORMANCE clip via Hedra Character-3 (lip-sync from audio).

        Raises:
            NotImplementedError: until v2.1, contingent on Omni sung-vocal spike result.
            UnsupportedModeError: if chunk.mode is not PERFORMANCE.
            BackendError: on API or validation failure.
        """
        self.validate_chunk(chunk)
        raise NotImplementedError(
            "v2.1: implement if Omni sung-vocal spike fails"
        )
