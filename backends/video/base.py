from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from .types import Chunk, VideoMode


@dataclass(frozen=True)
class VideoGenResult:
    """Result from VideoBackend.generate_scene().

    Exactly one of video_bytes or video_path will be populated on success:
        status="ok"    → video_path is set (preferred) or video_bytes is set, error is None
        status="error" → both are None, error holds the failure message

    metadata holds backend-specific extras (operation_id, video_uri, cost model, etc.).
    """

    status: str                              # "ok" | "error"
    video_bytes: bytes | None                # only if backend returns inline bytes
    video_path: Path | None                  # path to saved mp4 on disk
    cost_usd: float                          # 0.0 on error
    error: str | None                        # human-readable error; None on success
    metadata: dict = field(default_factory=dict)


class VideoBackend(ABC):
    """Pluggable video-generation backend.

    Each implementation wraps a single model API (Veo, Gemini Omni Flash,
    Hedra Character-3, etc.).

    Backends declare which modes they support via the ``supported_modes`` class
    attribute. The video_gen orchestrator skips a backend for chunks whose mode
    is not supported.

    Subclasses MUST define:
        - ``name``: short identifier string (e.g., "veo")
        - ``supported_modes``: frozenset of VideoMode values
        - ``max_duration_s``: float, API clip-length cap
        - ``generate()``: the actual generation call
    """

    name: str                              # e.g., "veo", "omni", "hedra"
    supported_modes: frozenset[VideoMode]  # which modes this backend can handle
    max_duration_s: float                  # API clip-length cap (Veo: 8.0, Omni: 10.0)

    @abstractmethod
    def generate(
        self,
        chunk: Chunk,
        character_seeds: list[Path],
        output_dir: Path,
        last_frame: Path | None = None,
    ) -> Path:
        """Generate the video clip for this chunk.

        Args:
            chunk: chunk metadata + paths to scene image + (optional) audio stem.
            character_seeds: reference images for character lock (subject face/wardrobe).
            output_dir: where to write the mp4 (filename: ``clip-{chunk.index:03d}.mp4``).
            last_frame: previous clip's final frame for visual continuity (optional).

        Returns:
            Path to the generated mp4.

        Raises:
            BackendError: if generation fails for any reason.
            UnsupportedModeError: if chunk.mode not in self.supported_modes.
        """
        ...

    def generate_scene(
        self,
        image_path: Path,
        prompt: str,
        references: list[Path],
        duration: int,
        resolution: str,
        output_dir: Path,
        scene_id: int,
    ) -> VideoGenResult:
        """Generate a video clip from a scene image — called by pipeline/video_gen.py.

        This is the flat, scene-centric interface used by the orchestration stage.
        Contrast with generate() which uses the Chunk interface for mode-aware routing.

        Args:
            image_path:  Scene image path (PNG from seed_images stage).
            prompt:      motion_prompt from storyboard.json.
            references:  Character seed images for multi-image character lock.
                         Index 0 is always the turnaround; subsequent are source-refs.
            duration:    Clip length in seconds. Backend may snap to allowed values.
            resolution:  Resolution string, e.g. "720p", "1080p", "1280:720".
            output_dir:  Directory to write the mp4 into.
            scene_id:    Scene number used in the output filename.

        Returns:
            VideoGenResult with status, video_path, cost_usd, and metadata.

        Raises:
            BackendError: on unrecoverable infrastructure/auth failures.

        Default implementation raises NotImplementedError — backends that only
        support the Chunk interface (hedra, omni) inherit this.
        """
        raise NotImplementedError(
            f"Backend {self.name!r} does not implement generate_scene(). "
            "Use generate() with a Chunk for mode-aware routing instead."
        )

    def supports(self, mode: VideoMode) -> bool:
        """Return True if this backend can handle the given mode."""
        return mode in self.supported_modes

    def validate_chunk(self, chunk: Chunk) -> None:
        """Pre-flight checks. Raises if chunk is invalid for this backend.

        Call this at the top of generate() before making any API calls.

        Raises:
            UnsupportedModeError: if the chunk mode is not supported.
            BackendError: if duration exceeds backend cap, or PERFORMANCE chunk
                          is missing its audio stem.
        """
        if not self.supports(chunk.mode):
            raise UnsupportedModeError(
                f"Backend {self.name!r} does not support mode {chunk.mode.value!r}"
            )
        if chunk.duration_s > self.max_duration_s:
            raise BackendError(
                f"Chunk duration {chunk.duration_s}s exceeds backend max"
                f" {self.max_duration_s}s for backend {self.name!r}"
            )
        if chunk.mode == VideoMode.PERFORMANCE and chunk.audio_stem_path is None:
            raise BackendError(
                f"PERFORMANCE chunk requires audio_stem_path; got None for chunk"
                f" {chunk.index}"
            )


class BackendError(Exception):
    """Raised when a backend fails to generate a clip."""


class UnsupportedModeError(BackendError):
    """Raised when a chunk's mode is not supported by the selected backend."""
