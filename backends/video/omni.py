"""Gemini Omni Flash backend — Google's any-to-any multimodal video model.

Launched 2026-05-19 at Google I/O. Accepts text + image + audio + video as input,
outputs video with mandatory SynthID watermark.

SUPPORTS: NARRATIVE + PERFORMANCE (audio-as-input driver supported; sung-vocal
          support unverified at launch — see project spec).
LIMITS:
    - 10s max clip
    - SynthID watermark mandatory (cannot be disabled)
    - Audio/speech editing of generated videos withheld at launch (deepfake safety hold)
    - Voice references confirmed; full audio input "coming" per Morphic

Access:
    - Consumer: Gemini AI app, Google Flow, YouTube Shorts ($20/mo AI Plus)
    - API: Vertex AI (rolling out; pricing TBD as of 2026-05-22)

TODO (v2.1): implement once Vertex AI Omni endpoint is accessible.
             Spike required: validate sung-vocal audio input before wiring PERFORMANCE path.
             If sung-vocal fails, PERFORMANCE routes to HedraBackend instead.
"""
from __future__ import annotations

from pathlib import Path

from .base import VideoBackend
from .types import Chunk, VideoMode


class OmniBackend(VideoBackend):
    """Wraps the Gemini Omni Flash any-to-any video API on Vertex AI.

    Args:
        api_key: Google / Vertex AI API key with Omni access.
        model_version: Omni model string (default "gemini-omni-flash-1.0").
        project_id: GCP project ID for Vertex AI billing.
        location: Vertex AI region (default "us-central1").
    """

    name: str = "omni"
    supported_modes: frozenset[VideoMode] = frozenset(
        {VideoMode.NARRATIVE, VideoMode.PERFORMANCE}
    )
    max_duration_s: float = 10.0

    def __init__(
        self,
        api_key: str,
        model_version: str = "gemini-omni-flash-1.0",
        project_id: str = "",
        location: str = "us-central1",
    ) -> None:
        self.api_key = api_key
        self.model_version = model_version
        self.project_id = project_id
        self.location = location

    def generate(
        self,
        chunk: Chunk,
        character_seeds: list[Path],
        output_dir: Path,
        last_frame: Path | None = None,
    ) -> Path:
        """Generate a NARRATIVE or PERFORMANCE clip via Gemini Omni Flash.

        Raises:
            NotImplementedError: until v2.1 Vertex AI Omni endpoint is accessible
                                 and sung-vocal spike is validated.
            UnsupportedModeError: if chunk.mode is not supported.
            BackendError: on API or validation failure.
        """
        self.validate_chunk(chunk)
        raise NotImplementedError(
            "v2.1: requires Vertex AI Omni endpoint + sung-vocal spike validation"
        )
